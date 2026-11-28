#!/usr/bin/env python3
"""Start the web app:  python run.py   (set PAYROLL_DB / PAYROLL_APP_PASSWORD / SECRET_KEY as needed)."""
import os

from app import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG") == "1")
