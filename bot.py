"""Customer chatbot (all channels) and WhatsApp commands for staff."""
import json
import re
import urllib.request

from . import db, core, channels

SYSTEM = {"id": 0, "name": "Chatbot", "role": "admin", "can_billing": 0}

EMERGENCY = re.compile(r"\b(emergency|unconscious|not breathing|chest pain|heart attack|having a stroke|bleeding|"
                       r"seizure|having fits|collapsed|suicide)\b", re.I)
MEDICAL = re.compile(r"\b(medicine|medication|tablet|dose|dosage|injection|fever|pain|sugar level|blood pressure|"
                     r"symptom|diagnos\w*|treatment|prescription|wound)\b", re.I)
ADVICE = re.compile(r"\b(dose|dosage|prescription|diagnos\w*|should i|can i give|shall i)\b", re.I)
HUMAN = re.compile(r"^\W*(person|human|agent)\W*$|\b(call me|(speak|talk) (to|with)|real person|human agent)\b", re.I)
START = re.compile(r"\b(book|booking|need|require|want|looking|caregiver|care taker|caretaker|nurse|"
                   r"attender|physio\w*)\b", re.I)
GREETING = re.compile(r"^\W*(hi+|hello|hey|vanakkam|namaste|good (morning|afternoon|evening)|menu|start)\W*$", re.I)
QUESTION = re.compile(r"\?|^(what|where|when|how|which|do|does|is|are|can)\b", re.I)

STEPS = ["service", "area", "start_date", "visit_timing", "name", "phone"]


def fill(text):
    values = {k: db.setting(k) for k in ("services", "service_areas", "timings", "business_phone")}
    values["business"] = db.setting("business_name")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def services():
    return [s.strip() for s in db.setting("services").split(",") if s.strip()]


def question_for(step):
    if step == "service":
        options = "\n".join(f"{i}. {s}" for i, s in enumerate(services(), 1))
        return f"What care do you need? Reply with a number or type it.\n{options}"
    return {"area": "Which area or locality is the care needed in?",
            "start_date": "When should the care start? (for example: today, tomorrow, 20 Dec)",
            "visit_timing": "What time suits you for a visit or a call back?",
            "name": "May I have your name, please?",
            "phone": "Please share your 10-digit mobile number so our team can call you."}[step]


def match_faq(text):
    words = set(re.findall(r"\w+", text.lower()))
    scored = [(len(words & {k.strip().lower() for k in f["keywords"].split(",")}), f)
              for f in db.q("SELECT * FROM faqs")]
    score, faq = max(scored, key=lambda s: s[0], default=(0, None))
    return fill(faq["answer"]) if score else None


def ai(prompt, text):
    """Optional model call (any OpenAI-compatible API, Groq by default). Returns None when off or failing."""
    key = channels.env("AI_API_KEY")
    if db.setting("ai_enabled") != "1" or not key:
        return None
    body = {"model": channels.env("AI_MODEL", "openai/gpt-oss-20b"), "max_tokens": 600, "temperature": 0,
            "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": text[:1000]}]}
    request = urllib.request.Request(
        channels.env("AI_URL", "https://api.groq.com/openai/v1/chat/completions"), data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "homecare-crm"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return (json.load(response)["choices"][0]["message"]["content"] or "").strip() or None
    except Exception as exc:
        channels.log.warning("AI call failed: %s", exc)
        return None


def ai_faq(text):
    content = "\n".join(f"Q: {f['question']}\nA: {fill(f['answer'])}" for f in db.q("SELECT * FROM faqs"))
    reply = ai("You answer enquiries for a home care business using ONLY the approved content below. Never give "
               "medical advice, prices or promises that are not in it. If it does not answer the question, reply "
               f"exactly UNKNOWN.\n\n{content}", text)
    return None if not reply or "UNKNOWN" in reply.upper() else reply


# ---------- customer conversations ----------
def conversation_for(channel, external_id, name, simulated):
    row = db.one("SELECT * FROM conversations WHERE channel=? AND external_id=?", channel, external_id)
    if not row:
        db.insert("conversations", {"channel": channel, "external_id": external_id, "name": name or "",
                                    "simulated": int(simulated), "updated_at": db.now()})
        row = db.one("SELECT * FROM conversations WHERE channel=? AND external_id=?", channel, external_id)
    return row


def ensure_lead(conv):
    """Every channel contact becomes one enquiry; repeat messages update it."""
    lead = db.one("SELECT * FROM leads WHERE id=?", conv["lead_id"])
    if lead and lead["status"] not in ("Won", "Lost"):
        return lead
    phone = core.digits(conv["external_id"]) if conv["channel"] == "WhatsApp" else ""
    lead = phone and db.one("SELECT * FROM leads WHERE phone=? AND status NOT IN ('Won','Lost') ORDER BY id DESC", phone)
    if not lead:
        lead = core.save(SYSTEM, "leads", {"name": conv["name"] or f"{conv['channel']} enquiry", "phone": phone,
                                           "source": conv["channel"]})
    db.update("conversations", conv["id"], {"lead_id": lead["id"]})
    conv["lead_id"] = lead["id"]
    return lead


def handover(conv, lead, reason, reply):
    db.update("conversations", conv["id"], {"paused": 1, "step": "", "updated_at": db.now()})
    channels.send(conv, reply)
    channels.notify(lead["owner_id"], f"Customer needs a person ({reason}): {lead['name']}", f"#inbox/{conv['id']}")
    db.audit("Chatbot", "handover", "leads", lead["id"], reason)


def parse_answer(step, text, data):
    """Returns the accepted value, or None to ask again."""
    text = text.strip()[:200]
    if step == "service" and text.isdigit():
        options = services()
        return options[int(text) - 1] if 1 <= int(text) <= len(options) else None
    if step == "phone":
        number = core.digits(text)
        return number if 11 <= len(number) <= 13 else None
    return text or None


def urgency_of(start):
    s = start.lower()
    if re.search(r"today|now|urgent|immediate|asap|tonight|tomorrow", s):
        return "Urgent"
    return "This week" if re.search(r"week|day|mon|tue|wed|thu|fri|sat|sun", s) else "Later"


def finish(conv, lead, data):
    values = {k: data[k] for k in STEPS if data.get(k)}
    values["urgency"] = urgency_of(data.get("start_date", ""))
    values["next_followup"] = db.today()
    values["owner_id"] = core.route({**lead, **values})
    core.save(SYSTEM, "leads", values, lead["id"], actor="Chatbot")
    if not db.one("SELECT 1 FROM visits WHERE lead_id=? AND status='Requested'", lead["id"]):
        core.save(SYSTEM, "visits", {
            "lead_id": lead["id"], "visit_date": db.today(1), "service": data.get("service", ""), "status": "Requested",
            "notes": f"Customer asked: start {data.get('start_date')}, preferred time {data.get('visit_timing')}. "
                     "Set the actual date before confirming."}, actor="Chatbot")
    db.update("conversations", conv["id"], {"step": "", "data": "{}"})
    channels.notify(values["owner_id"], f"{values['urgency']} appointment request from {data.get('name')}: "
                                        f"{data.get('service')} in {data.get('area')}", f"#leads/{lead['id']}")
    channels.send(conv, f"Thank you {data.get('name')}. Your request for {data.get('service')} in {data.get('area')} "
                        "is recorded. This is not yet a confirmed booking: our team will call you to confirm "
                        "caregiver availability.")


def ask_next(conv, data, prefix=""):
    for step in STEPS:
        if not data.get(step):
            db.update("conversations", conv["id"], {"step": step, "data": json.dumps(data)})
            channels.send(conv, prefix + question_for(step))
            return False
    return True


def incoming(channel, external_id, text, name="", mid=None, simulated=False):
    """Entry point for every inbound message from a customer or staff member."""
    if mid:
        if db.one("SELECT 1 FROM processed WHERE mid=?", mid):
            return
        db.insert("processed", {"mid": mid, "created_at": db.now()})
    text = (text or "").strip()[:1500]
    if channel == "WhatsApp":
        staff = db.one("SELECT * FROM users WHERE phone=? AND active=1", core.digits(external_id))
        if staff:
            return staff_message(staff, external_id, text, simulated)

    conv = conversation_for(channel, external_id, name, simulated)
    db.update("conversations", conv["id"], {"last_inbound": db.now(), "updated_at": db.now()})
    conv["last_inbound"] = db.now()
    db.insert("messages", {"conversation_id": conv["id"], "direction": "in", "sender": "customer",
                           "text": text or "[attachment]", "created_at": db.now()})
    lead = ensure_lead(conv)
    data = json.loads(conv["data"] or "{}")

    if text.upper() == "STOP":
        db.update("leads", lead["id"], {"consent": 0})
        if lead["patient_id"]:
            db.update("patients", lead["patient_id"], {"consent": 0})
        db.audit("Chatbot", "opted out of messages", "leads", lead["id"])
        return channels.send(conv, "You will not receive reminders from us. Message any time if you need help.")
    if EMERGENCY.search(text):
        return handover(conv, lead, "possible emergency",
                        "If this is a medical emergency, please call 108 or go to the nearest hospital now. "
                        "I have also alerted our team.")
    if conv["paused"]:
        channels.notify(lead["owner_id"], f"New message from {lead['name']}: {text[:100]}", f"#inbox/{conv['id']}")
        return
    # "I need a nurse for injections" is a booking; "which tablet for fever?" is a medical question.
    booking = conv["step"] or START.search(text)
    if ADVICE.search(text) or (MEDICAL.search(text) and (QUESTION.search(text) or not booking)):
        return handover(conv, lead, "medical question",
                        "I can't advise on medical questions. I have asked our qualified staff to contact you.")
    if HUMAN.search(text):
        return handover(conv, lead, "asked for a person", "Sure. Our team member will reply to you here shortly.")

    step = conv["step"]
    if step:
        if text.upper() in ("CANCEL", "EXIT"):
            db.update("conversations", conv["id"], {"step": "", "data": "{}"})
            return channels.send(conv, "No problem, I have stopped. Reply BOOK whenever you are ready.")
        faq = QUESTION.search(text) and match_faq(text)
        if faq:
            return channels.send(conv, f"{faq}\n\n{question_for(step)}")
        value = parse_answer(step, text, data)
        if value is None:
            return channels.send(conv, "Sorry, I didn't get that.\n" + question_for(step))
        data[step] = value
        # Save each answer straight away so nothing is lost if the customer stops midway.
        db.update("leads", lead["id"], {step: value, "updated_at": db.now()})
        if ask_next(conv, data):
            finish(conv, lead, data)
        return

    wants_care = START.search(text) and not QUESTION.search(text)
    if wants_care or text.upper() == "BOOK":
        data = {}
        if channel == "WhatsApp":
            data["phone"] = core.digits(external_id)
        ask_next(conv, data, "I'll note your requirement. (Reply CANCEL to stop.)\n\n")
        return
    if GREETING.match(text) or not text:
        return channels.send(conv, fill(db.setting("welcome")) +
                             "\n\nAsk about our services, areas or timings, or reply BOOK to request care. "
                             "Reply PERSON to talk to our team.")
    if re.fullmatch(r"\W*(thanks?|thank you|ok|okay|nandri)\W*", text, re.I):
        return channels.send(conv, "You're welcome. We're here if you need anything else.")
    answer = match_faq(text) or ai_faq(text)
    if answer:
        return channels.send(conv, answer + "\n\nReply BOOK to request care.")
    handover(conv, lead, "unanswered question", "Let me get our team to answer that. They will reply here shortly.")


# ---------- staff commands on WhatsApp ----------
HELP = """*CRM menu* - reply with a number or a command
1 Today's follow-ups
2 Today's tasks
3 Upcoming visits
4 My enquiries
5 Pending payments
6 Daily summary

*Enquiries*
add Name, mobile, care needed, area
find text
lead 12
status 12 Contacted
note 12 your note
followup 12 tomorrow

*Tasks and visits*
task title, username, date
done 5
visit 7 Completed optional notes

*Customers*
customer text"""

MENU = {"1": "followups", "2": "tasks", "3": "visits", "4": "leads", "5": "payments", "6": "summary"}


def parse_date(text):
    text = text.strip().lower()
    if text in ("today", "tomorrow"):
        return db.today(0 if text == "today" else 1)
    if re.fullmatch(r"\+\d{1,3}", text):
        return db.today(int(text[1:]))
    match = re.fullmatch(r"(\d{1,2})[-/](\d{1,2})[-/](\d{4})", text)
    return f"{match[3]}-{int(match[2]):02d}-{int(match[1]):02d}" if match else text


def lines(rows, fmt, empty="Nothing to show."):
    more = f"\n…and {len(rows) - 15} more in the web CRM." if len(rows) > 15 else ""
    return "\n".join(fmt(r) for r in rows[:15]) + more if rows else empty


def lead_line(x):
    return f"#{x['id']} {x['name']} · {x['service'] or '-'} · {x['status']} · follow-up {x['next_followup'] or '-'}"


def run_command(user, text):
    word, _, rest = text.strip().partition(" ")
    word, rest = MENU.get(word, word.lower()), rest.strip()

    def number_and_rest():
        head, _, tail = rest.partition(" ")
        if not head.lstrip("#").isdigit():
            raise core.Error(f"Please give the number, for example: {word} 12")
        return int(head.lstrip("#")), tail.strip()

    if word in ("help", "menu", "hi", "hello"):
        return HELP
    if word == "followups":
        core.need(user, "view", "leads")
        rows = [x for x in core.listing(user, "leads") if x["status"] not in ("Won", "Lost")
                and x["next_followup"] and x["next_followup"] <= db.today()]
        return lines(rows, lead_line, "No follow-ups due. 👍")
    if word in ("tasks", "overdue"):
        rows = [x for x in core.listing(user, "tasks") if x["status"] in ("Open", "In progress") and x["due_date"]
                and (x["due_date"] < db.today() if word == "overdue" else x["due_date"] <= db.today())
                and (user["role"] == "admin" or x["assignee_id"] == user["id"])]
        return lines(rows, lambda x: f"#{x['id']} {x['title']} · due {x['due_date']}", "No tasks due.")
    if word == "visits":
        rows = sorted([v for v in core.listing(user, "visits") if v["visit_date"] >= db.today()
                       and v["status"] in ("Confirmed", "Requested")], key=lambda v: (v["visit_date"], v["visit_time"]))
        return lines(rows, lambda v: f"#{v['id']} {v['visit_date']} {v['visit_time']} · "
                     f"{v['patient_name'] or v['lead_name']} · {v['status']} · {v['caregiver_name'] or 'unassigned'}",
                     "No upcoming visits.")
    if word == "leads":
        rows = [x for x in core.listing(user, "leads", filters={"owner_id": user["id"]})
                if x["status"] not in ("Won", "Lost")]
        return lines(rows, lead_line, "No open enquiries assigned to you.")
    if word == "find":
        return lines(core.listing(user, "leads", search=rest), lead_line, "No matching enquiry.")
    if word == "lead":
        x = core.get(user, "leads", number_and_rest()[0])
        notes = db.q("SELECT text FROM notes WHERE entity='leads' AND entity_id=? ORDER BY id DESC LIMIT 3", x["id"])
        return (f"{lead_line(x)}\nPhone: {x['phone'] or '-'}\nArea: {x['area'] or '-'}\n"
                f"Needs: {x['requirements'] or '-'}" + "".join(f"\n• {n['text']}" for n in notes))
    if word == "add":
        parts = [p.strip() for p in rest.split(",")]
        if len(parts) < 2 or len(core.digits(parts[1])) < 11:
            raise core.Error("Use: add Name, mobile, care needed, area")
        parts += ["", ""]
        row = core.save(user, "leads", {"name": parts[0], "phone": parts[1], "service": parts[2], "area": parts[3],
                                        "source": "WhatsApp"})
        return f"Enquiry #{row['id']} added. Follow-up on {row['next_followup']}."
    if word == "status":
        row_id, value = number_and_rest()
        match = next((s for s in core.LEAD_STATUS if s.lower() == value.lower()), value)
        core.save(user, "leads", {"status": match}, row_id)
        return f"Enquiry #{row_id} is now {match}."
    if word == "note":
        row_id, value = number_and_rest()
        core.add_note(user, "leads", row_id, value)
        return f"Note saved on #{row_id}."
    if word == "followup":
        row_id, value = number_and_rest()
        row = core.save(user, "leads", {"next_followup": parse_date(value)}, row_id)
        return f"Next follow-up for #{row_id}: {row['next_followup'] or 'cleared'}."
    if word == "task":
        parts = [p.strip() for p in rest.split(",")]
        assignee = user
        if len(parts) > 1 and parts[1].lower() != "me":
            assignee = db.one("SELECT * FROM users WHERE username=? AND active=1", parts[1].lower())
            if not assignee:
                raise core.Error(f"No active user '{parts[1]}'.")
        row = core.save(user, "tasks", {"title": parts[0], "assignee_id": assignee["id"],
                                        "due_date": parse_date(parts[2]) if len(parts) > 2 else db.today()})
        return f"Task #{row['id']} assigned to {assignee['name']}, due {row['due_date']}."
    if word == "done":
        row_id = number_and_rest()[0]
        core.save(user, "tasks", {"status": "Done"}, row_id)
        return f"Task #{row_id} marked done."
    if word == "visit":
        row_id, value = number_and_rest()
        status, _, note = value.partition(" ")
        data = {"status": status.capitalize()}
        if note:
            data["notes"] = note
        core.save(user, "visits", data, row_id)
        return f"Visit #{row_id} updated to {data['status']}."
    if word == "customer":
        if not rest:
            raise core.Error("Use: customer name or mobile")
        return lines(core.listing(user, "patients", search=rest), lambda p: f"#{p['id']} {p['name']} · {p['phone']}\n"
                     f"  {p['address'] or p['area'] or '-'}\n  Emergency: {p['emergency_name']} {p['emergency_phone']}\n"
                     f"  Needs: {p['requirements'] or '-'}", "No matching customer.")
    if word == "payments":
        rows = core.listing(user, "invoices", filters={"status": "Pending"})
        total = sum(r["amount"] for r in rows)
        return lines(rows, lambda r: f"{r['number']} {r['patient_name']} ₹{r['amount']:,.0f}",
                     "No pending payments.") + (f"\nTotal pending: ₹{total:,.0f}" if rows else "")
    if word == "summary":
        return core.summary_text(user)
    return None


def staff_message(user, external_id, text, simulated):
    db.update("users", user["id"], {"last_inbound": db.now()})
    conv = conversation_for("WhatsApp", external_id, user["name"] + " (staff)", simulated)
    db.update("conversations", conv["id"], {"last_inbound": db.now(), "updated_at": db.now(),
                                            "name": user["name"] + " (staff)"})
    conv["last_inbound"] = db.now()
    db.insert("messages", {"conversation_id": conv["id"], "direction": "in", "sender": "staff", "text": text,
                           "created_at": db.now()})
    if not user["wa_access"]:
        return channels.send(conv, "WhatsApp commands are not enabled for you. Please ask the administrator.")
    data = json.loads(conv["data"] or "{}")
    if data.get("pending"):
        db.update("conversations", conv["id"], {"data": "{}"})
        if text.strip().lower() in ("yes", "y"):
            text = data["pending"]
    try:
        reply = run_command(user, text)
        if reply is None:
            suggestion = ai("Convert the staff request into exactly one CRM command from this list, using only "
                            f"details given. Reply with the command only, or UNKNOWN.\n{HELP}", text)
            if suggestion and "UNKNOWN" not in suggestion and "\n" not in suggestion:
                db.update("conversations", conv["id"], {"data": json.dumps({"pending": suggestion})})
                reply = f"Did you mean:\n{suggestion}\nReply YES to run it."
            else:
                reply = "I didn't understand.\n\n" + HELP
    except core.Error as exc:
        reply = str(exc)
    channels.send(conv, reply)
