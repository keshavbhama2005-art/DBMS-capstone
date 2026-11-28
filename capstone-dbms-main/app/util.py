"""Small shared helpers: formatting, error translation, CSV export, access decorators."""
import csv
import datetime as dt
import functools
import io
import re

import psycopg2
from flask import Response, abort, flash, redirect, request, session, url_for

# ---------------------------------------------------------------- formatting


def inr(value, places=2):
    """Indian digit grouping: 1234567.5 -> 12,34,567.50"""
    if value is None or value == "":
        return "-"
    neg = float(value) < 0
    whole, _, frac = f"{abs(float(value)):.{places}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        head = re.sub(r"(\d)(?=(\d\d)+$)", r"\1,", head)
        whole = f"{head},{tail}"
    return ("-" if neg else "") + whole + (f".{frac}" if frac else "")


def fmt_cell(value, kind):
    if value is None:
        return "-"
    if kind == "money":
        return inr(value)
    if kind == "date":
        return value.strftime("%d %b %Y") if hasattr(value, "strftime") else str(value)
    if kind == "datetime":
        return value.strftime("%d %b %Y %H:%M") if hasattr(value, "strftime") else str(value)
    if kind == "time":
        return value.strftime("%H:%M") if hasattr(value, "strftime") else str(value)
    if kind == "num":
        f = float(value)
        return str(int(f)) if f == int(f) else f"{f:g}"
    return str(value)


def parse_month(text, default=None):
    """'2026-10' or '2026-10-01' -> date(2026,10,1)"""
    if not text:
        return default
    m = re.fullmatch(r"(\d{4})-(\d{2})(?:-\d{2})?", text.strip())
    if not m:
        return default
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), 1)
    except ValueError:
        return default


def parse_date(text, default=None):
    try:
        return dt.date.fromisoformat((text or "").strip())
    except ValueError:
        return default


def blank_to_none(value):
    value = (value or "").strip()
    return value or None


# ----------------------------------------------------------- error handling
CONSTRAINT_MESSAGES = {
    "uq_attendance_emp_date": "Attendance for this employee and date already exists (duplicate entry).",
    "uq_employee_email": "That e-mail address is already used by another employee.",
    "uq_employee_code": "That employee code already exists.",
    "uq_user_account_username": "That username is already taken.",
    "uq_payroll_emp_month": "Payroll for this employee and month already exists.",
    "uq_salary_emp_from": "A salary structure with that start date already exists.",
    "ck_salary_basic": "Basic pay must be greater than zero.",
    "ck_salary_hra": "HRA cannot be negative.",
    "ck_salary_allow": "Allowance cannot be negative.",
    "ck_emp_code": "Employee code must look like EMP001.",
    "ck_emp_email": "Enter a valid e-mail address.",
    "ck_emp_phone": "Phone must be 7-15 digits (digits, +, space or - only).",
    "ck_emp_exit": "Exit date cannot be before the hire date.",
    "ck_att_times": "Present / half-day needs a check-in time; an absent day must have no times.",
    "ck_att_order": "Check-out must be after check-in.",
    "ck_leave_dates": "Leave end date cannot be before the start date.",
    "ck_leave_length": "A single leave request cannot exceed 90 days.",
    "ck_payroll_net": "Deductions would make net pay negative.",
    "ck_user_account_username": "Username may only use lowercase letters, digits, dot and underscore (3-40 characters).",
}


def friendly_error(exc):
    """Turn a psycopg2 error into a sentence a user can act on (never a stack trace)."""
    if not isinstance(exc, psycopg2.Error):
        return "Something went wrong. Nothing was saved."
    d = exc.diag
    if d.constraint_name in CONSTRAINT_MESSAGES:
        return CONSTRAINT_MESSAGES[d.constraint_name]
    if exc.pgcode == "42501":
        return "You do not have permission to do that."
    if exc.pgcode == "23503":
        return d.message_primary if d.message_primary and "violates foreign key" not in d.message_primary \
            else "A referenced record does not exist."
    if exc.pgcode in ("23514", "23505", "23502"):
        return f"Rule violated: {d.constraint_name or d.message_primary}."
    if exc.pgcode and (exc.pgcode.startswith("P0") or exc.pgcode in ("22023", "22007", "22P02", "22003", "22008")):
        return d.message_primary or "Invalid input."
    return "The database rejected that request. Nothing was saved."


# ---------------------------------------------------------------- CSV export
def csv_response(filename, columns, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c["label"] for c in columns])
    for r in rows:
        w.writerow([fmt_cell(r.get(c["key"]), c.get("kind", "text")) if c.get("kind") not in ("money", "num")
                    else ("" if r.get(c["key"]) is None else r.get(c["key"])) for c in columns])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# --------------------------------------------------------- access decorators
def login_required(view):
    @functools.wraps(view)
    def wrapped(*a, **kw):
        if "emp_id" not in session:
            flash("Please sign in.", "info")
            return redirect(url_for("auth.login", next=request.path))
        return view(*a, **kw)
    return wrapped


def role_required(role):
    """403 unless the signed-in user has this application role. (The database enforces it too.)"""
    def deco(view):
        @functools.wraps(view)
        @login_required
        def wrapped(*a, **kw):
            if session.get("role") != role:
                abort(403)
            return view(*a, **kw)
        return wrapped
    return deco


hr_required = role_required("HR_ADMIN")
employee_required = role_required("EMPLOYEE")
