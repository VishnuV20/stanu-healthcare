"""Run with:  python -m unittest discover tests"""
import hashlib
import hmac
import json
import os
import tempfile
import unittest

from app import bot, channels, core, db
from app.server import create_app

H = {"X-CRM": "1"}


class CRMTest(unittest.TestCase):
    def setUp(self):
        for key in ("WHATSAPP_TOKEN", "PAGE_ACCESS_TOKEN", "AI_API_KEY", "META_APP_SECRET"):
            os.environ.pop(key, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(os.path.join(self.tmp.name, "t.db"))
        self.admin = self.app.test_client()
        r = self.admin.post("/api/setup", headers=H, json={"code": self.app.config["SETUP_CODE"], "name": "Owner",
                            "username": "owner", "password": "password123", "business": "Test Care"})
        self.assertEqual(r.status_code, 200)

    def tearDown(self):
        self.tmp.cleanup()

    def post(self, path, data, client=None, code=200):
        r = (client or self.admin).post("/api/" + path, headers=H, json=data)
        self.assertEqual(r.status_code, code, r.get_json())
        return r.get_json()

    def make_user(self, username, role, phone="", **extra):
        user = self.post("records/users", {"name": username.title(), "username": username, "role": role,
                         "phone": phone, "password": "password123", "active": True,
                         "availability": "Available", **extra})
        client = self.app.test_client()
        self.post("login", {"username": username, "password": "password123"}, client)
        return user, client

    def say(self, text, who="9876511111", channel="WhatsApp"):
        sender = core.digits(who) if channel == "WhatsApp" else who
        bot.incoming(channel, sender, text, simulated=True)
        return db.one("SELECT text FROM messages WHERE direction='out' ORDER BY id DESC")["text"]

    def test_login_required_and_csrf(self):
        anon = self.app.test_client()
        self.assertEqual(anon.get("/api/records/leads").status_code, 401)
        self.assertEqual(self.admin.post("/api/records/leads", json={"name": "x"}).status_code, 400)
        self.post("setup", {}, anon, 403)

    def test_login_lockout(self):
        anon = self.app.test_client()
        for _ in range(5):
            self.post("login", {"username": "nobody", "password": "bad"}, anon, 401)
        self.post("login", {"username": "nobody", "password": "bad"}, anon, 429)

    def test_lead_followup_and_convert(self):
        lead = self.post("records/leads", {"name": "Anu", "phone": "98765 43210", "next_followup": "2020-01-01"})
        self.assertEqual(lead["phone"], "919876543210")
        task = db.one("SELECT * FROM tasks WHERE lead_id=?", lead["id"])
        self.assertEqual(task["due_date"], "2020-01-01")
        self.assertEqual(self.admin.get("/api/dashboard").get_json()["cards"]["Overdue"][0], 1)
        pid = self.post(f"leads/{lead['id']}/convert", {})["patient_id"]
        self.assertEqual(db.one("SELECT name FROM patients WHERE id=?", pid)["name"], "Anu")
        self.assertEqual(db.one("SELECT status FROM tasks WHERE id=?", task["id"])["status"], "Done")

    def test_permissions(self):
        carer, client = self.make_user("kala", "caregiver")
        mine = self.post("records/patients", {"name": "Mine", "caregiver_id": carer["id"]})
        other = self.post("records/patients", {"name": "Other"})
        names = [p["name"] for p in client.get("/api/records/patients").get_json()]
        self.assertEqual(names, ["Mine"])
        self.assertEqual(client.get(f"/api/records/patients/{other['id']}").status_code, 404)
        self.assertEqual(client.get("/api/records/leads").status_code, 403)
        self.assertEqual(client.get("/api/reports/patients.csv").status_code, 403)
        visit = self.post("records/visits", {"patient_id": mine["id"], "caregiver_id": carer["id"],
                                             "visit_date": db.today(1), "status": "Confirmed"})
        done = self.post(f"records/visits/{visit['id']}",
                         {"status": "Completed", "notes": "ok", "visit_date": "2000-01-01"}, client)
        self.assertEqual((done["status"], done["visit_date"]), ("Completed", db.today(1)))
        _, staff = self.make_user("sam", "staff")
        self.assertEqual(staff.get("/api/records/invoices").status_code, 403)
        self.assertEqual(staff.get("/api/settings").status_code, 403)
        users = staff.get("/api/records/users").get_json()
        self.assertNotIn("password_hash", users[0])

    def test_double_booking_blocked(self):
        carer, _ = self.make_user("kala", "caregiver")
        p = self.post("records/patients", {"name": "P"})
        visit = {"patient_id": p["id"], "caregiver_id": carer["id"], "visit_date": db.today(1),
                 "visit_time": "10:00", "status": "Confirmed"}
        self.post("records/visits", visit)
        self.post("records/visits", visit, code=400)

    def test_billing_and_csv(self):
        p = self.post("records/patients", {"name": "=HYPERLINK(1)"})
        inv = self.post("records/invoices", {"patient_id": p["id"], "description": "Care", "quantity": 3, "rate": 500})
        self.assertEqual((inv["amount"], inv["status"]), (1500, "Pending"))
        self.assertTrue(inv["number"].startswith("INV-"))
        paid = self.post(f"records/invoices/{inv['id']}", {"status": "Paid", "mode": "UPI"})
        self.assertEqual(paid["paid_date"], db.today())
        csv = self.admin.get("/api/reports/patients.csv").get_data(as_text=True)
        self.assertIn("'=HYPERLINK", csv)

    def test_chatbot_full_journey(self):
        self.assertIn("Test Care", self.say("Hi"))
        self.assertIn("What care", self.say("I need a caregiver"))
        self.assertIn("area", self.say("1"))
        self.say("Adyar")
        self.say("tomorrow")
        self.say("10 am")
        self.assertIn("not yet a confirmed booking", self.say("Latha"))
        lead = db.one("SELECT * FROM leads")
        self.assertEqual((lead["name"], lead["area"], lead["urgency"], lead["service"]),
                         ("Latha", "Adyar", "Urgent", "Nursing care"))
        self.assertEqual(db.one("SELECT status FROM visits")["status"], "Requested")
        self.assertEqual(db.one("SELECT COUNT(*) n FROM leads")["n"], 1)
        self.assertTrue(db.one("SELECT 1 FROM tasks WHERE kind='Follow-up' AND status='Open'"))

    def test_chatbot_faq_medical_and_handover(self):
        self.assertIn("9 AM", self.say("What are your timings?", "fb1", "Messenger"))
        self.assertIn("medical", self.say("Which tablet for fever?", "fb1", "Messenger"))
        before = db.one("SELECT COUNT(*) n FROM messages WHERE direction='out'")["n"]
        bot.incoming("Messenger", "fb1", "hello?", simulated=True)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM messages WHERE direction='out'")["n"], before)
        self.assertIn("108", self.say("He is not breathing", "ig1", "Instagram"))

    def test_ordinary_requests_are_not_escalated(self):
        for i, text in enumerate(("I need a caregiver for an elderly person", "Need a nurse for daily injection",
                                  "Looking for nursing staff, 1 pm fits me")):
            self.assertIn("What care", self.say(text, f"ok{i}", "Messenger"), text)
        self.assertIn("reply to you", self.say("I want to talk to someone", "h1", "Messenger"))
        self.assertIn("medical", self.say("Should I increase his dose?", "m1", "Messenger"))

    def test_whatsapp_commands(self):
        self.make_user("priya", "staff", "9000000002", wa_access=True)
        who = "9000000002"
        self.assertIn("added", self.say("add Gopal, 9876543210, Nursing care, Porur", who))
        self.assertIn("Gopal", self.say("find gopal", who))
        self.assertIn("now Contacted", self.say("status 1 contacted", who))
        self.assertIn("Note saved", self.say("note 1 called once", who))
        self.assertIn(db.today(1), self.say("followup 1 tomorrow", who))
        self.assertIn("assigned", self.say("task Call family, me, today", who))
        self.assertIn("permission", self.say("payments", who))
        self.assertIn("Daily summary", self.say("6", who))
        self.assertIn("CRM menu", self.say("gibberish", who))

    def test_whatsapp_needs_access(self):
        self.make_user("nowa", "staff", "9000000009")
        self.assertIn("not enabled", self.say("leads", "9000000009"))

    def test_webhook_signature_and_duplicates(self):
        payload = json.dumps({"object": "whatsapp_business_account", "entry": [{"changes": [{"value": {
            "messages": [{"from": "919812345678", "id": "wamid.1", "text": {"body": "Hi"}}]}}]}]}).encode()
        c = self.app.test_client()
        self.assertEqual(c.post("/webhook", data=payload).status_code, 403)
        os.environ["META_APP_SECRET"] = "s3cret"
        sig = "sha256=" + hmac.new(b"s3cret", payload, hashlib.sha256).hexdigest()
        for _ in range(2):
            r = c.post("/webhook", data=payload, headers={"X-Hub-Signature-256": sig},
                       content_type="application/json")
            self.assertEqual(r.status_code, 200)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM messages WHERE direction='in'")["n"], 1)

    def test_messaging_window(self):
        os.environ["WHATSAPP_TOKEN"] = os.environ["WHATSAPP_PHONE_ID"] = "x"
        try:
            self.assertIn("skipped", channels.deliver("WhatsApp", "91", "hi", ""))
        finally:
            del os.environ["WHATSAPP_TOKEN"], os.environ["WHATSAPP_PHONE_ID"]

    def test_scheduler_reminds_once(self):
        self.post("records/tasks", {"title": "Old", "assignee_id": 1, "due_date": "2020-01-01"})
        db.set_setting("reminder_time", "00:00")
        db.set_setting("summary_time", "00:00")
        channels.tick()
        channels.tick()
        self.assertEqual(db.one("SELECT COUNT(*) n FROM notifications WHERE text LIKE 'OVERDUE%'")["n"], 1)
        self.assertEqual(db.one("SELECT COUNT(*) n FROM notifications WHERE text LIKE '*Daily%'")["n"], 1)


if __name__ == "__main__":
    unittest.main()
