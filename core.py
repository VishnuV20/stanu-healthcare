"""Business rules and permissions. The web CRM and WhatsApp commands both use this."""
import re
from datetime import datetime

from werkzeug.security import generate_password_hash

from . import db, channels

LEAD_STATUS = ["New", "Contacted", "Qualified", "Visit planned", "Won", "Lost"]
TASK_STATUS = ["Open", "In progress", "Done", "Cancelled"]
VISIT_STATUS = ["Requested", "Confirmed", "Completed", "Missed", "Cancelled"]
SOURCES = ["Phone", "Walk-in", "Referral", "Website", "WhatsApp", "Messenger", "Instagram", "Meta lead form", "Other"]
URGENCY = ["", "Urgent", "This week", "Later"]


class Error(Exception):
    def __init__(self, message, code=400):
        super().__init__(message)
        self.code = code


def F(name, label, type="text", **extra):
    return dict(name=name, label=label, type=type, **extra)


ENTITIES = {
    "leads": [
        F("name", "Name", required=True), F("phone", "Mobile number", "tel"),
        F("source", "Source", "select", options=SOURCES), F("service", "Care needed", "service"),
        F("area", "Area / locality"), F("urgency", "Urgency", "select", options=URGENCY),
        F("start_date", "Preferred start"), F("visit_timing", "Preferred visit time"),
        F("requirements", "Requirements", "textarea"), F("owner_id", "Owner", "staff"),
        F("status", "Status", "select", options=LEAD_STATUS), F("next_followup", "Next follow-up", "date"),
        F("consent", "OK to send messages", "check")],
    "patients": [
        F("name", "Patient name", required=True), F("phone", "Contact number", "tel"), F("age", "Age"),
        F("gender", "Gender", "select", options=["", "Female", "Male", "Other"]),
        F("address", "Address", "textarea"), F("area", "Area / locality"),
        F("emergency_name", "Emergency contact name"), F("emergency_phone", "Emergency contact number", "tel"),
        F("requirements", "Service requirements", "textarea"), F("caregiver_id", "Assigned caregiver", "caregiver"),
        F("status", "Status", "select", options=["Active", "On hold", "Closed"]),
        F("consent", "OK to send messages", "check")],
    "tasks": [
        F("title", "Task", required=True), F("assignee_id", "Assigned to", "person"), F("due_date", "Due date", "date"),
        F("status", "Status", "select", options=TASK_STATUS),
        F("kind", "Type", "select", options=["General", "Follow-up"]),
        F("lead_id", "Related enquiry", "lead"), F("patient_id", "Related patient", "patient"),
        F("details", "Details", "textarea")],
    "visits": [
        F("patient_id", "Patient", "patient"), F("lead_id", "Enquiry (if not yet a patient)", "lead"),
        F("caregiver_id", "Caregiver", "caregiver"), F("visit_date", "Date", "date", required=True),
        F("visit_time", "Time", "time"), F("service", "Service", "service"),
        F("status", "Status", "select", options=VISIT_STATUS), F("notes", "Visit notes", "textarea")],
    "invoices": [
        F("patient_id", "Patient", "patient", required=True), F("invoice_date", "Invoice date", "date"),
        F("description", "Service / charge", required=True), F("quantity", "Quantity (days/visits)", "number"),
        F("rate", "Rate (₹)", "number"), F("status", "Payment", "select", options=["Pending", "Paid", "Cancelled"]),
        F("paid_date", "Paid on", "date"),
        F("mode", "Paid by", "select", options=["", "Cash", "UPI", "Bank transfer", "Card", "Cheque"])],
    "users": [
        F("name", "Name", required=True), F("phone", "WhatsApp / mobile", "tel"),
        F("role", "Role", "select", options=["staff", "caregiver", "admin"]),
        F("availability", "Availability", "select", options=["Available", "Busy", "On leave"]),
        F("area", "Area covered"), F("skills", "Skills"), F("active", "Active", "check"),
        F("username", "Login username"), F("password", "New password (8+ characters)", "password"),
        F("can_billing", "Can see and edit billing", "check"), F("wa_access", "Can use WhatsApp commands", "check")],
}


def digits(phone):
    """Normalise to country code + number; bare 10-digit numbers are treated as Indian."""
    d = re.sub(r"\D", "", phone or "").lstrip("0")
    return "91" + d if len(d) == 10 else d


# ---------- permissions ----------
def can(user, action, entity):
    role = user["role"]
    if role == "admin":
        return True
    if entity == "users":
        return role == "staff" and action == "view"
    if entity == "invoices":
        return role == "staff" and bool(user["can_billing"])
    if role == "staff":
        return action in ("view", "create", "edit")
    # caregiver: own work only
    if entity in ("visits", "tasks"):
        return action in ("view", "edit")
    return entity == "patients" and action == "view"


def scope(user, entity):
    """SQL filter limiting which rows a user may touch."""
    if user["role"] != "caregiver":
        return "1=1", []
    uid = user["id"]
    if entity == "visits":
        return "caregiver_id=?", [uid]
    if entity == "tasks":
        return "assignee_id=?", [uid]
    if entity == "patients":
        return ("(caregiver_id=? OR id IN (SELECT patient_id FROM visits WHERE caregiver_id=? "
                "AND status IN ('Confirmed','Completed') AND patient_id IS NOT NULL))"), [uid, uid]
    return "0=1", []


def need(user, action, entity):
    if not can(user, action, entity):
        raise Error("You do not have permission for this.", 403)


def get(user, entity, row_id):
    need(user, "view", entity)
    where, args = scope(user, entity)
    row = db.one(f"SELECT * FROM {entity} WHERE id=? AND {where}", row_id, *args)
    if not row:
        raise Error("Record not found.", 404)
    return public(row)


def public(row):
    row.pop("password_hash", None)
    return row


LINKS = {"owner_id": ("users", "owner_name"), "assignee_id": ("users", "assignee_name"),
         "caregiver_id": ("users", "caregiver_name"), "patient_id": ("patients", "patient_name"),
         "lead_id": ("leads", "lead_name")}


def decorate(rows):
    cache = {}
    for row in rows:
        public(row)
        for column, (table, label) in LINKS.items():
            if column in row:
                key = (table, row[column])
                if key not in cache:
                    found = db.one(f"SELECT name FROM {table} WHERE id=?", row[column]) if row[column] else None
                    cache[key] = found["name"] if found else ""
                row[label] = cache[key]
    return rows


def listing(user, entity, search="", filters=None, limit=500):
    need(user, "view", entity)
    where, args = scope(user, entity)
    clauses = [where]
    columns = [r["name"] for r in db.q(f"PRAGMA table_info({entity})")]
    for key, value in (filters or {}).items():
        if key in columns and key != "password_hash" and value != "":
            clauses.append(f"{key}=?")
            args.append(value)
    rows = decorate(db.q(f"SELECT * FROM {entity} WHERE {' AND '.join(clauses)} ORDER BY id DESC", *args))
    if search:
        needle = search.lower()
        rows = [r for r in rows if needle in " ".join(str(v) for v in r.values()).lower()]
    return rows[:limit]


# ---------- validation and saving ----------
def clean(entity, data, creating):
    out = {}
    for field in ENTITIES[entity]:
        name, kind = field["name"], field["type"]
        if name not in data:
            if creating and field.get("required"):
                raise Error(f"{field['label']} is required.")
            continue
        value = data[name]
        if kind == "check":
            value = 1 if value in (1, True, "1", "on", "true") else 0
        elif kind in ("staff", "person", "caregiver", "patient", "lead"):
            table = {"patient": "patients", "lead": "leads"}.get(kind, "users")
            if value in (None, "", 0, "0"):
                value = None
            else:
                if not str(value).isdigit() or not db.one(f"SELECT 1 FROM {table} WHERE id=?", int(value)):
                    raise Error(f"{field['label']}: record not found.")
                value = int(value)
        elif kind == "number":
            try:
                value = round(float(value or 0), 2)
            except (TypeError, ValueError):
                raise Error(f"{field['label']} must be a number.")
            if not 0 <= value <= 10_000_000:
                raise Error(f"{field['label']} is out of range.")
        else:
            value = str(value or "").strip()[:2000]
            if kind == "date" and value:
                try:
                    value = datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d")
                except ValueError:
                    raise Error(f"{field['label']} must be a date (YYYY-MM-DD).")
            if kind == "time" and value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", value):
                raise Error(f"{field['label']} must be a time (HH:MM).")
            if kind == "select" and value not in field["options"]:
                raise Error(f"{field['label']} must be one of: {', '.join(o for o in field['options'] if o)}.")
        if field.get("required") and value in ("", None):
            raise Error(f"{field['label']} is required.")
        out[name] = value
    return out


def check_clash(row, row_id):
    """A caregiver cannot be confirmed while on leave or twice at the same date and time."""
    if row.get("status") != "Confirmed":
        return
    if not row.get("caregiver_id"):
        raise Error("Choose a caregiver before confirming the visit.")
    person = db.one("SELECT * FROM users WHERE id=?", row["caregiver_id"])
    if not person["active"] or person["availability"] == "On leave":
        raise Error(f"{person['name']} is not available (inactive or on leave).")
    if row.get("visit_time") and db.one(
            "SELECT 1 FROM visits WHERE caregiver_id=? AND visit_date=? AND visit_time=? AND status='Confirmed' AND id<>?",
            row["caregiver_id"], row["visit_date"], row["visit_time"], row_id or 0):
        raise Error(f"{person['name']} already has a confirmed visit at that time.")


def save(user, entity, data, row_id=None, actor=None):
    creating = row_id is None
    need(user, "create" if creating else "edit", entity)
    old = None if creating else get(user, entity, row_id)
    values = clean(entity, data, creating)
    if user["role"] == "caregiver":
        allowed = {"visits": {"status", "notes"}, "tasks": {"status"}}[entity]
        values = {k: v for k, v in values.items() if k in allowed}
        if values.get("status") == "Confirmed" and old["status"] != "Confirmed":
            raise Error("Only office staff can confirm a booking.", 403)
    merged = {**(old or {}), **values}
    stamp = db.now()

    if entity == "users":
        values.pop("password", None)
        password = data.get("password")
        if password:
            if len(password) < 8:
                raise Error("Password must be at least 8 characters.")
            values["password_hash"] = generate_password_hash(password)
        if "username" in values:
            values["username"] = values["username"].lower() or None
            if values["username"] and db.one("SELECT 1 FROM users WHERE username=? AND id<>?",
                                             values["username"], row_id or 0):
                raise Error("That username is already taken.")
        if "phone" in values:
            values["phone"] = digits(values["phone"])
            if values["phone"] and db.one("SELECT 1 FROM users WHERE phone=? AND id<>?", values["phone"], row_id or 0):
                raise Error("Another staff member already uses that mobile number.")
        if old and old["role"] == "admin" and (merged["role"] != "admin" or not merged["active"]):
            if not db.one("SELECT 1 FROM users WHERE role='admin' AND active=1 AND id<>?", row_id):
                raise Error("Keep at least one active administrator.")
    else:
        for key in ("phone", "emergency_phone"):
            if key in values:
                values[key] = digits(values[key])
        values["updated_at"] = stamp

    if entity == "visits":
        if not merged.get("patient_id") and not merged.get("lead_id"):
            raise Error("Choose a patient or an enquiry for this visit.")
        check_clash(merged, row_id)
        if old and (values.get("visit_date", old["visit_date"]) != old["visit_date"]
                    or values.get("visit_time", old["visit_time"]) != old["visit_time"]):
            values["reminded"] = ""
    if entity == "invoices":
        values["amount"] = round(float(merged.get("quantity", 1) or 0) * float(merged.get("rate", 0) or 0), 2)
        if creating and not merged.get("invoice_date"):
            values["invoice_date"] = db.today()
        if merged.get("status") == "Paid" and not merged.get("paid_date"):
            values["paid_date"] = db.today()
    if entity == "tasks" and old and values.get("due_date", old["due_date"]) != old["due_date"]:
        values["reminded"] = ""

    if creating:
        values["created_at"] = stamp
        if entity == "leads":
            values.setdefault("owner_id", route(values))
            if not values.get("next_followup"):
                values["next_followup"] = db.today(0 if values.get("urgency") == "Urgent" else 1)
        row_id = db.insert(entity, values)
        if entity == "invoices":
            db.update(entity, row_id, {"number": f"INV-{db.today()[:4]}-{row_id:04d}"})
    else:
        db.update(entity, row_id, values)

    changes = {k: [old.get(k), v] if old else v for k, v in values.items()
               if k not in ("password_hash", "updated_at", "created_at", "reminded")
               and (not old or old.get(k) != v)}
    if "password_hash" in values:
        changes["password"] = "changed"
    if changes:
        db.audit(actor or user["name"], "created" if creating else "updated", entity, row_id, changes)
    new = db.one(f"SELECT * FROM {entity} WHERE id=?", row_id)
    after_save(entity, old, new)
    return public(new)


def route(lead):
    """Settings > routing: one 'keyword = username' per line, matched on area or service."""
    text = f"{lead.get('area', '')} {lead.get('service', '')}".lower()
    for line in db.setting("routing").splitlines():
        keyword, _, username = line.partition("=")
        if keyword.strip() and keyword.strip().lower() in text:
            found = db.one("SELECT id FROM users WHERE username=? AND active=1", username.strip().lower())
            if found:
                return found["id"]
    found = db.one("SELECT id FROM users WHERE username=? AND active=1", db.setting("default_owner").lower())
    found = found or db.one("SELECT id FROM users WHERE role='admin' AND active=1 ORDER BY id")
    return found["id"] if found else None


def followup_task(lead):
    """Keep exactly one open follow-up task in step with the lead."""
    task = db.one("SELECT * FROM tasks WHERE lead_id=? AND kind='Follow-up' AND status IN ('Open','In progress')",
                  lead["id"])
    if lead["status"] in ("Won", "Lost"):
        if task:
            db.update("tasks", task["id"], {"status": "Done", "updated_at": db.now()})
        return
    if not lead["next_followup"]:
        return
    values = {"title": f"Follow up: {lead['name'] or lead['phone'] or 'new enquiry'}",
              "assignee_id": lead["owner_id"], "due_date": lead["next_followup"], "updated_at": db.now()}
    if not task:
        db.insert("tasks", {**values, "kind": "Follow-up", "lead_id": lead["id"], "created_at": db.now()})
    else:
        if task["due_date"] != values["due_date"]:
            values["reminded"] = ""
        db.update("tasks", task["id"], values)


def after_save(entity, old, new):
    if entity == "leads":
        followup_task(new)
        if not old or old["owner_id"] != new["owner_id"]:
            channels.notify(new["owner_id"], f"Enquiry assigned to you: {new['name'] or 'New'} "
                                             f"({new['service'] or 'care not specified'})", f"#leads/{new['id']}")
    elif entity == "tasks":
        if new["kind"] != "Follow-up" and new["assignee_id"] and (not old or old["assignee_id"] != new["assignee_id"]):
            channels.notify(new["assignee_id"], f"New task: {new['title']} (due {new['due_date'] or 'any time'})",
                            f"#tasks/{new['id']}")
    elif entity == "visits" and new["status"] == "Confirmed":
        changed = not old or any(old[k] != new[k] for k in ("status", "visit_date", "visit_time", "caregiver_id"))
        if changed:
            channels.visit_message(new, "confirmation")
            channels.notify(new["caregiver_id"], f"Visit on {new['visit_date']} {new['visit_time']}",
                            f"#visits/{new['id']}")


def add_note(user, entity, row_id, text):
    if entity not in ("leads", "patients", "tasks", "visits"):
        raise Error("Notes are not supported here.")
    get(user, entity, row_id)
    text = (text or "").strip()[:2000]
    if not text:
        raise Error("Write a note first.")
    db.insert("notes", {"entity": entity, "entity_id": row_id, "text": text, "author": user["name"],
                        "created_at": db.now()})
    db.audit(user["name"], "note added", entity, row_id, text)


def convert(user, lead_id):
    """Turn an enquiry into a patient record."""
    need(user, "create", "patients")
    lead = get(user, "leads", lead_id)
    if lead["patient_id"]:
        return lead["patient_id"]
    patient = save(user, "patients", {
        "name": lead["name"] or "Unnamed patient", "phone": lead["phone"], "area": lead["area"],
        "requirements": "\n".join(x for x in (lead["service"], lead["requirements"]) if x), "consent": lead["consent"]})
    db.update("leads", lead_id, {"patient_id": patient["id"]})
    db.run("UPDATE visits SET patient_id=? WHERE lead_id=? AND patient_id IS NULL", patient["id"], lead_id)
    save(user, "leads", {"status": "Won"}, lead_id)
    return patient["id"]


def dashboard(user):
    t = db.today()
    out = {"date": t, "cards": {}, "followups": [], "visits": [], "tasks": [], "requests": [], "handovers": []}
    visits = listing(user, "visits", limit=10_000)
    tasks = [x for x in listing(user, "tasks", limit=10_000) if x["status"] in ("Open", "In progress")]
    out["visits"] = sorted([v for v in visits if v["visit_date"] >= t and v["status"] == "Confirmed"],
                           key=lambda v: (v["visit_date"], v["visit_time"]))[:8]
    out["tasks"] = sorted([x for x in tasks if x["due_date"] and x["due_date"] <= t], key=lambda x: x["due_date"])[:10]
    out["cards"]["Visits today"] = [sum(v["visit_date"] == t and v["status"] in ("Confirmed", "Completed")
                                        for v in visits), "#visits"]
    out["cards"]["Tasks due"] = [sum(bool(x["due_date"]) and x["due_date"] <= t for x in tasks), "#tasks"]
    if can(user, "view", "leads"):
        leads = listing(user, "leads", limit=10_000)
        active = [x for x in leads if x["status"] not in ("Won", "Lost")]
        due = sorted([x for x in active if x["next_followup"] and x["next_followup"] <= t],
                     key=lambda x: x["next_followup"])
        out["followups"] = due[:10]
        out["cards"] = {"New enquiries": [sum(x["status"] == "New" for x in leads), "#leads"],
                        "Follow-ups due": [len(due), "#leads"],
                        "Overdue": [sum(x["next_followup"] < t for x in due), "#leads"], **out["cards"]}
        out["cards"]["Active patients"] = [len(listing(user, "patients", filters={"status": "Active"},
                                                       limit=10_000)), "#patients"]
        out["requests"] = [v for v in visits if v["status"] == "Requested"][:8]
        out["handovers"] = db.q("SELECT id,name,channel FROM conversations WHERE paused=1 ORDER BY updated_at DESC")
    if can(user, "view", "invoices"):
        total = db.one("SELECT COALESCE(SUM(amount),0) s FROM invoices WHERE status='Pending'")["s"]
        out["cards"]["Pending payments"] = [f"₹{total:,.0f}", "#invoices"]
    return out


def summary_text(user):
    d = dashboard(user)
    lines = [f"*Daily summary {d['date']}*"]
    lines += [f"{label}: {value}" for label, (value, _) in d["cards"].items()]
    if d["followups"]:
        lines.append("\nFollow-ups: " + ", ".join(f"#{x['id']} {x['name'] or x['phone']}" for x in d["followups"][:5]))
    return "\n".join(lines)
