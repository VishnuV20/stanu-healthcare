"""SQLite storage, settings and audit history."""
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
_local = threading.local()
_path = {"db": None}


def now():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M")


def today(offset=0):
    return (datetime.now(IST) + timedelta(days=offset)).strftime("%Y-%m-%d")


SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '', username TEXT UNIQUE,
  password_hash TEXT DEFAULT '', role TEXT NOT NULL DEFAULT 'staff', can_billing INTEGER DEFAULT 0,
  wa_access INTEGER DEFAULT 0, availability TEXT DEFAULT 'Available', active INTEGER DEFAULT 1,
  area TEXT DEFAULT '', skills TEXT DEFAULT '', last_inbound TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS leads(
  id INTEGER PRIMARY KEY, name TEXT DEFAULT '', phone TEXT DEFAULT '', source TEXT DEFAULT 'Phone',
  service TEXT DEFAULT '', area TEXT DEFAULT '', urgency TEXT DEFAULT '', start_date TEXT DEFAULT '',
  visit_timing TEXT DEFAULT '', requirements TEXT DEFAULT '', owner_id INTEGER, status TEXT DEFAULT 'New',
  next_followup TEXT DEFAULT '', consent INTEGER DEFAULT 1, patient_id INTEGER, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS patients(
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, phone TEXT DEFAULT '', age TEXT DEFAULT '', gender TEXT DEFAULT '',
  address TEXT DEFAULT '', area TEXT DEFAULT '', emergency_name TEXT DEFAULT '', emergency_phone TEXT DEFAULT '',
  requirements TEXT DEFAULT '', caregiver_id INTEGER, status TEXT DEFAULT 'Active', consent INTEGER DEFAULT 1,
  created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, title TEXT NOT NULL, assignee_id INTEGER, due_date TEXT DEFAULT '',
  status TEXT DEFAULT 'Open', kind TEXT DEFAULT 'General', lead_id INTEGER, patient_id INTEGER,
  details TEXT DEFAULT '', reminded TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS visits(
  id INTEGER PRIMARY KEY, patient_id INTEGER, lead_id INTEGER, caregiver_id INTEGER, visit_date TEXT DEFAULT '',
  visit_time TEXT DEFAULT '', service TEXT DEFAULT '', status TEXT DEFAULT 'Requested', notes TEXT DEFAULT '',
  reminded TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, number TEXT UNIQUE, patient_id INTEGER NOT NULL, invoice_date TEXT,
  description TEXT NOT NULL, quantity REAL DEFAULT 1, rate REAL DEFAULT 0, amount REAL DEFAULT 0,
  status TEXT DEFAULT 'Pending', paid_date TEXT DEFAULT '', mode TEXT DEFAULT '', created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS notes(
  id INTEGER PRIMARY KEY, entity TEXT, entity_id INTEGER, text TEXT, author TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS conversations(
  id INTEGER PRIMARY KEY, channel TEXT, external_id TEXT, name TEXT DEFAULT '', lead_id INTEGER,
  step TEXT DEFAULT '', data TEXT DEFAULT '{}', paused INTEGER DEFAULT 0, simulated INTEGER DEFAULT 0,
  last_inbound TEXT DEFAULT '', updated_at TEXT, UNIQUE(channel, external_id));
CREATE TABLE IF NOT EXISTS messages(
  id INTEGER PRIMARY KEY, conversation_id INTEGER, direction TEXT, sender TEXT, text TEXT,
  status TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS processed(mid TEXT PRIMARY KEY, created_at TEXT);
CREATE TABLE IF NOT EXISTS notifications(
  id INTEGER PRIMARY KEY, user_id INTEGER, text TEXT, link TEXT DEFAULT '', seen INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS faqs(id INTEGER PRIMARY KEY, question TEXT, keywords TEXT, answer TEXT);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, at TEXT, actor TEXT, action TEXT, entity TEXT, entity_id INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
"""

DEFAULT_SETTINGS = {
    "business_name": "Home Care Services",
    "business_phone": "",
    "services": "Nursing care, Elderly care, Caregiver / attender, Physiotherapy at home, Baby care",
    "service_areas": "Please share your area and our team will confirm availability.",
    "timings": "Office: Monday to Saturday, 9 AM to 6 PM.",
    "welcome": "Vanakkam! Welcome to {business}. I can help you with our home care services.",
    "default_owner": "",
    "routing": "",
    "summary_time": "20:00",
    "summary_last": "",
    "reminder_time": "09:00",
    "ai_enabled": "0",
}

DEFAULT_FAQS = [
    ("What services do you offer?", "services,service,offer,provide", "We offer: {services}."),
    ("Which areas do you serve?", "area,areas,location,where", "{service_areas}"),
    ("What are your timings?", "timing,timings,hours,open,time", "{timings}"),
    ("How do I book?", "book,booking,appointment,process,enquiry",
     "Reply BOOK and answer a few short questions. Our team will call to confirm caregiver availability."),
    ("What does it cost?", "price,cost,charge,charges,fee,fees,rate",
     "Charges depend on the care needed and the hours. Reply BOOK and our team will share a quote."),
]


def init(path):
    _path["db"] = path
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    con = conn()
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    for key, value in DEFAULT_SETTINGS.items():
        con.execute("INSERT OR IGNORE INTO settings VALUES(?,?)", (key, value))
    if not con.execute("SELECT 1 FROM faqs").fetchone():
        con.executemany("INSERT INTO faqs(question,keywords,answer) VALUES(?,?,?)", DEFAULT_FAQS)


def conn():
    """One autocommit connection per thread."""
    if getattr(_local, "path", None) != _path["db"]:
        con = sqlite3.connect(_path["db"], timeout=20, isolation_level=None)
        con.row_factory = sqlite3.Row
        _local.con, _local.path = con, _path["db"]
    return _local.con


def q(sql, *args):
    return [dict(r) for r in conn().execute(sql, args).fetchall()]


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


def run(sql, *args):
    return conn().execute(sql, args).lastrowid


def insert(table, data):
    keys = list(data)
    return run(f"INSERT INTO {table}({','.join(keys)}) VALUES({','.join('?' * len(keys))})",
               *[data[k] for k in keys])


def update(table, row_id, data):
    if data:
        run(f"UPDATE {table} SET {','.join(k + '=?' for k in data)} WHERE id=?", *data.values(), row_id)


def setting(key):
    row = one("SELECT value FROM settings WHERE key=?", key)
    return row["value"] if row else ""


def set_setting(key, value):
    run("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)


def audit(actor, action, entity, entity_id, detail=""):
    if isinstance(detail, dict):
        detail = json.dumps(detail, ensure_ascii=False)
    insert("audit", {"at": now(), "actor": actor, "action": action, "entity": entity,
                     "entity_id": entity_id, "detail": detail})
