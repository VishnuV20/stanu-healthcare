"""Start the Home Care CRM.   python run.py          (your real data)
                             python run.py --demo   (sample data, this computer only)"""
import logging
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))


def load_env():
    path = os.path.join(BASE, ".env")
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    os.environ.setdefault(key.strip(), value.strip())


def main():
    load_env()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    from app import channels, db
    from app.server import create_app
    demo = "--demo" in sys.argv
    if demo:
        for key in ("WHATSAPP_TOKEN", "PAGE_ACCESS_TOKEN"):
            os.environ.pop(key, None)  # the demo never sends real messages
    path = os.path.join(BASE, "data", "demo.db" if demo else "crm.db")
    app = create_app(path, demo)
    if demo:
        from app.demo import seed
        seed()
    host = "127.0.0.1" if demo else os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    channels.start_scheduler()
    print(f"\n  Home Care CRM is running:  http://localhost:{port}")
    if demo:
        print("  DEMO sign-in:  admin / demo1234")
    elif not db.one("SELECT 1 FROM users WHERE role='admin'"):
        print(f"  First-time setup code:  {app.config['SETUP_CODE']}")
    print("  Keep this window open. Press Ctrl+C to stop.\n")
    try:
        from waitress import serve
        serve(app, host=host, port=port, threads=8)
    except ImportError:
        app.run(host=host, port=port, threaded=True)


if __name__ == "__main__":
    main()
