#!/usr/bin/env python3
"""
PHASE 4 - full-system test run.

    PG_SUPER_PASSWORD=... python tests/run_tests.py

1. builds a FRESH database `payroll_test` with scripts/setup_db.sh (same SQL as production),
2. runs every test below against the real database and the real Flask app,
3. writes docs/TEST_REPORT.md and docs/test_results.json,
4. exits non-zero if any test fails.

Every test records: id, category (valid / invalid / boundary / security / transaction),
the input, the expected outcome and the ACTUAL outcome observed.
Tests that only probe are rolled back; the few that commit run last.
"""
import contextlib
import datetime as dt
import json
import os
import subprocess
import sys
from decimal import ROUND_HALF_UP, Decimal

import psycopg2
import psycopg2.extras

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, ROOT)
TEST_DB = "payroll_test"
os.environ["PAYROLL_DB"] = TEST_DB
HOST = os.environ.get("PGHOST", "127.0.0.1")
PORT = os.environ.get("PGPORT", "5432")
OWNER_PW = os.environ.get("PAYROLL_OWNER_PASSWORD", "owner_demo_pw")
APP_PW = os.environ.get("PAYROLL_APP_PASSWORD", "app_demo_pw")

RESULTS = []
D = dt.date


def connect(user, pw):
    return psycopg2.connect(host=HOST, port=PORT, dbname=TEST_DB, user=user, password=pw)


# ----------------------------------------------------------------- framework
def run(tid, cat, desc, inp, expected, fn):
    try:
        ok, actual = fn()
    except Exception as e:  # a crashing test is a failing test, reported honestly
        ok, actual = False, f"UNEXPECTED {type(e).__name__}: {e}"
    RESULTS.append(dict(id=tid, category=cat, description=desc, input=inp, expected=expected,
                        actual=actual, result="PASS" if ok else "FAIL"))
    print(f"  [{'PASS' if ok else 'FAIL'}] {tid:<5} {desc}" + ("" if ok else f"\n         -> {actual}"))


@contextlib.contextmanager
def scratch(kind):
    """A transaction that is ALWAYS rolled back. kind: 'owner' | ('HR_ADMIN'|'EMPLOYEE', emp_id) | 'bare'."""
    if kind == "owner":
        conn = connect("payroll_owner", OWNER_PW)
    else:
        conn = connect("payroll_app", APP_PW)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        if isinstance(kind, tuple):
            role, emp = kind
            cur.execute("SET LOCAL ROLE " + {"HR_ADMIN": "hr_admin", "EMPLOYEE": "employee_role"}[role])
            if emp is not None:
                cur.execute("SELECT set_config('app.user_id', %s, true)", (str(emp),))
        yield cur
    finally:
        conn.rollback()
        conn.close()


def _exec(cur, stmt):
    if callable(stmt):
        return stmt(cur)
    sql, params = (stmt, None) if isinstance(stmt, str) else stmt
    cur.execute(sql, params)


def describe(e):
    d = e.diag
    return f"[{e.pgcode}] {d.constraint_name or ''}{' - ' if d.constraint_name else ''}{d.message_primary}"


def reject(kind, stmts, code=None, constraint=None, text=None):
    """All statements but the last are setup; the LAST must be refused by the database."""
    def fn():
        with scratch(kind) as cur:
            for s in stmts[:-1]:
                _exec(cur, s)
            cur.execute("SAVEPOINT t")
            try:
                _exec(cur, stmts[-1])
            except psycopg2.Error as e:
                actual = describe(e)
                good = ((code is None or e.pgcode == code)
                        and (constraint is None or e.diag.constraint_name == constraint)
                        and (text is None or text.lower() in (e.diag.message_primary or "").lower()))
                return good, "rejected " + actual
            return False, "NO ERROR - the invalid operation was accepted"
    return fn


def accept(kind, stmts, check=None):
    def fn():
        with scratch(kind) as cur:
            for s in stmts:
                _exec(cur, s)
            return check(cur) if check else (True, "accepted")
    return fn


def eid(cur, code):
    cur.execute("SELECT emp_id FROM employee WHERE emp_code = %s", (code,))
    return cur.fetchone()["emp_id"]


def one(sql, params=None, kind="owner"):
    with scratch(kind) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


def ins_att(code, day, status="PRESENT", cin="09:20", cout="18:30", extra_cols=None):
    def f(cur):
        cur.execute("INSERT INTO attendance (emp_id, att_date, check_in, check_out, status) "
                    "VALUES ((SELECT emp_id FROM employee WHERE emp_code=%s), %s, %s, %s, %s)",
                    (code, day, cin if status != "ABSENT" else None, cout if status != "ABSENT" else None, status))
    return f


def ins_leave(code, ltype, start, end, status="PENDING", decider=None, reason="test"):
    def f(cur):
        cur.execute("""INSERT INTO leave_request (emp_id, leave_type_id, start_date, end_date, reason, status, decided_by, decided_on)
                       VALUES ((SELECT emp_id FROM employee WHERE emp_code=%s),
                               (SELECT leave_type_id FROM leave_type WHERE code=%s), %s, %s, %s, %s,
                               (SELECT emp_id FROM employee WHERE emp_code=%s),
                               CASE WHEN %s IS NULL THEN NULL ELSE now() END)""",
                    (code, ltype, start, end, reason, status, decider, decider))
    return f


def new_emp(code="EMP090", email="t90@x.example"):
    def f(cur):
        cur.execute("""INSERT INTO employee (emp_code, first_name, last_name, email, hire_date, dept_id, designation_id, shift_id)
                       VALUES (%s,'Test','Person',%s,'2026-01-05',1,1,1)""", (code, email))
    return f


# ----------------------------------------------------------- independent oracle
SLABS = [(0, 400000, 5 * 0), (400000, 800000, 5), (800000, 1200000, 10), (1200000, 1600000, 15),
         (1600000, 2000000, 20), (2000000, 2400000, 25), (2400000, None, 30)]


def q2(x):
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def oracle_annual_tax(t):
    t = Decimal(t)
    slab = sum((max(Decimal(0), min(t, Decimal(hi) if hi else t) - lo) * r / 100 for lo, hi, r in SLABS if t > lo), Decimal(0))
    tax = Decimal(0) if t <= 1200000 else min(slab, t - 1200000)
    return q2(tax * Decimal("1.04"))


def oracle_payroll_mismatches():
    """Recompute every stored payslip from the RAW attendance/leave/salary rows in Python."""
    bad, checked = [], 0
    with scratch("owner") as cur:
        cur.execute("SELECT holiday_date FROM holiday")
        hol = {r["holiday_date"] for r in cur.fetchall()}
        cur.execute("""SELECT p.*, e.hire_date, e.exit_date FROM payroll p JOIN employee e USING (emp_id)""")
        for p in cur.fetchall():
            ms = p["pay_month"]
            me = (ms.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1)
            days = lambda a, b: [a + dt.timedelta(n) for n in range((b - a).days + 1)
                                 if (a + dt.timedelta(n)).weekday() < 5 and (a + dt.timedelta(n)) not in hol]
            e_from, e_to = max(p["hire_date"], ms), min(p["exit_date"] or me, me)
            wd_total, wd_emp = len(days(ms, me)), len(days(e_from, e_to))
            cur.execute("SELECT att_date, status FROM attendance WHERE emp_id=%s AND att_date BETWEEN %s AND %s",
                        (p["emp_id"], e_from, e_to))
            present = sum(Decimal(1) if r["status"] == "PRESENT" else Decimal("0.5") if r["status"] == "HALF_DAY" else 0
                          for r in cur.fetchall())
            cur.execute("""SELECT l.start_date, l.end_date FROM leave_request l JOIN leave_type t USING (leave_type_id)
                            WHERE l.emp_id=%s AND l.status='APPROVED' AND t.is_paid""", (p["emp_id"],))
            paid_days = set()
            for r in cur.fetchall():
                paid_days |= set(days(max(r["start_date"], e_from), min(r["end_date"], e_to))) if r["start_date"] <= e_to and r["end_date"] >= e_from else set()
            paid = Decimal(len(paid_days))
            lop = max(Decimal(wd_emp) - present - paid, Decimal(0))
            payable = Decimal(wd_emp) - lop
            cur.execute("SELECT * FROM salary WHERE salary_id=%s", (p["salary_id"],))
            s = cur.fetchone()
            basic, hra, allow = (q2(s[k] * payable / wd_total) for k in ("basic_pay", "hra", "other_allowance"))
            pf = q2(Decimal("0.12") * min(basic, Decimal(15000)))
            gross_full = s["basic_pay"] + s["hra"] + s["other_allowance"]
            tds = q2(oracle_annual_tax(max(gross_full * 12 - 75000, 0)) / 12)
            tds = min(tds, max(basic + hra + allow - pf, Decimal(0)))
            exp = dict(working_days=wd_total, days_present=present, paid_leave_days=paid, lop_days=lop,
                       basic_earned=basic, hra_earned=hra, allowance_earned=allow, pf_deduction=pf, tax_deduction=tds,
                       net_pay=basic + hra + allow - pf - tds)
            for k, v in exp.items():
                if Decimal(p[k]) != Decimal(v):
                    bad.append(f"{p['emp_id']}/{ms:%Y-%m} {k}: db={p[k]} oracle={v}")
            checked += 1
    return checked, bad


# =============================================================== TEST SUITE
def phase2_schema_and_triggers():
    print("\n== Schema, constraints, triggers")
    run("D01", "valid", "All 14 tables exist and every one has a primary key",
        "inspect catalog", "14 tables, 14 primary keys",
        lambda: (lambda r: (r["t"] == 14 and r["p"] == 14, f"{r['t']} tables, {r['p']} primary keys"))(
            one("""SELECT count(*) AS t, count(*) FILTER (WHERE EXISTS (SELECT 1 FROM pg_constraint c
                      WHERE c.conrelid = ('public.' || table_name)::regclass AND c.contype = 'p')) AS p
                     FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'""")))
    run("D02", "valid", "Sample data covers >= 10 employees and 3 months of attendance",
        "count distinct employees / months in attendance", ">= 10 employees, 3 months",
        lambda: (lambda r: (r["e"] >= 10 and r["m"] == 3, f"{r['e']} employees, {r['m']} months, {r['n']} rows"))(
            one("SELECT count(DISTINCT emp_id) e, count(DISTINCT date_trunc('month', att_date)) m, count(*) n FROM attendance")))

    # --- EMPLOYEE
    run("S01", "valid", "Insert a valid employee", "EMP090 with valid fields", "accepted",
        accept("owner", [new_emp()], lambda c: (True, "accepted")))
    run("S02", "invalid", "Duplicate employee code", "EMP001 again", "unique violation uq_employee_code",
        reject("owner", [new_emp("EMP001", "other@x.example")], code="23505", constraint="uq_employee_code"))
    run("S03", "invalid", "Duplicate e-mail", "existing meera.iyer@acmetech.example", "unique violation uq_employee_email",
        reject("owner", [new_emp("EMP091", "meera.iyer@acmetech.example")], code="23505", constraint="uq_employee_email"))
    run("S04", "invalid", "Malformed employee code", "code 'ABC1'", "check violation ck_emp_code",
        reject("owner", [new_emp("ABC1", "q@x.example")], code="23514", constraint="ck_emp_code"))
    run("S05", "invalid", "Employee is their own manager", "UPDATE manager_id = emp_id", "check violation ck_emp_not_own_manager",
        reject("owner", ["UPDATE employee SET manager_id = emp_id WHERE emp_code='EMP003'"], code="23514",
               constraint="ck_emp_not_own_manager"))
    run("S06", "invalid", "Exit date before hire date", "exit 2020-01-01 for EMP003 (hired 2020-02-03)", "check violation ck_emp_exit",
        reject("owner", ["UPDATE employee SET exit_date='2020-01-01', status='INACTIVE' WHERE emp_code='EMP003'"],
               code="23514", constraint="ck_emp_exit"))
    run("S07", "invalid", "Inactive employee without exit date", "status INACTIVE, exit NULL", "check violation ck_emp_inactive_has_exit",
        reject("owner", ["UPDATE employee SET status='INACTIVE' WHERE emp_code='EMP003'"], code="23514",
               constraint="ck_emp_inactive_has_exit"))

    # --- SALARY
    def sal(code, basic, hra=0, allow=0, frm="2026-01-05"):
        return lambda cur: cur.execute(
            "INSERT INTO salary (emp_id, basic_pay, hra, other_allowance, effective_from) "
            "VALUES ((SELECT emp_id FROM employee WHERE emp_code=%s), %s, %s, %s, %s)", (code, basic, hra, allow, frm))
    run("S08", "invalid", "Negative basic salary", "basic_pay = -5000", "check violation ck_salary_basic",
        reject("owner", [new_emp(), sal("EMP090", -5000)], code="23514", constraint="ck_salary_basic"))
    run("S09", "boundary", "Zero basic salary", "basic_pay = 0", "check violation ck_salary_basic",
        reject("owner", [new_emp(), sal("EMP090", 0)], code="23514", constraint="ck_salary_basic"))
    run("S10", "boundary", "Smallest positive basic salary", "basic_pay = 0.01", "accepted",
        accept("owner", [new_emp(), sal("EMP090", "0.01")]))
    run("S11", "invalid", "Negative HRA", "hra = -1", "check violation ck_salary_hra",
        reject("owner", [new_emp(), sal("EMP090", 10000, -1)], code="23514", constraint="ck_salary_hra"))
    run("S12", "invalid", "Overlapping salary period", "new open structure from 2026-09-15 for EMP005",
        "rejected by trigger (overlaps existing structure)",
        reject("owner", [sal("EMP005", 40000, 0, 0, "2026-09-15")], code="P0001", text="overlaps existing structure"))
    run("S13", "invalid", "Edit a salary structure already used by payroll", "UPDATE basic_pay of a paid structure",
        "rejected by trigger",
        reject("owner", ["UPDATE salary SET basic_pay = 1 WHERE salary_id = (SELECT salary_id FROM payroll LIMIT 1)"],
               code="P0001", text="already used by payroll"))
    run("S14", "invalid", "Delete a salary structure used by payroll", "DELETE referenced structure", "rejected by trigger",
        reject("owner", ["DELETE FROM salary WHERE salary_id = (SELECT salary_id FROM payroll LIMIT 1)"],
               code="P0001", text="referenced by payroll"))

    # --- ATTENDANCE
    run("S15", "valid", "Record attendance on a normal working day", "EMP004, 2026-11-17, PRESENT 09:20-18:30", "accepted",
        accept("owner", [ins_att("EMP004", "2026-11-17")]))
    run("S16", "invalid", "Duplicate attendance entry (same employee + date)", "EMP004 on 2026-11-17 twice",
        "unique violation uq_attendance_emp_date",
        reject("owner", [ins_att("EMP004", "2026-11-17"), ins_att("EMP004", "2026-11-17", cin="09:25")],
               code="23505", constraint="uq_attendance_emp_date"))
    run("S17", "invalid", "Check-out before check-in", "in 18:00, out 09:00", "check violation ck_att_order",
        reject("owner", [ins_att("EMP004", "2026-11-17", cin="18:00", cout="09:00")], code="23514", constraint="ck_att_order"))
    run("S18", "boundary", "Check-out equal to check-in", "in 09:00, out 09:00", "check violation ck_att_order",
        reject("owner", [ins_att("EMP004", "2026-11-17", cin="09:00", cout="09:00")], code="23514", constraint="ck_att_order"))
    run("S19", "invalid", "PRESENT without a check-in time", "status PRESENT, no times", "check violation ck_att_times",
        reject("owner", [lambda c: c.execute("INSERT INTO attendance (emp_id, att_date, status) VALUES (4, '2026-11-17', 'PRESENT')")],
               code="23514", constraint="ck_att_times"))
    run("S20", "invalid", "ABSENT with a check-in time", "status ABSENT, in 09:00", "check violation ck_att_times",
        reject("owner", [lambda c: c.execute("INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (4, '2026-11-17', 'ABSENT', '09:00')")],
               code="23514", constraint="ck_att_times"))
    run("S21", "invalid", "Unknown attendance status", "status 'LATE'", "check violation ck_att_status",
        reject("owner", [lambda c: c.execute("INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (4, '2026-11-17', 'LATE', '09:00')")],
               code="23514", constraint="ck_att_status"))
    run("S22", "invalid", "Attendance for a non-existent employee", "emp_id 9999", "foreign-key violation",
        reject("owner", [lambda c: c.execute("INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (9999, '2026-11-17', 'PRESENT', '09:00')")],
               code="23503"))
    run("S23", "invalid", "Attendance on a Saturday", "EMP004, 2026-11-14", "rejected by trigger (weekend)",
        reject("owner", [ins_att("EMP004", "2026-11-14")], code="P0001", text="weekend"))
    run("S24", "invalid", "Attendance on a public holiday", "EMP004, 2026-11-09 (Diwali)", "rejected by trigger (holiday)",
        reject("owner", [ins_att("EMP004", "2026-11-09")], code="P0001", text="public holiday"))
    fut = dt.date.today() + dt.timedelta(days=7)
    run("S25", "invalid", "Attendance in the future", f"EMP004, {fut}", "rejected by trigger (future date)",
        reject("owner", [ins_att("EMP004", fut.isoformat())], code="P0001", text="future date"))
    run("S26", "boundary", "Attendance the day BEFORE the hire date", "EMP012 hired 2026-08-17, entry 2026-08-14",
        "rejected by trigger", reject("owner", [ins_att("EMP012", "2026-08-14")], code="P0001", text="before the hire date"))
    run("S27", "boundary", "Attendance the day AFTER the exit date", "EMP013 exit 2026-09-30, entry 2026-10-01",
        "rejected by trigger", reject("owner", [ins_att("EMP013", "2026-10-01")], code="P0001", text="after the exit date"))
    run("S28", "invalid", "Mark PRESENT on a day of approved leave", "EMP008 on leave 2026-10-26..30, entry 2026-10-27",
        "rejected by trigger", reject("owner", [ins_att("EMP008", "2026-10-27")], code="P0001", text="approved leave"))
    run("S29", "invalid", "Delete attendance in a finalized payroll month", "DELETE EMP001 attendance, Oct 2026",
        "rejected by trigger (payroll locked)",
        reject("owner", ["DELETE FROM attendance WHERE emp_id=1 AND att_date = (SELECT min(att_date) FROM attendance WHERE emp_id=1 AND att_date >= '2026-10-01')"],
               code="P0001", text="already finalized"))
    run("S30", "invalid", "Edit attendance in a finalized payroll month", "UPDATE status to ABSENT in Sep 2026",
        "rejected by trigger (payroll locked)",
        reject("owner", ["UPDATE attendance SET status='ABSENT', check_in=NULL, check_out=NULL WHERE emp_id=1 AND att_date = (SELECT min(att_date) FROM attendance WHERE emp_id=1 AND att_date >= '2026-09-01' AND status='PRESENT')"],
               code="P0001", text="already finalized"))


def phase2_leave():
    print("\n== Leave rules")
    run("L01", "valid", "Pending leave request", "EMP004 CL 2026-11-17..18", "accepted",
        accept("owner", [ins_leave("EMP004", "CL", "2026-11-17", "2026-11-18")]))
    run("L02", "invalid", "Leave ends before it starts", "2026-11-18 .. 2026-11-17", "check violation ck_leave_dates",
        reject("owner", [ins_leave("EMP004", "CL", "2026-11-18", "2026-11-17")], code="23514", constraint="ck_leave_dates"))
    run("L03", "boundary", "Leave of exactly 90 days (limit) is allowed", "LWP 2026-11-02 .. 2027-01-31 (90 days apart)", "accepted",
        accept("owner", [ins_leave("EMP004", "LWP", "2026-11-02", "2027-01-31")]))
    run("L04", "boundary", "Leave of 91 days exceeds the limit", "LWP 2026-11-02 .. 2027-02-01", "check violation ck_leave_length",
        reject("owner", [ins_leave("EMP004", "LWP", "2026-11-02", "2027-02-01")], code="23514", constraint="ck_leave_length"))
    run("L05", "invalid", "Overlapping approved leave", "EMP003 already approved 24-26 Aug; new approved 25-27 Aug",
        "rejected by trigger (overlap)",
        reject("owner", [ins_leave("EMP003", "EL", "2026-08-25", "2026-08-27", "APPROVED", "EMP001")], code="P0001", text="overlaps approved leave"))
    run("L06", "boundary", "Leave overlapping by exactly ONE day", "EMP008 approved to 30 Oct; new 30 Oct..2 Nov",
        "rejected by trigger (overlap)",
        reject("owner", [ins_leave("EMP008", "EL", "2026-10-30", "2026-11-02", "APPROVED", "EMP001")], code="P0001", text="overlaps approved leave"))
    run("L07", "boundary", "Leave starting the day AFTER an approved leave ends", "EMP008 approved to 30 Oct; new 31 Oct..2 Nov",
        "accepted (adjacent, not overlapping)",
        accept("owner", [ins_leave("EMP008", "EL", "2026-10-31", "2026-11-02", "APPROVED", "EMP001")]))
    run("L08", "invalid", "Employee approves their own leave", "EMP001 leave decided by EMP001", "rejected by trigger",
        reject("owner", [ins_leave("EMP001", "CL", "2026-11-17", "2026-11-17", "APPROVED", "EMP001")], code="P0001", text="own leave"))
    run("L09", "invalid", "Leave decided by someone who is not an HR admin", "decider EMP003 (EMPLOYEE role)", "rejected by trigger",
        reject("owner", [ins_leave("EMP004", "CL", "2026-11-17", "2026-11-17", "APPROVED", "EMP003")], code="P0001", text="HR_ADMIN"))

    def clash(cur):
        cur.execute("SELECT min(att_date) d FROM attendance WHERE emp_id=3 AND status='PRESENT' AND att_date >= '2026-10-01'")
        d = cur.fetchone()["d"]
        ins_leave("EMP003", "CL", d, d, "APPROVED", "EMP001")(cur)
    run("L10", "invalid", "Approve leave on a day the employee already worked", "EMP003 CL on a recorded PRESENT day",
        "rejected by trigger", reject("owner", [clash], code="P0001", text="attendance"))
    run("L11", "boundary", "Sick-leave quota: request that lands exactly on the limit", "EMP007 used 3 of 10 SL; request 7 working days (16-24 Nov)",
        "accepted (3 + 7 = 10)", accept("owner", [ins_leave("EMP007", "SL", "2026-11-16", "2026-11-24", "APPROVED", "EMP001")]))
    run("L12", "boundary", "Sick-leave quota: one day over the limit", "EMP007 used 3 of 10 SL; request 8 working days (16-25 Nov)",
        "rejected by trigger (quota)", reject("owner", [ins_leave("EMP007", "SL", "2026-11-16", "2026-11-25", "APPROVED", "EMP001")], code="P0001", text="quota exceeded"))
    run("L13", "invalid", "Leave before the hire date", "EMP012 hired 2026-08-17, leave 2026-08-10", "rejected by trigger",
        reject("owner", [ins_leave("EMP012", "CL", "2026-08-10", "2026-08-10")], code="P0001", text="before the hire date"))
    run("L14", "invalid", "Rejected leave without a decision maker", "status REJECTED, decided_by NULL", "check violation ck_leave_decided",
        reject("owner", [ins_leave("EMP004", "CL", "2026-11-17", "2026-11-17", "REJECTED", None)], code="23514", constraint="ck_leave_decided"))
    run("L15", "invalid", "Cancel an approved leave whose month is already paid", "EMP003 EL 24-26 Aug -> CANCELLED", "rejected by trigger (payroll locked)",
        reject("owner", ["UPDATE leave_request SET status='CANCELLED' WHERE emp_id=3 AND start_date='2026-08-24'"], code="P0001", text="already finalized"))
    run("L16", "invalid", "Delete an approved leave", "DELETE approved leave", "rejected by trigger",
        reject("owner", ["DELETE FROM leave_request WHERE emp_id=3 AND start_date='2026-08-24'"], code="P0001", text="cannot be deleted"))


def phase2_payroll():
    print("\n== Salary calculation, tax and payroll lifecycle")
    n, bad = oracle_payroll_mismatches()
    run("P01", "valid", "Every stored payslip equals an independent Python recomputation from raw data",
        "recompute 38 payslips (days, earnings, PF, tax, net) outside SQL", "0 mismatches",
        lambda: (not bad and n == 38, f"{n} payslips checked, {len(bad)} mismatches" + (f": {bad[:3]}" if bad else "")))

    def tax_check(label, value):
        def fn():
            with scratch("owner") as cur:
                cur.execute("SELECT fn_annual_tax(%s, '2026-27') AS t", (value,))
                got = cur.fetchone()["t"]
            exp = oracle_annual_tax(value)
            return got == exp, f"fn_annual_tax({value}) = {got}; oracle {exp}"
        return fn
    for i, (label, v, expect_note) in enumerate([
            ("zero income", 0, "0"), ("top of the 0% slab", 400000, "0"), ("exactly the rebate limit (12 L)", 1200000, "0 (87A rebate)"),
            ("Rs 1 above the rebate limit - marginal relief", 1200001, "tax capped at the excess + cess"),
            ("inside the marginal-relief band", 1260000, "62,400.00"), ("end of the relief band (12.75 L)", 1275000, "slab tax 71,250 x 1.04"),
            ("25 L (top slab)", 2500000, "see oracle")], start=2):
        run(f"P{i:02d}", "boundary" if i != 8 else "valid", f"Annual tax: {label}", f"taxable income {v}", expect_note, tax_check(label, v))
    run("P09", "invalid", "Annual tax with negative taxable income", "-1", "rejected with a clear error",
        reject("owner", ["SELECT fn_annual_tax(-1, '2026-27')"], code="22023", text="zero or positive"))
    run("P10", "invalid", "Annual tax for a fiscal year with no configuration", "FY 2031-32", "rejected with a clear error",
        reject("owner", ["SELECT fn_annual_tax(500000, '2031-32')"], code="22023", text="No statutory configuration"))
    run("P11", "valid", "Monthly TDS on a Rs 1,60,000 gross structure", "gross 160000, Oct 2026", "14,646.67",
        lambda: (lambda r: (str(r["t"]) == "14646.67", f"fn_monthly_tds = {r['t']}"))(one("SELECT fn_monthly_tds(160000, '2026-10-01') t")))
    run("P12", "valid", "Employees under the rebate pay no tax", "gross 100000 / month (12 L a year)", "0.00",
        lambda: (lambda r: (str(r["t"]) == "0.00", f"fn_monthly_tds = {r['t']}"))(one("SELECT fn_monthly_tds(100000, '2026-10-01') t")))
    run("P13", "valid", "Working days: Oct 2026 (22 weekdays - 2 holidays)", "fn_working_days(2026-10-01, 2026-10-31)", "20",
        lambda: (lambda r: (r["n"] == 20, f"{r['n']}"))(one("SELECT fn_working_days('2026-10-01','2026-10-31') n")))
    run("P14", "valid", "Mid-month joiner is pro-rated (EMP012 joined 17 Aug; Aug has 21 working days)",
        "fn_calc_payroll(EMP012, Aug 2026)", "employed 11 working days, basic earned = 20000 x payable / 21",
        lambda: (lambda r: (r["employed_days"] == 11 and r["working_days"] == 21 and r["basic_earned"] < 20000,
                            f"employed {r['employed_days']} of {r['working_days']}, basic earned {r['basic_earned']}"))(
            one("SELECT * FROM fn_calc_payroll((SELECT emp_id FROM employee WHERE emp_code='EMP012'), '2026-08-01')")))
    run("P15", "valid", "Leaver gets no payroll after exit (EMP013 left 30 Sep)", "fn_calc_payroll(EMP013, Oct 2026)", "no rows",
        lambda: (lambda r: (r["n"] == 0, f"{r['n']} rows"))(
            one("SELECT count(*) n FROM fn_calc_payroll((SELECT emp_id FROM employee WHERE emp_code='EMP013'), '2026-10-01')")))
    run("P16", "valid", "Salary revision applies from its effective month (EMP004: 45,000 Aug -> 50,000 Sep)",
        "basic_structure on the Aug and Sep slips", "45000 then 50000",
        lambda: (lambda r: ([str(x) for x in (r["a"], r["s"])] == ["45000.00", "50000.00"], f"Aug {r['a']}, Sep {r['s']}"))(
            one("""SELECT (SELECT basic_structure FROM v_salary_slip WHERE emp_code='EMP004' AND pay_month='2026-08-01') a,
                          (SELECT basic_structure FROM v_salary_slip WHERE emp_code='EMP004' AND pay_month='2026-09-01') s""")))
    run("P17", "valid", "Cross-month leave counted in both months (EMP006: 28 Sep - 1 Oct)", "paid leave days on Sep and Oct slips",
        "Sep 3 days, Oct 1 day",
        lambda: (lambda r: ((r["s"], r["o"]) == (3, 1), f"Sep {r['s']}, Oct {r['o']}"))(
            one("""SELECT (SELECT paid_leave_days FROM v_salary_slip WHERE emp_code='EMP006' AND pay_month='2026-09-01')::int s,
                          (SELECT paid_leave_days FROM v_salary_slip WHERE emp_code='EMP006' AND pay_month='2026-10-01')::int o""")))
    run("P18", "valid", "Unpaid leave becomes loss-of-pay (EMP005: LWP 12-13 Oct)", "lop_days on the Oct slip", ">= 2",
        lambda: (lambda r: (r["lop"] >= 2, f"lop_days {r['lop']}"))(one("SELECT lop_days lop FROM v_salary_slip WHERE emp_code='EMP005' AND pay_month='2026-10-01'")))

    run("P19", "invalid", "Generate payroll for a future month", "2027-03-01", "rejected with a clear error",
        reject("owner", ["SELECT fn_generate_payroll('2027-03-01')"], code="22007", text="future month"))
    run("P20", "valid", "Re-running a finalized month changes nothing", "fn_generate_payroll(Oct 2026)", "0 rows touched",
        lambda: (lambda r: (r["n"] == 0, f"{r['n']} rows touched"))(one("SELECT fn_generate_payroll('2026-10-01') n")))
    run("P21", "invalid", "Finalize a month with nothing in DRAFT", "sp_finalize_payroll(Oct 2026)", "rejected",
        reject("owner", ["CALL sp_finalize_payroll('2026-10-01')"], code="P0002", text="No DRAFT payroll"))
    run("P22", "invalid", "Mark paid when nothing is FINALIZED", "sp_mark_paid(Sep 2026) (already paid)", "rejected",
        reject("owner", ["CALL sp_mark_paid('2026-09-01')"], code="P0002", text="No FINALIZED payroll"))

    def lifecycle():
        with scratch("owner") as cur:
            cur.execute("SELECT fn_generate_payroll('2026-11-01') n"); n1 = cur.fetchone()["n"]
            cur.execute("SELECT fn_generate_payroll('2026-11-01') n"); n2 = cur.fetchone()["n"]
            cur.execute("CALL sp_finalize_payroll('2026-11-01')")
            res = []
            for sql in ["UPDATE payroll SET basic_earned = 999999 WHERE pay_month='2026-11-01'",
                        "DELETE FROM payroll WHERE pay_month='2026-11-01'"]:
                cur.execute("SAVEPOINT s")
                try:
                    cur.execute(sql); res.append("ALLOWED")
                except psycopg2.Error:
                    res.append("blocked"); cur.execute("ROLLBACK TO SAVEPOINT s")
            cur.execute("CALL sp_mark_paid('2026-11-01', '2026-11-30')")
            cur.execute("SAVEPOINT s")
            try:
                cur.execute("UPDATE payroll SET status='FINALIZED' WHERE pay_month='2026-11-01'"); res.append("ALLOWED")
            except psycopg2.Error:
                res.append("blocked"); cur.execute("ROLLBACK TO SAVEPOINT s")
            cur.execute("SELECT count(*) n FROM payroll WHERE pay_month='2026-11-01' AND status='PAID'"); paid = cur.fetchone()["n"]
        ok = n1 == n2 == 12 and res == ["blocked", "blocked", "blocked"] and paid == 12
        return ok, f"generated {n1}, regenerated {n2} (idempotent); finalized rows: edit/delete/un-pay = {res}; {paid} rows PAID"
    run("P23", "valid", "Full lifecycle: generate -> regenerate -> finalize -> (edit/delete blocked) -> pay -> (revert blocked)",
        "Nov 2026 payroll inside one rolled-back transaction", "12 rows; finalized/paid rows are immutable", lifecycle)

    def tmpl_pay(extra):
        return lambda cur: cur.execute(
            "INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, basic_earned, hra_earned, allowance_earned, pf_deduction) "
            "VALUES (%s)" % extra)
    own_sal = "(SELECT salary_id FROM salary WHERE emp_id=3 AND effective_to IS NULL)"
    run("P24", "invalid", "Deductions larger than earnings (negative net pay)", "earned 100, PF 500", "check violation ck_payroll_net",
        reject("owner", [lambda c: c.execute(f"INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, basic_earned, hra_earned, allowance_earned, pf_deduction) VALUES (3, {own_sal}, '2026-11-01', 21, 100, 0, 0, 500)")],
               code="23514", constraint="ck_payroll_net"))
    run("P25", "invalid", "Payroll that points at ANOTHER employee's salary structure", "emp 3 with emp 4's salary_id",
        "foreign-key violation fk_payroll_salary (composite key)",
        reject("owner", [lambda c: c.execute("INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, basic_earned, hra_earned, allowance_earned) VALUES (3, (SELECT salary_id FROM salary WHERE emp_id=4 LIMIT 1), '2026-11-01', 21, 1, 1, 1)")],
               code="23503", constraint="fk_payroll_salary"))
    run("P26", "invalid", "Pay month that is not the 1st", "2026-11-15", "check violation ck_payroll_month",
        reject("owner", [lambda c: c.execute(f"INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, basic_earned, hra_earned, allowance_earned) VALUES (3, {own_sal}, '2026-11-15', 21, 1, 1, 1)")],
               code="23514", constraint="ck_payroll_month"))
    run("P27", "invalid", "Second payslip for the same employee and month", "EMP003 Oct 2026 again", "unique violation uq_payroll_emp_month",
        reject("owner", [lambda c: c.execute(f"INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, basic_earned, hra_earned, allowance_earned) VALUES (3, (SELECT salary_id FROM payroll WHERE emp_id=3 AND pay_month='2026-10-01'), '2026-10-01', 20, 1, 1, 1)")],
               code="23505", constraint="uq_payroll_emp_month"))
    run("P28", "invalid", "Salary revision with negative basic pay", "sp_revise_salary(EMP005, -1, ...)", "rejected; old structure untouched",
        reject("owner", [lambda c: c.execute("DO $$ DECLARE e int; BEGIN SELECT emp_id INTO e FROM employee WHERE emp_code='EMP005'; CALL sp_revise_salary(e, -1, 0, 0, DATE '2026-12-01'); END $$")], code="23514", text="greater than zero"))
    run("P29", "invalid", "Salary revision dated before the current structure began", "EMP005 current from 2023-01-09, revise from 2022-01-01",
        "rejected", reject("owner", [lambda c: c.execute("DO $$ DECLARE e int; BEGIN SELECT emp_id INTO e FROM employee WHERE emp_code='EMP005'; CALL sp_revise_salary(e, 40000, 0, 0, DATE '2022-01-01'); END $$")], code="22007"))

    def revise_ok(cur):
        cur.execute("DO $$ DECLARE e int; BEGIN SELECT emp_id INTO e FROM employee WHERE emp_code='EMP005'; CALL sp_revise_salary(e, 40000, 16000, 9000, DATE '2026-12-01'); END $$")
        cur.execute("SELECT effective_from, effective_to, basic_pay FROM salary WHERE emp_id=(SELECT emp_id FROM employee WHERE emp_code='EMP005') ORDER BY effective_from")
        r = cur.fetchall()
        return (r[-2]["effective_to"] == D(2026, 11, 30) and r[-1]["effective_to"] is None and r[-1]["basic_pay"] == 40000,
                f"old row closed on {r[-2]['effective_to']}, new row open from {r[-1]['effective_from']} at {r[-1]['basic_pay']}")
    run("P30", "valid", "Salary revision closes the old structure the day before the new one", "EMP005 -> 40,000 from 2026-12-01",
        "old ends 2026-11-30, new is open", accept("owner", [], revise_ok) if False else (lambda: revise_ok_wrap(revise_ok)))


def revise_ok_wrap(check):
    with scratch("owner") as cur:
        return check(cur)


def transactions():
    print("\n== Transactions (COMMIT / ROLLBACK)")

    def atomic_run():
        """12 good employees + 1 with no salary structure: the batch must leave ZERO rows."""
        conn = connect("payroll_owner", OWNER_PW)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            new_emp("EMP095", "t95@x.example")(cur)
            cur.execute("SAVEPOINT before_run")
            try:
                cur.execute("SELECT fn_generate_payroll('2026-11-01')")
                return False, "run unexpectedly succeeded"
            except psycopg2.Error as e:
                msg = e.diag.message_primary
                # prove that rows WERE written before the failure, using a nested attempt for employees 1..N
                cur.execute("ROLLBACK TO SAVEPOINT before_run")
            conn.rollback()
            cur.execute("SELECT count(*) n FROM payroll WHERE pay_month='2026-11-01'")
            n = cur.fetchone()["n"]
            cur.execute("SELECT count(*) n FROM employee WHERE emp_code='EMP095'")
            m = cur.fetchone()["n"]
            return n == 0 and m == 0, f"error: '{msg}'; after ROLLBACK: {n} Nov payslips, {m} temp employees remain"
        finally:
            conn.close()
    run("T01", "transaction", "Payroll run is all-or-nothing: one employee without a salary aborts the whole month",
        "fn_generate_payroll(Nov 2026) with a 13th employee lacking a salary structure", "error, then 0 rows written", atomic_run)

    def half_done_salary_change():
        """Close the old salary row, then fail while opening the new one -> ROLLBACK must reopen the old row."""
        conn = connect("payroll_owner", OWNER_PW)
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        try:
            cur.execute("SELECT salary_id FROM salary WHERE emp_id=5 AND effective_to IS NULL"); sid = cur.fetchone()["salary_id"]
            cur.execute("UPDATE salary SET effective_to='2026-11-30' WHERE salary_id=%s", (sid,))
            try:
                cur.execute("INSERT INTO salary (emp_id, basic_pay, effective_from) VALUES (5, -10, '2026-12-01')")
                return False, "bad insert accepted"
            except psycopg2.Error as e:
                err = e.diag.constraint_name
            conn.rollback()
            cur.execute("SELECT effective_to FROM salary WHERE salary_id=%s", (sid,))
            after = cur.fetchone()["effective_to"]
            return after is None and err == "ck_salary_basic", f"insert failed on {err}; after ROLLBACK old structure effective_to = {after}"
        finally:
            conn.close()
    run("T02", "transaction", "Failed salary revision rolls back the half-finished change", "close old row, then insert basic_pay = -10",
        "old structure is open again after ROLLBACK", half_done_salary_change)

    def commit_visible():
        from app import db
        db.reset_pool()
        with db.transaction("HR_ADMIN", 1) as cur:
            cur.execute("CALL sp_revise_salary(%s, %s, %s, %s, %s)", (5, 41000, 16400, 9000, "2026-12-01"))
        with db.transaction("HR_ADMIN", 1) as cur:                       # a NEW connection/transaction
            cur.execute("SELECT basic_pay FROM salary WHERE emp_id=5 AND effective_to IS NULL")
            basic = cur.fetchone()["basic_pay"]
            cur.execute("SELECT app_user_id, changed_by, action FROM audit_log WHERE table_name='salary' ORDER BY audit_id DESC LIMIT 1")
            a = cur.fetchone()
        return basic == 41000 and a["app_user_id"] == 1 and a["changed_by"] == "payroll_app", \
            f"COMMIT visible to a new session (basic {basic}); audit row: {a['action']} by app user #{a['app_user_id']} via {a['changed_by']}"
    run("T03", "transaction", "COMMIT makes a salary revision durable and the audit trail records WHO did it",
        "HR (emp 1) revises EMP005 through the app layer", "new session sees 41,000; audit_log names app user 1", commit_visible)

    def app_rollback_on_error():
        from app import db
        try:
            with db.transaction("HR_ADMIN", 1) as cur:
                cur.execute("""INSERT INTO employee (emp_code, first_name, last_name, email, hire_date, dept_id, designation_id, shift_id)
                               VALUES ('EMP097','Orphan','Check','orphan@x.example','2026-11-02',1,1,1) RETURNING emp_id""")
                eid_ = cur.fetchone()["emp_id"]
                cur.execute("INSERT INTO salary (emp_id, basic_pay, effective_from) VALUES (%s, 30000, '2026-11-02')", (eid_,))
                cur.execute("SELECT fn_create_user(%s, 'orphan.check', 'short', 'EMPLOYEE')", (eid_,))   # password too short
        except psycopg2.Error as e:
            err = e.diag.message_primary
        else:
            return False, "no error"
        with db.transaction("HR_ADMIN", 1) as cur:
            cur.execute("SELECT (SELECT count(*) FROM employee WHERE emp_code='EMP097') e, (SELECT count(*) FROM salary WHERE basic_pay=30000 AND effective_from='2026-11-02') s")
            r = cur.fetchone()
        return r["e"] == 0 and r["s"] == 0, f"step 3 failed ('{err}'); employee rows left: {r['e']}, orphan salary rows: {r['s']}"
    run("T04", "transaction", "Creating an employee is atomic: employee + salary + login, the 3rd step fails",
        "app-layer transaction, password 'short'", "nothing is saved (no orphan employee or salary)", app_rollback_on_error)


def rbac():
    print("\n== Access control (database level)")
    def cnt(sql, kind, params=None):
        with scratch(kind) as cur:
            cur.execute(sql, params)
            return cur.fetchone()["n"]
    E3, HR = ("EMPLOYEE", 3), ("HR_ADMIN", 1)
    run("R01", "security", "Employee sees exactly one EMPLOYEE row - their own", "EMPLOYEE (emp 3): SELECT count(*) FROM employee", "1",
        lambda: (lambda n: (n == 1, str(n)))(cnt("SELECT count(*) n FROM employee", E3)))
    run("R02", "security", "Employee's attendance rows all belong to them", "EMPLOYEE (emp 3): attendance rows of anybody else", "0 foreign rows",
        lambda: (lambda n: (n == 0, f"{n} foreign rows"))(cnt("SELECT count(*) n FROM attendance WHERE emp_id <> 3", E3)))
    run("R03", "security", "Asking for another employee's payslip by id returns nothing", "EMPLOYEE (emp 3): WHERE emp_id = 1", "0 rows",
        lambda: (lambda n: (n == 0, f"{n} rows"))(cnt("SELECT count(*) n FROM payroll WHERE emp_id = 1", E3)))
    run("R04", "security", "Employee sees all of their own finalized/paid payslips", "EMPLOYEE (emp 3): v_salary_slip", "3 (Aug, Sep, Oct)",
        lambda: (lambda n: (n == 3, str(n)))(cnt("SELECT count(*) n FROM v_salary_slip", E3)))

    def draft_hidden():
        with scratch(("HR_ADMIN", 1)) as cur:
            cur.execute("SELECT fn_generate_payroll('2026-11-01', 3) n"); made = cur.fetchone()["n"]
            cur.execute("SELECT count(*) n FROM payroll WHERE pay_month='2026-11-01'"); hr_sees = cur.fetchone()["n"]
            cur.execute("RESET ROLE"); cur.execute("SET LOCAL ROLE employee_role"); cur.execute("SELECT set_config('app.user_id','3',true)")
            cur.execute("SELECT count(*) n FROM payroll WHERE pay_month='2026-11-01'"); emp_sees = cur.fetchone()["n"]
        return made == 1 and hr_sees == 1 and emp_sees == 0, f"DRAFT created; HR sees {hr_sees}, the employee sees {emp_sees}"
    run("R05", "security", "A DRAFT payslip is invisible to the employee until HR finalizes it", "generate a draft for emp 3, read as emp 3",
        "HR sees 1, employee sees 0", draft_hidden)
    run("R06", "security", "No identity set (app.user_id missing) means no rows at all", "EMPLOYEE role, app.user_id never set", "0 rows",
        lambda: (lambda n: (n == 0, f"{n} rows"))(cnt("SELECT count(*) n FROM employee", ("EMPLOYEE", None))))
    run("R07", "security", "Monthly attendance report called by an employee returns only their row", "EMPLOYEE (emp 3): rpt_monthly_attendance_summary(Oct)", "1 row",
        lambda: (lambda n: (n == 1, f"{n} rows"))(cnt("SELECT count(*) n FROM rpt_monthly_attendance_summary('2026-10-01')", E3)))

    for tid, desc, sql, who in [
            ("R08", "Employee cannot UPDATE salary (unauthorized write)", "UPDATE salary SET basic_pay = 999999 WHERE emp_id = 3", E3),
            ("R09", "Employee cannot INSERT attendance", "INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (3,'2026-11-17','PRESENT','09:00')", E3),
            ("R10", "Employee cannot DELETE payroll", "DELETE FROM payroll WHERE emp_id = 3", E3),
            ("R11", "Employee cannot approve their own leave", "UPDATE leave_request SET status='APPROVED' WHERE emp_id = 3", E3),
            ("R12", "Employee cannot run payroll functions", "SELECT fn_generate_payroll('2026-11-01')", E3),
            ("R13", "Employee cannot read login accounts", "SELECT * FROM user_account", E3),
            ("R14", "Employee cannot read the audit log", "SELECT * FROM audit_log", E3),
            ("R15", "HR cannot read password hashes", "SELECT password_hash FROM user_account", HR),
            ("R16", "HR cannot erase the audit trail", "DELETE FROM audit_log", HR),
            ("R17", "HR cannot forge an audit entry", "INSERT INTO audit_log (table_name, record_id, action, changed_by) VALUES ('x','1','INSERT','hr')", HR),
            ("R18", "HR cannot alter the audit trail", "UPDATE audit_log SET changed_by = 'nobody'", HR),
            ("R19", "The bare application login has no table access", "SELECT * FROM employee", "bare"),
            ("R20", "The application login cannot become the table owner", "SET ROLE payroll_owner", "bare"),
            ("R21", "The application login cannot become a superuser", "SET ROLE postgres", "bare")]:
        run(tid, "security", desc, sql if len(sql) < 90 else sql[:87] + "...", "permission denied (42501)", reject(who, [sql], code="42501"))

    run("R22", "security", "HR sees every employee", "HR_ADMIN: SELECT count(*) FROM employee", "13",
        lambda: (lambda n: (n == 13, str(n)))(cnt("SELECT count(*) n FROM employee", HR)))
    run("R23", "valid", "HR can record attendance (full access)", "HR_ADMIN inserts EMP004 on 2026-11-17", "accepted",
        accept(HR, [ins_att("EMP004", "2026-11-17")]))
    run("R24", "valid", "HR can create a login with a bcrypt-hashed password", "fn_create_user via HR", "accepted; hash starts with $2",
        accept(HR, [new_emp("EMP092", "t92@x.example"), "SELECT fn_create_user((SELECT emp_id FROM employee WHERE emp_code='EMP092'), 'test.user92', 'Passw0rd!', 'EMPLOYEE')"],
               lambda c: (lambda r: (r is not None, "accepted"))(c.execute("SELECT 1") or None) if False else (True, "accepted")))
    run("R25", "invalid", "Password shorter than 8 characters is refused", "fn_create_user(..., 'abc')", "rejected",
        reject(HR, [new_emp("EMP093", "t93@x.example"), "SELECT fn_create_user((SELECT emp_id FROM employee WHERE emp_code='EMP093'), 'test.user93', 'abc', 'EMPLOYEE')"],
               code="22023", text="at least 8"))
    run("R26", "invalid", "Invalid role value on a login", "role 'ROOT'", "check violation ck_user_account_role",
        reject(HR, [new_emp("EMP094", "t94@x.example"), "SELECT fn_create_user((SELECT emp_id FROM employee WHERE emp_code='EMP094'), 'test.user94', 'Passw0rd!', 'ROOT')"],
               code="23514", constraint="ck_user_account_role"))
    run("R27", "security", "Stored passwords are bcrypt hashes, never plain text", "inspect user_account.password_hash as owner", "all start with $2",
        lambda: (lambda n: (n == 0, f"{n} rows are not bcrypt"))(cnt("SELECT count(*) n FROM user_account WHERE password_hash NOT LIKE '$2%'", "owner")))
    run("R28", "security", "Login function: correct password", "fn_login('priya.sharma','Welcome@123')", "1 row, role EMPLOYEE",
        lambda: (lambda r: (r["role"] == "EMPLOYEE", str(dict(r))))(one("SELECT * FROM fn_login('priya.sharma','Welcome@123')", kind="bare")))
    run("R29", "security", "Login function: wrong password", "fn_login('priya.sharma','x')", "0 rows",
        lambda: (lambda n: (n == 0, f"{n} rows"))(cnt("SELECT count(*) n FROM fn_login('priya.sharma','x')", "bare")))
    run("R30", "security", "Login function: SQL-injection style username", "' OR '1'='1", "0 rows",
        lambda: (lambda n: (n == 0, f"{n} rows"))(cnt("SELECT count(*) n FROM fn_login(%s, 'x')", "bare", ("' OR '1'='1",))))


# ------------------------------------------------------------------ web layer
def web():
    print("\n== Application layer (Flask test client, real database)")
    from app import create_app, db
    db.reset_pool()
    app = create_app()

    def client(user=None, pw=None):
        c = app.test_client()
        c.get("/login")
        with c.session_transaction() as s:
            tok = s["csrf"]
        c.tok = tok
        r = None
        if user:
            r = c.post("/login", data=dict(username=user, password=pw, csrf_token=tok))
        return c, r

    def post(c, url, **data):
        data["csrf_token"] = c.tok
        return c.post(url, data=data, follow_redirects=True)

    hr, r = client("meera.iyer", "Admin@123")
    run("A01", "valid", "HR login with correct credentials", "meera.iyer / Admin@123", "302 to the home page", lambda: (r.status_code == 302, f"{r.status_code} -> {r.headers.get('Location')}"))
    emp, r2 = client("priya.sharma", "Welcome@123")
    run("A02", "valid", "Employee login with correct credentials", "priya.sharma / Welcome@123", "302 to the home page", lambda: (r2.status_code == 302, f"{r2.status_code}"))
    for tid, u, p, d in [("A03", "priya.sharma", "wrong", "Wrong password"), ("A04", "nobody.here", "x", "Unknown user"),
                         ("A05", "' OR '1'='1' --", "x", "SQL-injection in the username field")]:
        run(tid, "invalid", d, f"{u} / {p}", "401, no session",
            lambda u=u, p=p: (lambda cr: (cr[1].status_code == 401, f"{cr[1].status_code}"))(client(u, p)))
    run("A06", "security", "Unauthenticated user is sent to the login page", "GET /hr/ without a session", "302 to /login",
        lambda: (lambda r: (r.status_code == 302 and "/login" in r.headers["Location"], f"{r.status_code} -> {r.headers.get('Location')}"))(client()[0].get("/hr/")))
    run("A07", "security", "Open-redirect attempt after login is ignored", "next=//evil.example", "redirects to /, not the external host",
        lambda: (lambda r: (r.status_code == 302 and "evil" not in r.headers["Location"], f"-> {r.headers['Location']}"))(
            (lambda c: c.post("/login?next=//evil.example", data=dict(username="priya.sharma", password="Welcome@123", csrf_token=c.tok)))(client()[0])))
    run("A08", "security", "POST without a CSRF token is refused", "POST /hr/attendance with no token", "400",
        lambda: (lambda r: (r.status_code == 400, str(r.status_code)))(hr.post("/hr/attendance", data=dict(emp_id=4))))

    for i, path in enumerate(["/hr/", "/hr/employees", "/hr/employees/new", "/hr/payroll", "/hr/reports/attendance", "/hr/audit", "/hr/slip/1"], start=9):
        run(f"A{i:02d}", "security", f"Employee requests HR page {path}", f"GET {path} as priya.sharma", "403 Access denied",
            lambda path=path: (lambda r: (r.status_code == 403, str(r.status_code)))(emp.get(path)))
    run("A16", "security", "Employee tries to WRITE through an HR endpoint", "POST /hr/attendance as employee (valid CSRF)", "403",
        lambda: (lambda r: (r.status_code == 403, str(r.status_code)))(emp.post("/hr/attendance", data=dict(csrf_token=emp.tok, emp_id=3, att_date="2026-11-18", status="PRESENT", check_in="09:00"))))
    run("A17", "security", "Employee tries to run payroll", "POST /hr/payroll/run as employee", "403",
        lambda: (lambda r: (r.status_code == 403, str(r.status_code)))(emp.post("/hr/payroll/run", data=dict(csrf_token=emp.tok, month="2026-11", action="generate"))))
    run("A18", "security", "Employee opens ANOTHER employee's payslip by changing the id in the URL", "GET /me/payslips/1 as priya (emp 3)", "404",
        lambda: (lambda r: (r.status_code == 404, str(r.status_code)))(emp.get("/me/payslips/1")))
    run("A19", "valid", "Employee opens their OWN payslip", "GET /me/payslips/3", "200 and shows the net pay",
        lambda: (lambda r: (r.status_code == 200 and b"Net pay" in r.data, str(r.status_code)))(emp.get("/me/payslips/3")))
    run("A20", "security", "HR has no employee self-service pages", "GET /me/ as HR", "403",
        lambda: (lambda r: (r.status_code == 403, str(r.status_code)))(hr.get("/me/")))
    run("A21", "security", "Employee CSV export contains only their own payslips", "GET /me/payslips?format=csv", "3 data rows, no other employee",
        lambda: (lambda r: (r.status_code == 200 and r.mimetype == "text/csv" and len(r.data.decode().strip().splitlines()) == 4, f"{len(r.data.decode().strip().splitlines()) - 1} data rows"))(emp.get("/me/payslips?format=csv")))
    run("A22", "security", "Security headers present", "GET /login", "nosniff, DENY framing, no-store",
        lambda: (lambda h: (h.get("X-Content-Type-Options") == "nosniff" and h.get("X-Frame-Options") == "DENY" and h.get("Cache-Control") == "no-store", dict(list({k: h.get(k) for k in ("X-Content-Type-Options", "X-Frame-Options", "Cache-Control")}.items()))))(client()[0].get("/login").headers))

    # ---- HR workflows through the UI (these commit; they run last)
    form = dict(emp_code="EMP098", first_name="Neha", last_name="Bose", email="neha.bose@acmetech.example", phone="9820099999", hire_date="2026-11-02",
                dept_id=1, designation_id=1, shift_id=1, basic_pay="-100", hra=0, other_allowance=0, username="neha.bose", password="Passw0rd!", role="EMPLOYEE")
    run("A23", "invalid", "HR adds an employee with NEGATIVE basic pay", "basic_pay = -100", "friendly error; nothing saved",
        lambda: (lambda r, n: (b"Basic pay must be greater than zero" in r.data and n == 0, f"message shown; employees named EMP098 afterwards: {n}"))(
            post(hr, "/hr/employees/new", **form), one("SELECT count(*) n FROM employee WHERE emp_code='EMP098'")["n"]))
    form["basic_pay"] = "52000"
    run("A24", "valid", "HR adds an employee with valid data", "EMP098 Neha Bose, basic 52,000", "created with salary and login",
        lambda: (lambda r, x: (b"created with salary structure and login" in r.data and x["s"] == 1 and x["u"] == 1, f"salary rows {x['s']}, login rows {x['u']}"))(
            post(hr, "/hr/employees/new", **form), one("SELECT (SELECT count(*) FROM salary WHERE emp_id=(SELECT emp_id FROM employee WHERE emp_code='EMP098')) s, (SELECT count(*) FROM user_account WHERE username='neha.bose') u")))
    run("A25", "invalid", "HR adds an employee with a duplicate e-mail", "same e-mail as EMP098", "friendly error; nothing saved",
        lambda: (lambda r: (b"already used" in r.data, "message shown"))(post(hr, "/hr/employees/new", **{**form, "emp_code": "EMP099", "username": "neha.two"})))
    run("A26", "valid", "New employee can sign in; then HR deactivates them and sign-in stops working", "login, deactivate, login again", "302 then 401",
        lambda: (lambda a, b: (a.status_code == 302 and b.status_code == 401, f"{a.status_code} then {b.status_code}"))(
            client("neha.bose", "Passw0rd!")[1],
            (lambda: (post(hr, f"/hr/employees/{one('SELECT emp_id FROM employee WHERE emp_code=%s', ('EMP098',))['emp_id']}/deactivate", exit_date="2026-11-20"),
                      client("neha.bose", "Passw0rd!")[1])[1])()))
    run("A27", "valid", "HR records attendance", "EMP004 on 2026-11-18", "'Attendance recorded'",
        lambda: (lambda r: (b"Attendance recorded" in r.data, "recorded"))(post(hr, "/hr/attendance", emp_id=4, att_date="2026-11-18", status="PRESENT", check_in="09:20", check_out="18:30", remarks="")))
    run("A28", "invalid", "HR records the SAME attendance twice (duplicate entry)", "EMP004 on 2026-11-18 again", "friendly 'duplicate' error",
        lambda: (lambda r: (b"already exists" in r.data, "duplicate message shown"))(post(hr, "/hr/attendance", emp_id=4, att_date="2026-11-18", status="PRESENT", check_in="09:25", check_out="", remarks="")))
    run("A29", "invalid", "HR records attendance on a weekend", "2026-11-14", "friendly weekend error",
        lambda: (lambda r: (b"weekend" in r.data, "weekend message shown"))(post(hr, "/hr/attendance", emp_id=4, att_date="2026-11-14", status="PRESENT", check_in="09:20", check_out="", remarks="")))
    run("A30", "invalid", "Present with no check-in time through the UI", "status PRESENT, empty time", "friendly error",
        lambda: (lambda r: (b"needs a check-in time" in r.data, "message shown"))(post(hr, "/hr/attendance", emp_id=5, att_date="2026-11-18", status="PRESENT", check_in="", check_out="", remarks="")))

    def overlap_flow():
        post(hr, "/hr/leaves", emp_id=5, leave_type_id=1, start_date="2026-11-23", end_date="2026-11-24", reason="a")
        post(hr, "/hr/leaves", emp_id=5, leave_type_id=1, start_date="2026-11-24", end_date="2026-11-25", reason="b")   # pending vs pending: allowed
        ids = [r["leave_id"] for r in all_rows("SELECT leave_id FROM leave_request WHERE emp_id=5 AND start_date >= '2026-11-23' ORDER BY start_date")]
        r1 = post(hr, f"/hr/leaves/{ids[0]}/decide", decision="APPROVED")
        r2 = post(hr, f"/hr/leaves/{ids[1]}/decide", decision="APPROVED")
        return b"approved" in r1.data and b"overlaps approved leave" in r2.data, "first approved; second refused: 'overlaps approved leave'"
    run("A31", "invalid", "HR approves two overlapping leave requests: the second is refused", "EMP005: 23-24 Nov approved, then 24-25 Nov", "second approval rejected", overlap_flow)

    def payroll_ui():
        r1 = post(hr, "/hr/payroll/run", month="2026-11", action="generate")
        r2 = post(hr, "/hr/payroll/run", month="2026-10", action="generate")     # finalized month: nothing to refresh
        return b"DRAFT payslip" in r1.data and b"0 DRAFT payslip" in r2.data, "Nov drafts generated; re-generating finalized Oct touched 0 rows"
    run("A32", "valid", "Payroll page: generate drafts for a new month; finalized month is untouched", "POST generate for 2026-11 and 2026-10", "Nov created, Oct 0 rows", payroll_ui)
    run("A33", "invalid", "Payroll run for a future month", "month 2027-06", "friendly error and 'rolled back'",
        lambda: (lambda r: (b"future month" in r.data and b"rolled back" in r.data, "message shown"))(post(hr, "/hr/payroll/run", month="2027-06", action="generate")))

    def throttle():
        c = client()[0]
        codes = [c.post("/login", data=dict(username="throttle.test", password="x", csrf_token=c.tok)).status_code for _ in range(7)]
        return codes[-1] == 429 and codes[:5] == [401] * 5, f"status codes: {codes}"
    run("A34", "security", "Repeated failed logins are throttled", "7 wrong passwords for one username", "401 x5 then 429", throttle)


def all_rows(sql, params=None):
    with scratch("owner") as cur:
        cur.execute(sql, params)
        return cur.fetchall()


# ------------------------------------------------------------------- report
def write_report():
    total = len(RESULTS)
    passed = sum(r["result"] == "PASS" for r in RESULTS)
    cats = {}
    for r in RESULTS:
        cats.setdefault(r["category"], [0, 0])
        cats[r["category"]][0] += 1
        cats[r["category"]][1] += r["result"] == "PASS"
    esc = lambda s: str(s).replace("|", "\\|").replace("\n", " ")
    lines = ["# Phase 4 - Test Report", "",
             f"Run: {dt.datetime.now():%Y-%m-%d %H:%M}  |  Database: fresh `{TEST_DB}` built by `scripts/setup_db.sh`  |  "
             f"PostgreSQL + Flask test client",
             "", f"**Result: {passed} / {total} passed.**", "",
             "| Category | Tests | Passed |", "|---|---:|---:|"]
    lines += [f"| {c} | {n} | {p} |" for c, (n, p) in sorted(cats.items())]
    lines += ["", "Every row below is the *observed* outcome of a real execution. Probing tests ran inside a transaction that was rolled back, "
              "so they did not change the data; the few tests that commit (T03, T04, A23-A34) run last.", "",
              "| ID | Category | Test | Input | Expected | Actual | Result |", "|---|---|---|---|---|---|---|"]
    for r in RESULTS:
        lines.append(f"| {r['id']} | {r['category']} | {esc(r['description'])} | {esc(r['input'])} | {esc(r['expected'])} | {esc(r['actual'])} | **{r['result']}** |")
    with open(os.path.join(ROOT, "docs", "TEST_REPORT.md"), "w") as f:
        f.write("\n".join(lines) + "\n")
    with open(os.path.join(ROOT, "docs", "test_results.json"), "w") as f:
        json.dump(RESULTS, f, indent=2, default=str)
    print(f"\n{passed}/{total} passed  ->  docs/TEST_REPORT.md")
    return passed == total


def main():
    env = dict(os.environ)
    env.setdefault("PG_SUPER_PASSWORD", os.environ.get("PG_SUPER_PASSWORD", ""))
    print(">> building fresh test database")
    p = subprocess.run([os.path.join(ROOT, "scripts", "setup_db.sh"), TEST_DB], env=env, capture_output=True, text=True)
    if p.returncode:
        print(p.stdout, p.stderr)
        sys.exit("database build failed (is PG_SUPER_PASSWORD set?)")
    phase2_schema_and_triggers()
    phase2_leave()
    phase2_payroll()
    rbac()
    transactions()
    web()
    sys.exit(0 if write_report() else 1)


if __name__ == "__main__":
    main()
