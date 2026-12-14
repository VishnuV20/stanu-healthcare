# Home Care CRM

Web CRM, chatbot (WhatsApp, Messenger, Instagram) and WhatsApp staff commands for one home care business.

## Try it (5 minutes)
1. Install Python 3.10 or newer from python.org (on Windows tick "Add Python to PATH").
2. Windows: double-click `start-demo.bat`. Mac/Linux: `pip install -r requirements.txt && python3 run.py --demo`
3. Open http://localhost:8000 and sign in with `admin` / `demo1234`.
4. Open **Try chatbot** and type "I need a caregiver".

The demo uses fictional data in a separate file and only works on that computer.

## Start using it for real
1. Run `start.bat` (or `python3 run.py`).
2. Open the address and enter the setup code shown in the black window. Create your administrator account.
3. **Staff** > add office staff and caregivers. Give a username and password to those who sign in.
4. **Settings** > business name, services, areas, timings, FAQ answers, and who receives new enquiries.

Phones on the same office Wi-Fi can open `http://<this-computer's-IP>:8000`. This is unencrypted,
so for daily use put it on a server with https.

## Daily use
| I want to | Do this |
|---|---|
| Record a phone enquiry | Home > **+ Enquiry** |
| See who to call today | Home > Follow-ups due |
| Book a visit | Open the enquiry or patient > **+ Visit**, set date and caregiver > **Confirm booking** |
| Turn an enquiry into a patient | Open it > **Make patient** |
| Bill and receive payment | Patient > **+ Invoice**, later **Mark paid**, then **Invoice / receipt** to print |
| Answer a customer yourself | **Chats** > reply (the chatbot pauses) > **Resume chatbot** when done |

## WhatsApp staff commands
Enter the person's mobile number on their Staff record and tick **Can use WhatsApp commands**.
They send `menu` to the business number to see all commands.

## Roles
* **Admin**: everything, including settings, staff, backup.
* **Staff**: enquiries, patients, visits, tasks, chats, reports. Billing only if ticked.
* **Caregiver**: own visits and tasks, and details of assigned patients.

## Putting it online (needed for live WhatsApp / Facebook / Instagram)
1. Use a small Linux server and your domain. Put the app behind a web server with https
   (for example Caddy: `crm.yourdomain.com { reverse_proxy 127.0.0.1:8000 }`).
2. Copy `.env.example` to `.env`; set `HOST=127.0.0.1`, `HTTPS_ONLY=1` and your Meta keys.
3. In developers.facebook.com create a Meta app, add WhatsApp, Messenger and Instagram.
   Webhook URL: `https://crm.yourdomain.com/webhook`, verify token = `META_VERIFY_TOKEN`.
   Subscribe to `messages` (all three) and `leadgen` (Page), and connect the Page to the app.
4. Request the permissions Meta requires and get the WhatsApp templates approved.
5. Run `python3 run.py` as a service so it restarts automatically (run only one copy).
6. Test each channel with a real phone before telling customers.

## Messaging rules
Free-form messages go only within 24 hours of the person's last message. Outside that, WhatsApp
needs an approved template; Messenger and Instagram messages are skipped. Skipped and failed
messages are recorded as such. A customer who replies STOP gets no more reminders.

## Backups
**Settings > Download backup** regularly and keep it somewhere safe: it contains patient details.
To restore, stop the app, delete `data/crm.db-wal` and `data/crm.db-shm` if present, and replace `data/crm.db`.

## Tests
`python -m unittest discover tests`
