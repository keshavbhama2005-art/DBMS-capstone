"""Sign-in / sign-out. Passwords are verified inside PostgreSQL (bcrypt via pgcrypto, fn_login)."""
import time
from collections import defaultdict, deque

from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from . import db

bp = Blueprint("auth", __name__)

# crude brute-force brake: 5 failures per (username, IP) per 5 minutes
_FAILS = defaultdict(deque)
_WINDOW, _LIMIT = 300, 5


def _throttled(key):
    q = _FAILS[key]
    now = time.time()
    while q and now - q[0] > _WINDOW:
        q.popleft()
    return len(q) >= _LIMIT


@bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")
        key = (username, request.remote_addr)
        if _throttled(key):
            flash("Too many failed attempts. Please wait a few minutes.", "error")
            return render_template("login.html"), 429
        with db.transaction() as cur:                       # bare payroll_app: may only call fn_login
            cur.execute("SELECT * FROM fn_login(%s, %s)", (username, password))
            user = cur.fetchone()
        if user:
            _FAILS.pop(key, None)
            csrf = session.get("csrf")
            session.clear()                                  # new session on privilege change
            session.update(emp_id=user["emp_id"], role=user["role"], name=user["full_name"], csrf=csrf)
            session.permanent = True
            nxt = request.args.get("next", "")
            if nxt.startswith("/") and not nxt.startswith("//"):
                return redirect(nxt)
            return redirect(url_for("index"))
        _FAILS[key].append(time.time())
        flash("Invalid username or password.", "error")
        return render_template("login.html"), 401
    return render_template("login.html")


@bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been signed out.", "info")
    return redirect(url_for("auth.login"))
