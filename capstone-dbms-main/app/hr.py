"""HR / Admin area: manage employees, attendance, leave, payroll; generate reports."""
import datetime as dt

import psycopg2
from flask import (Blueprint, abort, flash, redirect, render_template, request, session,
                   url_for)

from . import db
from .util import (blank_to_none, csv_response, friendly_error, hr_required, parse_date,
                   parse_month)

bp = Blueprint("hr", __name__)
ROLE = "HR_ADMIN"


def q(statement, params=None):
    return db.query(ROLE, session["emp_id"], statement, params)


def q1(statement, params=None):
    return db.query_one(ROLE, session["emp_id"], statement, params)


def tx():
    return db.transaction(ROLE, session["emp_id"])


def latest_data_month():
    """Most recent month that has attendance data (so reports open on real data)."""
    row = q1("SELECT date_trunc('month', max(att_date))::date AS m FROM attendance")
    return (row and row["m"]) or dt.date.today().replace(day=1)


def lookups():
    return dict(
        depts=q("SELECT dept_id, dept_name FROM department ORDER BY dept_name"),
        desigs=q("SELECT designation_id, title FROM designation ORDER BY title"),
        shifts=q("SELECT shift_id, shift_name, start_time, end_time FROM shift ORDER BY start_time"),
        managers=q("SELECT emp_id, emp_code, first_name || ' ' || last_name AS name FROM employee "
                   "WHERE status = 'ACTIVE' ORDER BY emp_code"),
    )


def table_page(title, columns, rows, *, subtitle="", filters=None, export=None, back=None, totals=None):
    if request.args.get("format") == "csv" and export:
        return csv_response(export, columns, rows)
    return render_template("table.html", title=title, subtitle=subtitle, columns=columns, rows=rows,
                           filters=filters or [], csv_ok=bool(export), totals=totals, back=back)


# ------------------------------------------------------------------ dashboard
@bp.route("/")
@hr_required
def dashboard():
    d = {}
    d["active"] = q1("SELECT count(*) AS n FROM employee WHERE status = 'ACTIVE'")["n"]
    d["pending"] = q1("SELECT count(*) AS n FROM leave_request WHERE status = 'PENDING'")["n"]
    last = q1("SELECT max(att_date) AS d FROM attendance")["d"]
    d["last_date"] = last
    d["today"] = q1("""SELECT count(*) FILTER (WHERE status = 'PRESENT')  AS present,
                              count(*) FILTER (WHERE status = 'HALF_DAY') AS half,
                              count(*) FILTER (WHERE status = 'ABSENT')   AS absent
                         FROM attendance WHERE att_date = %s""", (last,))
    d["payroll"] = q("""SELECT pay_month, status, count(*) AS n, sum(net_pay) AS net
                          FROM payroll GROUP BY pay_month, status ORDER BY pay_month DESC LIMIT 3""")
    month = latest_data_month()
    d["month"] = month
    d["late_top"] = q("SELECT * FROM rpt_late_marks_summary(%s, %s) LIMIT 5",
                      (month, (month + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)))
    return render_template("hr/dashboard.html", **d)


# ------------------------------------------------------------------ employees
@bp.route("/employees")
@hr_required
def employees():
    term = request.args.get("q", "").strip()
    status = request.args.get("status", "")
    dept = request.args.get("dept", "")
    rows = q("""
        SELECT e.emp_id, e.emp_code, e.first_name || ' ' || e.last_name AS name, d.dept_name,
               g.title, s.shift_name, e.status, e.hire_date,
               (sa.basic_pay + sa.hra + sa.other_allowance) AS gross
          FROM employee e
          JOIN department d  ON d.dept_id = e.dept_id
          JOIN designation g ON g.designation_id = e.designation_id
          JOIN shift s       ON s.shift_id = e.shift_id
          LEFT JOIN salary sa ON sa.emp_id = e.emp_id AND sa.effective_to IS NULL
         WHERE (%(t)s = '' OR e.emp_code ILIKE '%%' || %(t)s || '%%'
                           OR (e.first_name || ' ' || e.last_name) ILIKE '%%' || %(t)s || '%%')
           AND (%(s)s = '' OR e.status = %(s)s)
           AND (%(d)s = '' OR e.dept_id::text = %(d)s)
         ORDER BY e.emp_code""", dict(t=term, s=status, d=dept))
    return render_template("hr/employees.html", rows=rows, term=term, status=status, dept=dept, **lookups())


@bp.route("/employees/new", methods=["GET", "POST"])
@hr_required
def employee_new():
    form = request.form
    if request.method == "POST":
        try:
            with tx() as cur:   # employee + first salary + login: all or nothing
                cur.execute("""INSERT INTO employee (emp_code, first_name, last_name, email, phone, hire_date,
                                                     dept_id, designation_id, shift_id, manager_id)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING emp_id""",
                            (form["emp_code"].strip().upper(), form["first_name"].strip(), form["last_name"].strip(),
                             form["email"].strip().lower(), blank_to_none(form.get("phone")), form["hire_date"],
                             form["dept_id"], form["designation_id"], form["shift_id"],
                             blank_to_none(form.get("manager_id"))))
                emp_id = cur.fetchone()["emp_id"]
                cur.execute("""INSERT INTO salary (emp_id, basic_pay, hra, other_allowance, effective_from)
                               VALUES (%s,%s,%s,%s,%s)""",
                            (emp_id, form["basic_pay"], form.get("hra") or 0, form.get("other_allowance") or 0,
                             form["hire_date"]))
                cur.execute("SELECT fn_create_user(%s,%s,%s,%s)",
                            (emp_id, form["username"].strip(), form["password"], form["role"]))
            flash(f"Employee {form['emp_code'].upper()} created with salary structure and login.", "ok")
            return redirect(url_for("hr.employee_detail", emp_id=emp_id))
        except (psycopg2.Error, KeyError) as e:
            flash(friendly_error(e) if isinstance(e, psycopg2.Error) else "Please fill in every required field.", "error")
    return render_template("hr/employee_form.html", form=form, today=dt.date.today(), **lookups())


@bp.route("/employees/<int:emp_id>")
@hr_required
def employee_detail(emp_id):
    emp = q1("""SELECT e.*, d.dept_name, g.title, s.shift_name, s.start_time, s.end_time, s.grace_minutes,
                       m.first_name || ' ' || m.last_name AS manager_name,
                       u.username, u.role, u.last_login
                  FROM employee e
                  JOIN department d  ON d.dept_id = e.dept_id
                  JOIN designation g ON g.designation_id = e.designation_id
                  JOIN shift s       ON s.shift_id = e.shift_id
                  LEFT JOIN employee m ON m.emp_id = e.manager_id
                  LEFT JOIN user_account u ON u.emp_id = e.emp_id
                 WHERE e.emp_id = %s""", (emp_id,))
    if not emp:
        abort(404)
    salaries = q("SELECT * FROM salary WHERE emp_id = %s ORDER BY effective_from DESC", (emp_id,))
    leaves = q("""SELECT l.*, t.type_name FROM leave_request l JOIN leave_type t USING (leave_type_id)
                   WHERE l.emp_id = %s ORDER BY l.start_date DESC LIMIT 10""", (emp_id,))
    slips = q("SELECT payroll_id, pay_period, gross_earned, total_deductions, net_pay, status "
              "FROM v_salary_slip WHERE emp_id = %s ORDER BY pay_month DESC", (emp_id,))
    return render_template("hr/employee_detail.html", emp=emp, salaries=salaries, leaves=leaves, slips=slips,
                           today=dt.date.today(), **lookups())


@bp.route("/employees/<int:emp_id>/edit", methods=["POST"])
@hr_required
def employee_edit(emp_id):
    f = request.form
    try:
        with tx() as cur:
            cur.execute("""UPDATE employee SET first_name=%s, last_name=%s, email=%s, phone=%s, dept_id=%s,
                                  designation_id=%s, shift_id=%s, manager_id=%s WHERE emp_id=%s""",
                        (f["first_name"].strip(), f["last_name"].strip(), f["email"].strip().lower(),
                         blank_to_none(f.get("phone")), f["dept_id"], f["designation_id"], f["shift_id"],
                         blank_to_none(f.get("manager_id")), emp_id))
        flash("Employee details updated.", "ok")
    except (psycopg2.Error, KeyError) as e:
        flash(friendly_error(e), "error")
    return redirect(url_for("hr.employee_detail", emp_id=emp_id))


@bp.route("/employees/<int:emp_id>/deactivate", methods=["POST"])
@hr_required
def employee_deactivate(emp_id):
    exit_date = parse_date(request.form.get("exit_date"), dt.date.today())
    try:
        with tx() as cur:
            cur.execute("UPDATE employee SET status='INACTIVE', exit_date=%s WHERE emp_id=%s", (exit_date, emp_id))
            cur.execute("UPDATE user_account SET is_active=false WHERE emp_id=%s", (emp_id,))
        flash(f"Employee marked inactive with exit date {exit_date:%d %b %Y}; login disabled.", "ok")
    except psycopg2.Error as e:
        flash(friendly_error(e), "error")
    return redirect(url_for("hr.employee_detail", emp_id=emp_id))


@bp.route("/employees/<int:emp_id>/salary", methods=["POST"])
@hr_required
def salary_revise(emp_id):
    f = request.form
    try:
        with tx() as cur:   # closes the old structure and opens the new one atomically
            cur.execute("CALL sp_revise_salary(%s,%s,%s,%s,%s)",
                        (emp_id, f["basic_pay"], f.get("hra") or 0, f.get("other_allowance") or 0,
                         f["effective_from"]))
        flash("Salary revised. Earlier payslips are unchanged.", "ok")
    except (psycopg2.Error, KeyError) as e:
        flash(friendly_error(e), "error")
    return redirect(url_for("hr.employee_detail", emp_id=emp_id))


# ----------------------------------------------------------------- attendance
@bp.route("/attendance", methods=["GET", "POST"])
@hr_required
def attendance():
    if request.method == "POST":
        f = request.form
        status = f.get("status", "PRESENT")
        try:
            with tx() as cur:
                cur.execute("""INSERT INTO attendance (emp_id, att_date, check_in, check_out, status, remarks)
                               VALUES (%s,%s,%s,%s,%s,%s)""",
                            (f["emp_id"], f["att_date"],
                             None if status == "ABSENT" else blank_to_none(f.get("check_in")),
                             None if status == "ABSENT" else blank_to_none(f.get("check_out")),
                             status, blank_to_none(f.get("remarks"))))
            flash("Attendance recorded.", "ok")
        except (psycopg2.Error, KeyError) as e:
            flash(friendly_error(e), "error")
        return redirect(url_for("hr.attendance", date=f.get("att_date", "")))
    last = q1("SELECT max(att_date) AS d FROM attendance")["d"] or dt.date.today()
    day = parse_date(request.args.get("date"), last)
    rows = q("""SELECT a.attendance_id, e.emp_code, e.first_name || ' ' || e.last_name AS name, s.shift_name,
                       a.status, a.check_in, a.check_out, a.remarks,
                       (a.status <> 'ABSENT' AND a.check_in > s.start_time + make_interval(mins => s.grace_minutes)) AS late
                  FROM attendance a JOIN employee e USING (emp_id) JOIN shift s USING (shift_id)
                 WHERE a.att_date = %s ORDER BY e.emp_code""", (day,))
    return render_template("hr/attendance.html", rows=rows, day=day, today=dt.date.today(),
                           people=q("SELECT emp_id, emp_code, first_name || ' ' || last_name AS name "
                                    "FROM employee WHERE status='ACTIVE' ORDER BY emp_code"))


# ---------------------------------------------------------------------- leave
@bp.route("/leaves", methods=["GET", "POST"])
@hr_required
def leaves():
    if request.method == "POST":
        f = request.form
        try:
            with tx() as cur:
                cur.execute("""INSERT INTO leave_request (emp_id, leave_type_id, start_date, end_date, reason)
                               VALUES (%s,%s,%s,%s,%s)""",
                            (f["emp_id"], f["leave_type_id"], f["start_date"], f["end_date"],
                             blank_to_none(f.get("reason"))))
            flash("Leave request recorded as PENDING.", "ok")
        except (psycopg2.Error, KeyError) as e:
            flash(friendly_error(e), "error")
        return redirect(url_for("hr.leaves"))
    status = request.args.get("status", "")
    rows = q("""SELECT l.leave_id, e.emp_code, e.first_name || ' ' || e.last_name AS name, t.type_name, t.is_paid,
                       l.start_date, l.end_date, (l.end_date - l.start_date + 1) AS days, l.reason, l.status,
                       dm.first_name || ' ' || dm.last_name AS decided_by_name
                  FROM leave_request l JOIN employee e USING (emp_id) JOIN leave_type t USING (leave_type_id)
                  LEFT JOIN employee dm ON dm.emp_id = l.decided_by
                 WHERE (%s = '' OR l.status = %s)
                 ORDER BY (l.status = 'PENDING') DESC, l.start_date DESC""", (status, status))
    return render_template("hr/leaves.html", rows=rows, status=status,
                           people=q("SELECT emp_id, emp_code, first_name || ' ' || last_name AS name "
                                    "FROM employee WHERE status='ACTIVE' ORDER BY emp_code"),
                           types=q("SELECT leave_type_id, type_name FROM leave_type ORDER BY leave_type_id"))


@bp.route("/leaves/<int:leave_id>/decide", methods=["POST"])
@hr_required
def leave_decide(leave_id):
    decision = request.form.get("decision")
    if decision not in ("APPROVED", "REJECTED", "CANCELLED"):
        abort(400)
    try:
        with tx() as cur:
            cur.execute("""UPDATE leave_request
                              SET status = %s,
                                  decided_by = CASE WHEN %s IN ('APPROVED','REJECTED') THEN %s END,
                                  decided_on = CASE WHEN %s IN ('APPROVED','REJECTED') THEN now() END
                            WHERE leave_id = %s AND status = 'PENDING'""",
                        (decision, decision, session["emp_id"], decision, leave_id))
            if cur.rowcount == 0:
                raise psycopg2.errors.RaiseException("Only a PENDING request can be decided.")
        flash(f"Leave request #{leave_id} {decision.lower()}.", "ok")
    except psycopg2.Error as e:
        flash(friendly_error(e), "error")
    return redirect(url_for("hr.leaves"))


# -------------------------------------------------------------------- payroll
@bp.route("/payroll")
@hr_required
def payroll():
    rows = q("""SELECT pay_month, status, count(*) AS employees, sum(gross_earned) AS gross,
                       sum(total_deductions) AS deductions, sum(net_pay) AS net
                  FROM payroll GROUP BY pay_month, status ORDER BY pay_month DESC, status""")
    return render_template("hr/payroll.html", rows=rows, default_month=dt.date.today().replace(day=1))


@bp.route("/payroll/run", methods=["POST"])
@hr_required
def payroll_run():
    month = parse_month(request.form.get("month"))
    action = request.form.get("action")
    if not month or action not in ("generate", "finalize", "paid"):
        abort(400)
    try:
        with tx() as cur:       # whole month succeeds or nothing changes (COMMIT / ROLLBACK)
            if action == "generate":
                cur.execute("SELECT fn_generate_payroll(%s) AS n", (month,))
                n = cur.fetchone()["n"]
                msg = f"{n} DRAFT payslip(s) generated for {month:%b %Y}. Review, then finalize."
            elif action == "finalize":
                cur.execute("CALL sp_finalize_payroll(%s)", (month,))
                msg = f"Payroll for {month:%b %Y} finalized. It is now locked and visible to employees."
            else:
                cur.execute("CALL sp_mark_paid(%s, %s)", (month, parse_date(request.form.get("paid_on"), dt.date.today())))
                msg = f"Payroll for {month:%b %Y} marked as PAID."
        flash(msg, "ok")
    except psycopg2.Error as e:
        flash(friendly_error(e) + " The whole run was rolled back.", "error")
    return redirect(url_for("hr.payroll_month", month=f"{month:%Y-%m}"))


@bp.route("/payroll/<month>")
@hr_required
def payroll_month(month):
    m = parse_month(month)
    if not m:
        abort(404)
    rows = q("""SELECT payroll_id, emp_code, employee_name, dept_name, working_days, days_present, paid_leave_days,
                       lop_days, gross_earned, pf_deduction, tax_deduction, net_pay, status
                  FROM v_salary_slip WHERE pay_month = %s ORDER BY emp_code""", (m,))
    cols = [dict(key="emp_code", label="Code"), dict(key="employee_name", label="Employee"),
            dict(key="dept_name", label="Department"),
            dict(key="days_present", label="Present", kind="num"), dict(key="paid_leave_days", label="Paid leave", kind="num"),
            dict(key="lop_days", label="LOP", kind="num"),
            dict(key="gross_earned", label="Gross", kind="money"), dict(key="pf_deduction", label="PF", kind="money"),
            dict(key="tax_deduction", label="Tax", kind="money"), dict(key="net_pay", label="Net pay", kind="money"),
            dict(key="status", label="Status", kind="badge")]
    totals = {k: sum(r[k] for r in rows) for k in ("gross_earned", "pf_deduction", "tax_deduction", "net_pay")} if rows else None
    for r in rows:
        r["_link"] = url_for("hr.slip", payroll_id=r["payroll_id"])
    return table_page(f"Payroll register - {m:%B %Y}", cols, rows, export=f"payroll_{m:%Y_%m}.csv",
                      totals=totals, back=("Payroll runs", url_for("hr.payroll")),
                      subtitle="Click a row to open the salary slip.")


@bp.route("/slip/<int:payroll_id>")
@hr_required
def slip(payroll_id):
    s = q1("SELECT * FROM v_salary_slip WHERE payroll_id = %s", (payroll_id,))
    if not s:
        abort(404)
    return render_template("slip.html", s=s, back=url_for("hr.payroll_month", month=f"{s['pay_month']:%Y-%m}"))


# -------------------------------------------------------------------- reports
@bp.route("/reports")
@hr_required
def reports():
    return render_template("hr/reports.html", month=latest_data_month(),
                           people=q("SELECT emp_id, emp_code, first_name || ' ' || last_name AS name FROM employee ORDER BY emp_code"))


@bp.route("/reports/attendance")
@hr_required
def report_attendance():
    m = parse_month(request.args.get("month"), latest_data_month())
    rows = q("SELECT * FROM rpt_monthly_attendance_summary(%s)", (m,))
    cols = [dict(key="emp_code", label="Code"), dict(key="employee_name", label="Employee"),
            dict(key="dept_name", label="Department"), dict(key="working_days", label="Working days", kind="num"),
            dict(key="days_present", label="Present", kind="num"), dict(key="half_days", label="Half", kind="num"),
            dict(key="absent_days", label="Absent", kind="num"), dict(key="paid_leave_days", label="Paid leave", kind="num"),
            dict(key="unpaid_leave_days", label="Unpaid leave", kind="num"),
            dict(key="late_marks", label="Late marks", kind="num"),
            dict(key="total_late_minutes", label="Late min", kind="num"), dict(key="attendance_pct", label="Attendance %", kind="num")]
    return table_page(f"Monthly attendance summary - {m:%B %Y}", cols, rows, export=f"attendance_{m:%Y_%m}.csv",
                      filters=[dict(name="month", label="Month", type="month", value=f"{m:%Y-%m}")],
                      back=("Reports", url_for("hr.reports")))


@bp.route("/reports/late")
@hr_required
def report_late():
    m = latest_data_month()
    default_to = (m + dt.timedelta(days=31)).replace(day=1) - dt.timedelta(days=1)
    d_from = parse_date(request.args.get("from"), m)
    d_to = parse_date(request.args.get("to"), default_to)
    view = request.args.get("view", "summary")
    if view == "detail":
        rows = q("SELECT * FROM rpt_late_marks(%s, %s)", (d_from, d_to))
        cols = [dict(key="att_date", label="Date", kind="date"), dict(key="emp_code", label="Code"),
                dict(key="employee_name", label="Employee"), dict(key="dept_name", label="Department"),
                dict(key="shift_name", label="Shift"), dict(key="shift_start", label="Shift start", kind="time"),
                dict(key="check_in", label="Check-in", kind="time"), dict(key="minutes_late", label="Minutes late", kind="num"),
                dict(key="remarks", label="Remarks")]
    else:
        rows = q("SELECT * FROM rpt_late_marks_summary(%s, %s)", (d_from, d_to))
        cols = [dict(key="emp_code", label="Code"), dict(key="employee_name", label="Employee"),
                dict(key="dept_name", label="Department"), dict(key="late_count", label="Late marks", kind="num"),
                dict(key="total_minutes_late", label="Total min late", kind="num"),
                dict(key="avg_minutes_late", label="Avg min late", kind="num"),
                dict(key="worst_minutes_late", label="Worst", kind="num")]
    return table_page("Late-marks report", cols, rows, export=f"late_marks_{view}_{d_from}_{d_to}.csv",
                      subtitle="Late = check-in after shift start + grace period.",
                      filters=[dict(name="from", label="From", type="date", value=str(d_from)),
                               dict(name="to", label="To", type="date", value=str(d_to)),
                               dict(name="view", label="View", type="select", value=view,
                                    options=[("summary", "Per employee"), ("detail", "Every late arrival")])],
                      back=("Reports", url_for("hr.reports")))


@bp.route("/reports/slip")
@hr_required
def report_slip():
    emp_id = request.args.get("emp_id", type=int)
    m = parse_month(request.args.get("month"), latest_data_month())
    row = q1("SELECT payroll_id FROM v_salary_slip WHERE emp_id = %s AND pay_month = %s", (emp_id, m))
    if not row:
        flash("No payslip exists for that employee and month.", "error")
        return redirect(url_for("hr.reports"))
    return redirect(url_for("hr.slip", payroll_id=row["payroll_id"]))


@bp.route("/audit")
@hr_required
def audit():
    rows = q("""SELECT a.changed_at, a.table_name, a.record_id, a.action, a.changed_by,
                       u.first_name || ' ' || u.last_name AS app_user,
                       COALESCE((SELECT string_agg(k, ', ') FROM jsonb_object_keys(a.new_data) k
                                  WHERE a.old_data IS NOT NULL AND a.new_data -> k IS DISTINCT FROM a.old_data -> k), '') AS changed_fields
                  FROM audit_log a LEFT JOIN employee u ON u.emp_id = a.app_user_id
                 ORDER BY a.audit_id DESC LIMIT 200""")
    cols = [dict(key="changed_at", label="When", kind="datetime"), dict(key="table_name", label="Table"),
            dict(key="record_id", label="Record"), dict(key="action", label="Action"),
            dict(key="app_user", label="By"), dict(key="changed_fields", label="Fields changed")]
    return table_page("Audit trail", cols, rows, subtitle="Latest 200 changes to employees, salaries, leave and payroll. Append-only.",
                      export="audit_log.csv")
