"""Fictional sample data for trying the CRM."""
from werkzeug.security import generate_password_hash

from . import db, core


def seed():
    if db.one("SELECT 1 FROM users"):
        return
    def user(name, username, role, phone, **extra):
        return db.insert("users", {"name": name, "username": username, "role": role, "phone": phone,
                                   "password_hash": generate_password_hash("demo1234"),
                                   "created_at": db.now(), **extra})
    user("Admin (Demo)", "admin", "admin", "919000000001", wa_access=1, can_billing=1)
    priya = user("Priya", "priya", "staff", "919000000002", wa_access=1)
    meena = user("Meena", "meena", "caregiver", "919000000003", wa_access=1, area="Anna Nagar")
    ravi = user("Ravi", "ravi", "caregiver", "919000000004", area="Adyar", availability="Busy")
    db.set_setting("business_name", "Sample Home Care")
    admin = db.one("SELECT * FROM users WHERE username='admin'")

    def add(entity, **data):
        return core.save(admin, entity, data)
    p1 = add("patients", name="Mr. Raman (sample)", phone="9000000101", age="78", area="Anna Nagar",
             address="12, Sample Street, Anna Nagar", emergency_name="Suresh (son)", emergency_phone="9000000102",
             requirements="Elderly care, 12-hour day shift", caregiver_id=meena)
    p2 = add("patients", name="Mrs. Lakshmi (sample)", phone="9000000103", age="69", area="Adyar",
             requirements="Physiotherapy after knee surgery", caregiver_id=ravi)
    add("leads", name="Karthik (sample)", phone="9000000201", service="Nursing care", area="Velachery",
        source="Phone", urgency="Urgent", owner_id=priya, next_followup=db.today(-1))
    add("leads", name="Divya (sample)", phone="9000000202", service="Baby care", area="Porur",
        source="Instagram", owner_id=priya, next_followup=db.today(), status="Contacted")
    add("leads", name="Joseph (sample)", phone="9000000203", service="Elderly care", area="Tambaram",
        source="Referral", next_followup=db.today(3), status="Qualified")
    add("visits", patient_id=p1["id"], caregiver_id=meena, visit_date=db.today(), visit_time="09:00",
        service="Elderly care", status="Confirmed")
    add("visits", patient_id=p2["id"], caregiver_id=ravi, visit_date=db.today(1), visit_time="11:00",
        service="Physiotherapy at home", status="Confirmed")
    add("tasks", title="Collect ID proof from Mr. Raman's family", assignee_id=priya, due_date=db.today())
    add("invoices", patient_id=p1["id"], description="Elderly care (day shift)", quantity=10, rate=900)
    add("invoices", patient_id=p2["id"], description="Physiotherapy sessions", quantity=4, rate=600,
        status="Paid", mode="UPI")
