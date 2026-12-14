"""HTTP API, login, reports and Meta webhooks."""
import csv
import hashlib
import hmac
import io
import json
import os
import secrets
import sqlite3
import tempfile
import time
from datetime import timedelta
from functools import wraps

from flask import Flask, Response, g, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash, generate_password_hash

from . import db, core, bot, channels

STATIC = os.path.join(os.path.dirname(__file__), "..", "static")
FAILS = {}


def secret_key(data_dir):
    path = os.path.join(data_dir, "secret.key")
    if not os.path.exists(path):
        with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read()


def create_app(db_path, demo=False):
    db.init(db_path)
    app = Flask(__name__, static_folder=None)
    app.secret_key = secret_key(os.path.dirname(os.path.abspath(db_path)))
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      SESSION_COOKIE_SECURE=os.environ.get("HTTPS_ONLY") == "1",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=12), MAX_CONTENT_LENGTH=1_000_000)
    app.config["SETUP_CODE"] = secrets.token_hex(4)

    @app.errorhandler(core.Error)
    def handle(error):
        return jsonify(error=str(error)), error.code

    @app.after_request
    def headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; style-src 'self' 'unsafe-inline'"
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.before_request
    def csrf():
        # Browsers cannot add this header cross-site without permission, which we never grant.
        if request.path.startswith("/api/") and request.method != "GET" and request.headers.get("X-CRM") != "1":
            return jsonify(error="Bad request"), 400

    def login_required(fn=None, admin=False):
        def wrap(f):
            @wraps(f)
            def inner(*args, **kwargs):
                user = db.one("SELECT * FROM users WHERE id=? AND active=1", session.get("uid"))
                if not user or session.get("v") != user["password_hash"][-12:]:
                    raise core.Error("Please sign in.", 401)
                if admin and user["role"] != "admin":
                    raise core.Error("Administrator only.", 403)
                g.user = user
                return f(*args, **kwargs)
            return inner
        return wrap(fn) if fn else wrap

    def body():
        data = request.get_json(silent=True)
        return data if isinstance(data, dict) else {}

    def sign_in(user):
        session.clear()
        session.permanent = True
        session.update(uid=user["id"], v=user["password_hash"][-12:])

    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(STATIC, name)

    # ---------- login ----------
    @app.get("/api/state")
    def state():
        return jsonify(setup=not db.one("SELECT 1 FROM users WHERE role='admin'"),
                       business=db.setting("business_name"), demo=demo)

    @app.post("/api/setup")
    def setup():
        data = body()
        if db.one("SELECT 1 FROM users WHERE role='admin'"):
            raise core.Error("Already set up.", 403)
        if not hmac.compare_digest(str(data.get("code", "")).strip(), app.config["SETUP_CODE"]):
            raise core.Error("Wrong setup code. It is shown in the server window.")
        name, username = str(data.get("name", "")).strip(), str(data.get("username", "")).strip().lower()
        password = str(data.get("password", ""))
        if not name or not username or len(password) < 8:
            raise core.Error("Enter your name, a username and a password of 8 or more characters.")
        uid = db.insert("users", {"name": name, "username": username, "role": "admin", "can_billing": 1,
                                  "password_hash": generate_password_hash(password), "created_at": db.now()})
        if data.get("business"):
            db.set_setting("business_name", str(data["business"])[:100])
        sign_in(db.one("SELECT * FROM users WHERE id=?", uid))
        return jsonify(ok=True)

    @app.post("/api/login")
    def login():
        data = body()
        username = str(data.get("username", "")).strip().lower()
        key = (request.remote_addr, username)
        recent = [t for t in FAILS.get(key, []) if time.time() - t < 900]
        if len(recent) >= 5:
            raise core.Error("Too many attempts. Try again in 15 minutes.", 429)
        user = db.one("SELECT * FROM users WHERE username=? AND active=1", username)
        if not user or not user["password_hash"] or not check_password_hash(user["password_hash"],
                                                                            str(data.get("password", ""))):
            FAILS[key] = recent + [time.time()]
            raise core.Error("Wrong username or password.", 401)
        FAILS.pop(key, None)
        sign_in(user)
        return jsonify(ok=True)

    @app.post("/api/logout")
    def logout():
        session.clear()
        return jsonify(ok=True)

    @app.get("/api/meta")
    @login_required
    def meta():
        u = g.user
        access = {e: {a: core.can(u, a, e) for a in ("view", "create", "edit")} for e in core.ENTITIES}
        people = db.q("SELECT id,name,role,availability FROM users WHERE active=1 ORDER BY name")
        options = {kind: [] for kind in ("patient", "lead")}
        if u["role"] != "caregiver":
            options["patient"] = db.q("SELECT id,name FROM patients ORDER BY name")
            options["lead"] = db.q("SELECT id,name FROM leads ORDER BY id DESC LIMIT 500")
        options.update(person=people, caregiver=[p for p in people if p["role"] == "caregiver"],
                       staff=[p for p in people if p["role"] != "caregiver"])
        return jsonify(me={"id": u["id"], "name": u["name"], "role": u["role"]}, fields=core.ENTITIES,
                       access=access, options=options, services=bot.services(), demo=demo, today=db.today(),
                       business=db.setting("business_name"),
                       unread=db.one("SELECT COUNT(*) n FROM notifications WHERE user_id=? AND seen=0", u["id"])["n"])

    @app.get("/api/dashboard")
    @login_required
    def dashboard():
        return jsonify(core.dashboard(g.user))

    # ---------- records ----------
    def entity_or_404(entity):
        if entity not in core.ENTITIES:
            raise core.Error("Unknown page.", 404)
        return entity

    @app.get("/api/records/<entity>")
    @login_required
    def records(entity):
        filters = {k: v for k, v in request.args.items() if k != "q"}
        return jsonify(core.listing(g.user, entity_or_404(entity), request.args.get("q", ""), filters))

    @app.get("/api/records/<entity>/<int:row_id>")
    @login_required
    def record(entity, row_id):
        row = core.decorate([core.get(g.user, entity_or_404(entity), row_id)])[0]
        notes = db.q("SELECT * FROM notes WHERE entity=? AND entity_id=? ORDER BY id DESC", entity, row_id)
        history = []
        if g.user["role"] != "caregiver":
            history = db.q("SELECT at,actor,action,detail FROM audit WHERE entity=? AND entity_id=? "
                           "ORDER BY id DESC LIMIT 50", entity, row_id)
        related = {}
        column = {"patients": "patient_id", "leads": "lead_id"}.get(entity)
        if column:
            for other in ("visits", "tasks", "invoices"):
                if other == "invoices" and entity == "leads":
                    continue
                if core.can(g.user, "view", other):
                    related[other] = core.listing(g.user, other, filters={column: row_id})
        if entity == "leads":
            related["chats"] = db.q("SELECT id,channel,name FROM conversations WHERE lead_id=?", row_id)
        return jsonify(row=row, notes=notes, history=history, related=related)

    @app.post("/api/records/<entity>")
    @login_required
    def create(entity):
        return jsonify(core.save(g.user, entity_or_404(entity), body()))

    @app.post("/api/records/<entity>/<int:row_id>")
    @login_required
    def edit(entity, row_id):
        return jsonify(core.save(g.user, entity_or_404(entity), body(), row_id))

    @app.post("/api/records/<entity>/<int:row_id>/notes")
    @login_required
    def note(entity, row_id):
        core.add_note(g.user, entity_or_404(entity), row_id, body().get("text"))
        return jsonify(ok=True)

    @app.post("/api/leads/<int:lead_id>/convert")
    @login_required
    def convert(lead_id):
        return jsonify(patient_id=core.convert(g.user, lead_id))

    @app.get("/api/invoices/<int:row_id>/print")
    @login_required
    def invoice(row_id):
        row = core.get(g.user, "invoices", row_id)
        patient = db.one("SELECT name,phone,address FROM patients WHERE id=?", row["patient_id"])
        return jsonify(invoice=row, patient=patient, business=db.setting("business_name"),
                       business_phone=db.setting("business_phone"))

    # ---------- inbox ----------
    def office():
        if g.user["role"] == "caregiver":
            raise core.Error("You do not have permission for this.", 403)

    @app.get("/api/inbox")
    @login_required
    def inbox():
        office()
        where = "" if g.user["role"] == "admin" else "WHERE c.name NOT LIKE '%(staff)'"
        return jsonify(db.q(f"SELECT c.*, (SELECT text FROM messages m WHERE m.conversation_id=c.id "
                            f"ORDER BY id DESC LIMIT 1) last FROM conversations c {where} "
                            "ORDER BY paused DESC, updated_at DESC LIMIT 200"))

    def conversation(cid):
        office()
        conv = db.one("SELECT * FROM conversations WHERE id=?", cid)
        if not conv or (conv["name"].endswith("(staff)") and g.user["role"] != "admin"):
            raise core.Error("Conversation not found.", 404)
        return conv

    @app.get("/api/inbox/<int:cid>")
    @login_required
    def thread(cid):
        conv = conversation(cid)
        return jsonify(conversation=conv,
                       messages=db.q("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", cid))

    @app.post("/api/inbox/<int:cid>/reply")
    @login_required
    def reply(cid):
        conv = conversation(cid)
        text = str(body().get("text", "")).strip()[:1500]
        if not text:
            raise core.Error("Type a reply first.")
        db.update("conversations", cid, {"paused": 1, "step": "", "updated_at": db.now()})
        return jsonify(status=channels.send(conv, text, g.user["name"]))

    @app.post("/api/inbox/<int:cid>/bot")
    @login_required
    def toggle_bot(cid):
        conversation(cid)
        db.update("conversations", cid, {"paused": 1 if body().get("paused") else 0, "step": "", "data": "{}"})
        return jsonify(ok=True)

    @app.post("/api/simulate")
    @login_required(admin=True)
    def simulate():
        data = body()
        channel = data.get("channel")
        sender = str(data.get("from", "")).strip()[:40]
        if channel not in ("WhatsApp", "Messenger", "Instagram") or not sender:
            raise core.Error("Choose a channel and a sender.")
        if channel == "WhatsApp":
            sender = core.digits(sender)
        existing = db.one("SELECT * FROM conversations WHERE channel=? AND external_id=?", channel, sender)
        if existing and not existing["simulated"]:
            raise core.Error("That is a real customer chat. Use a different test sender.")
        bot.incoming(channel, sender, str(data.get("text", "")), str(data.get("name", ""))[:60], simulated=True)
        conv = db.one("SELECT * FROM conversations WHERE channel=? AND external_id=?", channel, sender)
        return jsonify(messages=db.q("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", conv["id"]))

    @app.get("/api/notifications")
    @login_required
    def notifications():
        rows = db.q("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50", g.user["id"])
        db.run("UPDATE notifications SET seen=1 WHERE user_id=?", g.user["id"])
        return jsonify(rows)

    # ---------- reports ----------
    REPORTS = {"leads": ("leads", "created_at"), "followups": ("leads", "next_followup"),
               "patients": ("patients", "created_at"), "visits": ("visits", "visit_date"),
               "payments": ("invoices", "invoice_date")}

    def report_rows(name):
        if name not in REPORTS:
            raise core.Error("Unknown report.", 404)
        if g.user["role"] == "caregiver":
            raise core.Error("You do not have permission for reports.", 403)
        entity, column = REPORTS[name]
        rows = core.listing(g.user, entity, request.args.get("q", ""),
                            {"status": request.args.get("status", "")}, limit=100_000)
        start, end = request.args.get("from", ""), request.args.get("to", "")
        if name == "followups":
            rows = [r for r in rows if r["next_followup"] and r["status"] not in ("Won", "Lost")]
        return [r for r in rows if (not start or str(r[column])[:10] >= start)
                and (not end or str(r[column])[:10] <= end)]

    @app.get("/api/reports/<name>")
    @login_required
    def report(name):
        return jsonify(report_rows(name))

    @app.get("/api/reports/<name>.csv")
    @login_required
    def report_csv(name):
        rows = report_rows(name)
        out = io.StringIO()
        if rows:
            columns = [c for c in rows[0] if c not in ("reminded",) and not c.endswith("_id")]
            writer = csv.writer(out)
            writer.writerow(columns)
            for row in rows:
                # A leading = + - @ would run as a formula when opened in Excel.
                writer.writerow(["'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else v
                                 for v in (row[c] for c in columns)])
        db.audit(g.user["name"], "exported CSV", name, 0, f"{len(rows)} rows")
        return Response("﻿" + out.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f"attachment; filename={name}-{db.today()}.csv"})

    # ---------- administration ----------
    EDITABLE = [k for k in db.DEFAULT_SETTINGS if k != "summary_last"]

    @app.get("/api/settings")
    @login_required(admin=True)
    def settings():
        return jsonify(values={k: db.setting(k) for k in EDITABLE}, faqs=db.q("SELECT * FROM faqs ORDER BY id"),
                       channels={"WhatsApp": channels.configured("WhatsApp"),
                                 "Messenger / Instagram": channels.configured("Messenger"),
                                 "Webhook security (app secret)": bool(channels.env("META_APP_SECRET")),
                                 "AI key": bool(channels.env("AI_API_KEY"))},
                       history=db.q("SELECT * FROM audit ORDER BY id DESC LIMIT 100"))

    @app.post("/api/settings")
    @login_required(admin=True)
    def save_settings():
        data = body()
        for key in EDITABLE:
            if key in data:
                db.set_setting(key, str(data[key])[:2000])
        db.audit(g.user["name"], "settings changed", "settings", 0)
        return jsonify(ok=True)

    @app.post("/api/faqs")
    @login_required(admin=True)
    def save_faq():
        data = body()
        if data.get("delete"):
            db.run("DELETE FROM faqs WHERE id=?", data.get("id"))
        else:
            values = {k: str(data.get(k, "")).strip()[:1000] for k in ("question", "keywords", "answer")}
            if not all(values.values()):
                raise core.Error("Fill in the question, keywords and answer.")
            if data.get("id"):
                db.update("faqs", data["id"], values)
            else:
                db.insert("faqs", values)
        db.audit(g.user["name"], "FAQ changed", "faqs", 0, str(data.get("question", "")))
        return jsonify(ok=True)

    @app.get("/api/backup")
    @login_required(admin=True)
    def backup():
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "backup.db")
            target = sqlite3.connect(path)
            db.conn().backup(target)
            target.close()
            with open(path, "rb") as f:
                content = f.read()
        db.audit(g.user["name"], "downloaded backup", "settings", 0)
        return Response(content, mimetype="application/octet-stream",
                        headers={"Content-Disposition": f"attachment; filename=crm-backup-{db.today()}.db"})

    # ---------- Meta webhooks ----------
    @app.get("/webhook")
    def verify():
        token = channels.env("META_VERIFY_TOKEN")
        if token and request.args.get("hub.mode") == "subscribe" and request.args.get("hub.verify_token") == token:
            return Response(request.args.get("hub.challenge", ""), mimetype="text/plain")
        return "Forbidden", 403

    @app.post("/webhook")
    def webhook():
        app_secret = channels.env("META_APP_SECRET")
        expected = "sha256=" + hmac.new(app_secret.encode(), request.get_data(), hashlib.sha256).hexdigest()
        # Without a valid signature anyone could pose as a staff number, so refuse.
        if not app_secret or not hmac.compare_digest(expected, request.headers.get("X-Hub-Signature-256", "")):
            return "Forbidden", 403
        payload = request.get_json(silent=True) or {}
        try:
            process_webhook(payload)
        except Exception:
            channels.log.exception("webhook processing failed")
        return "OK"

    return app


def process_webhook(payload):
    kind = payload.get("object")
    for entry in payload.get("entry", []):
        if kind == "whatsapp_business_account":
            for change in entry.get("changes", []):
                value = change.get("value", {})
                names = {c.get("wa_id"): c.get("profile", {}).get("name", "") for c in value.get("contacts", [])}
                for m in value.get("messages", []):
                    interactive = m.get("interactive", {})
                    text = (m.get("text", {}).get("body") or m.get("button", {}).get("text")
                            or interactive.get("button_reply", {}).get("title")
                            or interactive.get("list_reply", {}).get("title") or "")
                    bot.incoming("WhatsApp", m["from"], text, names.get(m["from"], ""), m.get("id"))
        elif kind in ("page", "instagram"):
            channel = "Messenger" if kind == "page" else "Instagram"
            for event in entry.get("messaging", []):
                message = event.get("message") or {}
                if message.get("is_echo") or not (message or event.get("postback")):
                    continue
                text = message.get("text") or event.get("postback", {}).get("title", "")
                bot.incoming(channel, event["sender"]["id"], text, "", message.get("mid"))
            for change in entry.get("changes", []):
                if change.get("field") == "leadgen":
                    lead_form(change.get("value", {}))


def lead_form(value):
    lead_id = str(value.get("leadgen_id", ""))
    if not lead_id.isdigit() or db.one("SELECT 1 FROM processed WHERE mid=?", "lead-" + lead_id):
        return
    detail = channels.graph(lead_id, channels.env("PAGE_ACCESS_TOKEN"))
    fields = {f["name"]: ", ".join(f.get("values", [])) for f in detail.get("field_data", [])}
    name = fields.pop("full_name", "") or fields.pop("first_name", "") or "Meta lead"
    phone = core.digits(fields.pop("phone_number", ""))
    notes = "\n".join(f"{k}: {v}" for k, v in fields.items())
    existing = phone and db.one("SELECT * FROM leads WHERE phone=? AND status NOT IN ('Won','Lost')", phone)
    if existing:
        db.insert("notes", {"entity": "leads", "entity_id": existing["id"], "text": "Lead form:\n" + notes,
                            "author": "Meta", "created_at": db.now()})
    else:
        core.save(bot.SYSTEM, "leads", {"name": name, "phone": phone, "source": "Meta lead form",
                                        "requirements": notes}, actor="Meta lead form")
    db.insert("processed", {"mid": "lead-" + lead_id, "created_at": db.now()})
