"""Meta channels: sending, messaging-window rules, alerts, reminders and daily summaries."""
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta

from . import db

log = logging.getLogger("crm")


def env(key, default=""):
    return os.environ.get(key, default).strip()


def graph(path, token, payload=None):
    url = f"https://graph.facebook.com/{env('GRAPH_VERSION', 'v27.0')}/{path}"
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode() if payload else None,
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=15) as response:
        return json.load(response)


def configured(channel):
    if channel == "WhatsApp":
        return bool(env("WHATSAPP_TOKEN") and env("WHATSAPP_PHONE_ID"))
    return bool(env("PAGE_ACCESS_TOKEN"))


def window_open(last_inbound):
    """Meta allows free-form messages only within 24 hours of the person's last message."""
    if not last_inbound:
        return False
    then = datetime.strptime(last_inbound, "%Y-%m-%d %H:%M").replace(tzinfo=db.IST)
    return datetime.now(db.IST) - then < timedelta(hours=24)


def deliver(channel, to, text, last_inbound, template=None, simulated=False):
    """Returns a status: sent, simulated, skipped (why) or failed."""
    if simulated or not configured(channel):
        return "simulated"
    try:
        if channel == "WhatsApp":
            payload = {"messaging_product": "whatsapp", "to": to}
            if window_open(last_inbound):
                payload.update(type="text", text={"body": text[:4000]})
            elif template and env(template):
                # An approved template with one body variable.
                payload.update(type="template", template={
                    "name": env(template), "language": {"code": env("TEMPLATE_LANGUAGE", "en")},
                    "components": [{"type": "body", "parameters": [
                        {"type": "text", "text": " ".join(text.split())[:900]}]}]})
            else:
                return "skipped (outside 24h window, no approved template)"
            graph(f"{env('WHATSAPP_PHONE_ID')}/messages", env("WHATSAPP_TOKEN"), payload)
        else:
            if not window_open(last_inbound):
                return "skipped (outside 24h window)"
            graph("me/messages", env("PAGE_ACCESS_TOKEN"),
                  {"recipient": {"id": to}, "messaging_type": "RESPONSE", "message": {"text": text[:1900]}})
        return "sent"
    except Exception as exc:  # network and API errors must never break the CRM
        log.warning("%s send failed: %s", channel, exc)
        return "failed"


def send(conversation, text, sender="bot", template=None):
    status = deliver(conversation["channel"], conversation["external_id"], text, conversation["last_inbound"],
                     template, bool(conversation["simulated"]))
    db.insert("messages", {"conversation_id": conversation["id"], "direction": "out", "sender": sender,
                           "text": text, "status": status, "created_at": db.now()})
    return status


def notify(user_id, text, link=""):
    """In-app alert, plus WhatsApp for staff who have it enabled."""
    if not user_id:
        return
    db.insert("notifications", {"user_id": user_id, "text": text, "link": link, "created_at": db.now()})
    user = db.one("SELECT * FROM users WHERE id=? AND active=1", user_id)
    if user and user["wa_access"] and user["phone"] and configured("WhatsApp"):
        threading.Thread(target=deliver, daemon=True,
                         args=("WhatsApp", user["phone"], text, user["last_inbound"], "TEMPLATE_STAFF_ALERT")).start()


def visit_message(visit, kind):
    """Booking confirmation or reminder to the customer, only with consent and an existing chat."""
    person = None
    if visit["patient_id"]:
        person = db.one("SELECT * FROM patients WHERE id=?", visit["patient_id"])
    person = person or db.one("SELECT * FROM leads WHERE id=?", visit["lead_id"])
    if not person or not person["consent"]:
        return
    conversation = db.one("SELECT c.* FROM conversations c JOIN leads l ON l.id=c.lead_id "
                          "WHERE l.id=? OR l.patient_id=? ORDER BY c.last_inbound DESC",
                          visit["lead_id"], visit["patient_id"])
    if not conversation and person["phone"]:
        if not configured("WhatsApp"):
            return
        conversation = {"id": None, "channel": "WhatsApp", "external_id": person["phone"],
                        "last_inbound": "", "simulated": 0}
    if not conversation:
        return
    business = db.setting("business_name")
    when = f"{visit['visit_date']} {visit['visit_time']}".strip()
    text = (f"{business}: your visit is confirmed for {when}." if kind == "confirmation"
            else f"{business}: reminder of your visit on {when}.")
    status = send(conversation, text, "system", "TEMPLATE_VISIT")
    db.audit("system", f"visit {kind}: {status}", "visits", visit["id"])


def tick():
    """Run once a minute: follow-up reminders, visit reminders and the owner summary."""
    from . import core
    clock = db.now()[11:]
    today = db.today()
    if clock >= db.setting("reminder_time"):
        for task in db.q("SELECT * FROM tasks WHERE status IN ('Open','In progress') AND due_date<>'' "
                         "AND due_date<=? AND reminded<>?", today, today):
            word = "OVERDUE" if task["due_date"] < today else "Due today"
            notify(task["assignee_id"], f"{word}: {task['title']}", f"#tasks/{task['id']}")
            db.update("tasks", task["id"], {"reminded": today})
        for visit in db.q("SELECT * FROM visits WHERE status='Confirmed' AND visit_date=? AND reminded=''",
                          db.today(1)):
            db.update("visits", visit["id"], {"reminded": today})
            visit_message(visit, "reminder")
    if clock >= db.setting("summary_time") and db.setting("summary_last") != today:
        db.set_setting("summary_last", today)
        for owner in db.q("SELECT * FROM users WHERE role='admin' AND active=1"):
            text = core.summary_text(owner)
            db.insert("notifications", {"user_id": owner["id"], "text": text, "created_at": db.now()})
            if owner["wa_access"] and owner["phone"]:
                status = deliver("WhatsApp", owner["phone"], text, owner["last_inbound"], "TEMPLATE_SUMMARY")
                db.audit("system", f"daily summary: {status}", "users", owner["id"])


def start_scheduler():
    def loop():
        while True:
            try:
                tick()
            except Exception:
                log.exception("scheduler error")
            time.sleep(60)
    threading.Thread(target=loop, daemon=True).start()
