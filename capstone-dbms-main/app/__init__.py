"""Payroll & Attendance web application (Phase 5): a thin role-based UI over the Phase 1-4 database."""
import os
import secrets

from flask import Flask, abort, redirect, render_template, request, session, url_for

from . import util


def create_app():
    app = Flask(__name__)
    app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
    app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=60 * 60 * 8)

    app.jinja_env.filters["inr"] = util.inr
    app.jinja_env.globals["fmt_cell"] = util.fmt_cell

    # ---- CSRF: every POST must carry the per-session token
    @app.before_request
    def csrf_protect():
        if "csrf" not in session:
            session["csrf"] = secrets.token_urlsafe(24)
        if request.method == "POST":
            sent = request.form.get("csrf_token", "")
            if not sent or not secrets.compare_digest(sent, session["csrf"]):
                abort(400, "Invalid or missing CSRF token.")

    @app.context_processor
    def inject():
        return dict(csrf_token=session.get("csrf", ""), current_user=session)

    @app.after_request
    def headers(resp):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Cache-Control"] = "no-store"          # payslips must not sit in a browser cache
        return resp

    @app.errorhandler(400)
    @app.errorhandler(403)
    @app.errorhandler(404)
    @app.errorhandler(500)
    def error_page(err):
        code = getattr(err, "code", 500)
        title = {400: "Bad request", 403: "Access denied", 404: "Not found", 500: "Server error"}.get(code, "Error")
        note = {403: "Your role is not allowed to open this page.",
                404: "That record does not exist, or it is not yours to see."}.get(code, getattr(err, "description", ""))
        return render_template("error.html", code=code, title=title, note=note), code

    from .auth import bp as auth_bp
    from .hr import bp as hr_bp
    from .me import bp as me_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(hr_bp, url_prefix="/hr")
    app.register_blueprint(me_bp, url_prefix="/me")

    @app.route("/")
    def index():
        if "emp_id" not in session:
            return redirect(url_for("auth.login"))
        return redirect(url_for("hr.dashboard" if session.get("role") == "HR_ADMIN" else "me.home"))

    return app
