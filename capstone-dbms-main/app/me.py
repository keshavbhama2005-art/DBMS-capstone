"""Employee self-service area. Read-only. Every query runs as the database role
`employee_role`, so row-level security limits it to the signed-in employee's own rows
no matter what this code asks for."""
import datetime as dt

from flask import Blueprint, abort, render_template, request, session, url_for

from . import db
from .util import csv_response, employee_required, parse_month

bp = Blueprint("me", __name__)
ROLE = "EMPLOYEE"


def q(statement, params=None):
    return db.query(ROLE, session["emp_id"], statement, params)


def q1(statement, params=None):
    return db.query_one(ROLE, session["emp_id"], statement, params)


def latest_month():
    row = q1("SELECT date_trunc('month', max(att_date))::date AS m FROM attendance")
    return (row and row["m"]) or dt.date.today().replace(day=1)


def page(title, columns, rows, **kw):
    if request.args.get("format") == "csv" and kw.get("export"):
        return csv_response(kw["export"], columns, rows)
    return render_template("table.html", title=title, subtitle=kw.get("subtitle", ""), columns=columns, rows=rows,
                           filters=kw.get("filters", []), csv_ok=bool(kw.get("export")), totals=None,
                           back=("My page", url_for("me.home")))


@bp.route("/")
@employee_required
def home():
    me = q1("""SELECT e.emp_code, e.first_name || ' ' || e.last_name AS name, e.email, e.phone, e.hire_date,
                      d.dept_name, g.title, s.shift_name, s.start_time, s.end_time, s.grace_minutes
                 FROM employee e JOIN department d USING (dept_id) JOIN designation g USING (designation_id)
                 JOIN shift s USING (shift_id)""")
    if not me:
        abort(404)
    month = latest_month()
    summary = q1("SELECT * FROM rpt_monthly_attendance_summary(%s)", (month,))
    balances = q("""SELECT t.type_name, t.annual_quota,
                           COALESCE(SUM(fn_working_days(l.start_date, l.end_date)), 0) AS used
                      FROM leave_type t
                      LEFT JOIN leave_request l ON l.leave_type_id = t.leave_type_id AND l.status = 'APPROVED'
                           AND EXTRACT(YEAR FROM l.start_date) = EXTRACT(YEAR FROM %s::date)
                     GROUP BY t.leave_type_id, t.type_name, t.annual_quota ORDER BY t.leave_type_id""", (month,))
    latest_slip = q1("SELECT payroll_id, pay_period, net_pay, status FROM v_salary_slip ORDER BY pay_month DESC LIMIT 1")
    return render_template("emp/home.html", me=me, month=month, summary=summary, balances=balances, slip=latest_slip)


@bp.route("/attendance")
@employee_required
def attendance():
    m = parse_month(request.args.get("month"), latest_month())
    rows = q("""SELECT a.att_date, to_char(a.att_date, 'Dy') AS weekday, a.status, a.check_in, a.check_out,
                       round(extract(epoch FROM (a.check_out - a.check_in)) / 3600, 2) AS hours,
                       (a.status <> 'ABSENT' AND a.check_in > s.start_time + make_interval(mins => s.grace_minutes)) AS late,
                       a.remarks
                  FROM attendance a JOIN employee e USING (emp_id) JOIN shift s USING (shift_id)
                 WHERE a.att_date >= %s AND a.att_date < (%s::date + interval '1 month')
                 ORDER BY a.att_date""", (m, m))
    for r in rows:
        r["late"] = "Late" if r["late"] else ""
    cols = [dict(key="att_date", label="Date", kind="date"), dict(key="weekday", label="Day"),
            dict(key="status", label="Status", kind="badge"), dict(key="check_in", label="In", kind="time"),
            dict(key="check_out", label="Out", kind="time"), dict(key="hours", label="Hours", kind="num"),
            dict(key="late", label="", kind="badge"), dict(key="remarks", label="Remarks")]
    return page(f"My attendance - {m:%B %Y}", cols, rows, export=f"my_attendance_{m:%Y_%m}.csv",
                filters=[dict(name="month", label="Month", type="month", value=f"{m:%Y-%m}")])


@bp.route("/leaves")
@employee_required
def leaves():
    rows = q("""SELECT l.start_date, l.end_date, (l.end_date - l.start_date + 1) AS days, t.type_name, l.reason,
                       l.status, l.applied_on
                  FROM leave_request l JOIN leave_type t USING (leave_type_id) ORDER BY l.start_date DESC""")
    cols = [dict(key="type_name", label="Type"), dict(key="start_date", label="From", kind="date"),
            dict(key="end_date", label="To", kind="date"), dict(key="days", label="Calendar days", kind="num"),
            dict(key="reason", label="Reason"), dict(key="status", label="Status", kind="badge")]
    return page("My leave requests", cols, rows, subtitle="Read-only. Ask HR to apply, change or cancel leave.")


@bp.route("/payslips")
@employee_required
def payslips():
    rows = q("""SELECT payroll_id, pay_period, working_days, days_present, lop_days, gross_earned,
                       total_deductions, net_pay, status
                  FROM v_salary_slip ORDER BY pay_month DESC""")
    for r in rows:
        r["_link"] = url_for("me.payslip", payroll_id=r["payroll_id"])
    cols = [dict(key="pay_period", label="Month"), dict(key="days_present", label="Present", kind="num"),
            dict(key="lop_days", label="LOP", kind="num"), dict(key="gross_earned", label="Gross", kind="money"),
            dict(key="total_deductions", label="Deductions", kind="money"), dict(key="net_pay", label="Net pay", kind="money"),
            dict(key="status", label="Status", kind="badge")]
    return page("My payslips", cols, rows, subtitle="Click a row to open the slip. Only finalized payslips appear here.",
                export="my_payslips.csv")


@bp.route("/payslips/<int:payroll_id>")
@employee_required
def payslip(payroll_id):
    s = q1("SELECT * FROM v_salary_slip WHERE payroll_id = %s", (payroll_id,))
    if not s:                       # someone else's slip (or a draft) simply does not exist for this role
        abort(404)
    return render_template("slip.html", s=s, back=url_for("me.payslips"))
