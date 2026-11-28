#!/usr/bin/env python3
"""
PHASE 3 - index impact, measured (EXPLAIN ANALYZE before / after).

    PG_SUPER_PASSWORD=... python scripts/benchmark_indexes.py [EMPLOYEES] [MONTHS]

The Phase 2 sample data (13 employees, ~750 attendance rows) is far too small for a planner to
prefer an index, so the benchmark builds a scaled copy of the SAME schema in database
`payroll_bench` (default 1,500 employees x 24 months ~ 780,000 attendance rows), then for each
report query:
    1. runs it with the Phase 3 indexes dropped            ("before")
    2. creates the indexes by executing sql/06_indexes.sql ("after")
    3. runs it again, 7 timed runs each, reporting the median
Output: docs/PHASE3_OPTIMIZATION.md and the raw plans in docs/output_traces/.
"""
import os
import re
import statistics
import subprocess
import sys
import datetime as dt

import psycopg2

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
N_EMP = int(sys.argv[1]) if len(sys.argv) > 1 else 1500
N_MONTHS = int(sys.argv[2]) if len(sys.argv) > 2 else 24
DB = "payroll_bench"
HOST, PORT = os.environ.get("PGHOST", "127.0.0.1"), os.environ.get("PGPORT", "5432")
SUPER_PW = os.environ["PG_SUPER_PASSWORD"]
OWNER_PW = os.environ.get("PAYROLL_OWNER_PASSWORD", "owner_demo_pw")
DROP = ["ix_attendance_date_cover", "ix_leave_approved_range", "ix_payroll_month"]
START = dt.date(2025, 1, 1)

QUERIES = [
    ("Q1 Late-marks report (one month, all employees)",
     "SELECT * FROM rpt_late_marks_summary(DATE '2026-03-01', DATE '2026-03-31')",
     "att_date range over the whole attendance table; the unique (emp_id, att_date) index cannot help because the filter is on date alone."),
    ("Q2 Late-marks detail list (one week)",
     "SELECT * FROM rpt_late_marks(DATE '2026-03-09', DATE '2026-03-15')",
     "Same predicate, narrower range: the more selective the range, the bigger the win."),
    ("Q3 Payroll register / salary slips for one month",
     "SELECT emp_code, employee_name, gross_earned, net_pay FROM v_salary_slip WHERE pay_month = DATE '2026-03-01'",
     "payroll filtered on pay_month only (the unique index starts with emp_id)."),
    ("Q4 Monthly attendance summary (one month, all employees)",
     "SELECT * FROM rpt_monthly_attendance_summary(DATE '2026-03-01')",
     "per-employee LATERAL lookups into attendance (unique index, unchanged) and into approved leave (new partial index)."),
]


def conn(user, pw, db=DB, autocommit=False):
    c = psycopg2.connect(host=HOST, port=PORT, dbname=db, user=user, password=pw)
    c.autocommit = autocommit
    return c


def build():
    print(f">> building {DB}: {N_EMP} employees x {N_MONTHS} months")
    env = dict(os.environ, PG_SUPER_PASSWORD=SUPER_PW)
    subprocess.run([os.path.join(ROOT, "scripts", "setup_db.sh"), DB, "--empty"], env=env, check=True, capture_output=True)
    su = conn("postgres", SUPER_PW, autocommit=True)
    cur = su.cursor()
    cur.execute("SET session_replication_role = replica")        # bulk load: skip row triggers (data is generated consistent)
    end = (START.replace(day=1) + dt.timedelta(days=31 * N_MONTHS)).replace(day=1)
    cur.execute("INSERT INTO department (dept_name) SELECT 'Dept ' || g FROM generate_series(1, 12) g")
    cur.execute("INSERT INTO designation (title) SELECT 'Role ' || g FROM generate_series(1, 20) g")
    cur.execute("""INSERT INTO shift (shift_name, start_time, end_time, grace_minutes)
                   VALUES ('General','09:30','18:30',15), ('Early','08:00','17:00',10), ('Late','12:00','21:00',15)""")
    cur.execute("""INSERT INTO leave_type (code, type_name, is_paid, annual_quota)
                   VALUES ('CL','Casual',true,12), ('SL','Sick',true,10), ('EL','Earned',true,15), ('LWP','Unpaid',false,NULL)""")
    cur.execute("INSERT INTO statutory_config VALUES ('2025-26',75000,1200000,0.04,0.12,15000), ('2026-27',75000,1200000,0.04,0.12,15000)")
    cur.execute(f"""INSERT INTO employee (emp_code, first_name, last_name, email, hire_date, dept_id, designation_id, shift_id)
                   SELECT 'EMP' || lpad(g::text, 5, '0'), 'First' || g, 'Last' || g, 'user' || g || '@bench.example', DATE '2024-01-01',
                          1 + g % 12, 1 + g % 20, 1 + g % 3
                     FROM generate_series(1, {N_EMP}) g""")
    cur.execute("""INSERT INTO salary (emp_id, basic_pay, hra, other_allowance, effective_from)
                   SELECT emp_id, 30000 + (emp_id % 50) * 1000, 12000, 6000, DATE '2024-01-01' FROM employee""")
    cur.execute(f"""INSERT INTO attendance (emp_id, att_date, check_in, check_out, status)
                   SELECT e.emp_id, d::date,
                          s.start_time + make_interval(mins => CASE WHEN abs(hashtext(e.emp_id || d::text)) % 100 < 12
                                                                    THEN s.grace_minutes + 1 + abs(hashtext('x' || e.emp_id || d::text)) % 60
                                                                    ELSE -15 + abs(hashtext('y' || e.emp_id || d::text)) % 30 END),
                          s.end_time, 'PRESENT'
                     FROM employee e JOIN shift s USING (shift_id)
                    CROSS JOIN generate_series(DATE '{START}', DATE '{end}' - 1, interval '1 day') d
                    WHERE EXTRACT(ISODOW FROM d) < 6""")
    cur.execute(f"""INSERT INTO leave_request (emp_id, leave_type_id, start_date, end_date, reason, status, decided_by, decided_on)
                   SELECT e.emp_id, 1 + n % 3, d, d, 'bench', 'APPROVED', 1, now()
                     FROM employee e CROSS JOIN LATERAL (
                          SELECT n, (DATE '2025-01-06' + ((abs(hashtext(e.emp_id || '-' || n)) % {N_MONTHS * 4}) * 7 + (n % 5)))::date AS d
                            FROM generate_series(1, 10) n) x
                    ON CONFLICT DO NOTHING""")
    cur.execute(f"""INSERT INTO payroll (emp_id, salary_id, pay_month, working_days, days_present, basic_earned, hra_earned,
                                        allowance_earned, pf_deduction, tax_deduction, status, finalized_on)
                   SELECT s.emp_id, s.salary_id, m::date, 21, 21, s.basic_pay, s.hra, s.other_allowance, 1800, 0, 'FINALIZED', now()
                     FROM salary s CROSS JOIN generate_series(DATE '{START}', DATE '{end}' - 1, interval '1 month') m""")
    cur.execute("RESET session_replication_role")
    for t in ("employee", "attendance", "leave_request", "salary", "payroll"):
        cur.execute(f"SELECT count(*) FROM {t}")
        print(f"   {t:<14}{cur.fetchone()[0]:>10,}")
    su.close()


def explain(cur, sql):
    cur.execute("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF, TIMING OFF) " + sql)
    return "\n".join(r[0] for r in cur.fetchall())


def timed(cur, sql, runs=7):
    times, plan = [], ""
    explain(cur, sql)                                            # warm-up
    for _ in range(runs):
        cur.execute("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) " + sql)
        plan = "\n".join(r[0] for r in cur.fetchall())
        times.append(float(re.search(r"Execution Time: ([\d.]+) ms", plan).group(1)))
    return statistics.median(times), min(times), max(times), plan


def scan_summary(plan):
    kinds = []
    for pat in ("Index Only Scan", "Index Scan", "Bitmap Heap Scan", "Seq Scan"):
        for m in re.finditer(pat + r" (?:using \S+ )?on (\w+)", plan):
            kinds.append(f"{pat} on {m.group(1)}")
    return ", ".join(dict.fromkeys(kinds))


def buffers(plan):
    m = re.search(r"Buffers: shared hit=(\d+)(?: read=(\d+))?", plan)
    return int(m.group(1)) + int(m.group(2) or 0) if m else 0


def main():
    build()
    ow = conn("payroll_owner", OWNER_PW, autocommit=True)
    cur = ow.cursor()
    for i in DROP:
        cur.execute(f"DROP INDEX IF EXISTS {i}")
    cur.execute("VACUUM (ANALYZE) attendance"); cur.execute("VACUUM (ANALYZE) leave_request"); cur.execute("VACUUM (ANALYZE) payroll")
    print(">> BEFORE (Phase 3 indexes dropped)")
    before = {q[0]: timed(cur, q[1]) for q in QUERIES}
    for k, v in before.items():
        print(f"   {k[:55]:<56}{v[0]:>10.1f} ms")

    cur.execute(open(os.path.join(ROOT, "sql", "06_indexes.sql")).read())
    cur.execute("VACUUM (ANALYZE) attendance"); cur.execute("VACUUM (ANALYZE) leave_request"); cur.execute("VACUUM (ANALYZE) payroll")
    print(">> AFTER  (sql/06_indexes.sql applied)")
    after = {q[0]: timed(cur, q[1]) for q in QUERIES}
    for k, v in after.items():
        print(f"   {k[:55]:<56}{v[0]:>10.1f} ms   x{before[k][0] / v[0]:.1f} faster")

    cur.execute("SELECT pg_size_pretty(pg_relation_size('attendance')), pg_size_pretty(pg_relation_size('ix_attendance_date_cover')), "
                "pg_size_pretty(pg_relation_size('ix_leave_approved_range')), pg_size_pretty(pg_relation_size('ix_payroll_month'))")
    sizes = cur.fetchone()
    counts = {}
    for t in ("employee", "attendance", "leave_request", "payroll"):
        cur.execute(f"SELECT count(*) FROM {t}"); counts[t] = cur.fetchone()[0]
    cur.execute("SELECT version()"); ver = cur.fetchone()[0].split(" on ")[0]
    ow.close()

    out = os.path.join(ROOT, "docs")
    os.makedirs(os.path.join(out, "output_traces"), exist_ok=True)
    md = ["# Phase 3 - Index optimization: execution plans before / after", "",
          f"*Measured on {ver}; run {dt.datetime.now():%Y-%m-%d %H:%M}. Median of 7 timed `EXPLAIN (ANALYZE, BUFFERS)` runs after a warm-up; "
          "tables were `VACUUM (ANALYZE)`d in both states.*", "",
          "## Why a scaled dataset", "",
          "The Phase 2 sample data has 13 employees and about 750 attendance rows. At that size PostgreSQL correctly prefers a sequential scan "
          "(reading 6 pages is cheaper than walking an index), so an index cannot show a benefit. To measure the effect honestly, "
          "`scripts/benchmark_indexes.py` builds a **scaled copy of the identical Phase 1 schema** in a separate database and runs the **same "
          "report SQL** against it:", "",
          "| Table | Rows |", "|---|---:|"] + [f"| {t} | {n:,} |" for t, n in counts.items()] + [
          "", f"Index sizes: attendance table {sizes[0]}; `ix_attendance_date_cover` {sizes[1]}; `ix_leave_approved_range` {sizes[2]}; `ix_payroll_month` {sizes[3]}.", "",
          "## Results", "",
          "| Report query | Before (ms) | After (ms) | Speed-up | Buffers before -> after | Plan after |", "|---|---:|---:|---:|---|---|"]
    for q in QUERIES:
        b, a = before[q[0]], after[q[0]]
        md.append(f"| {q[0]} | {b[0]:.1f} | {a[0]:.1f} | **{b[0] / a[0]:.1f}x** | {buffers(b[3]):,} -> {buffers(a[3]):,} | {scan_summary(a[3])} |")
    md += ["", "Indexes created by `sql/06_indexes.sql` that these reports use: `ix_attendance_date_cover (att_date) INCLUDE (emp_id, status, check_in)`, "
           "`ix_leave_approved_range (emp_id, start_date, end_date) WHERE status = 'APPROVED'`, `ix_payroll_month (pay_month) INCLUDE (emp_id, status, net_pay)`.", ""]
    for q in QUERIES:
        b, a = before[q[0]], after[q[0]]
        md += [f"## {q[0]}", "", f"`{q[1]}`", "", q[2], "", f"**Before** - median {b[0]:.1f} ms (min {b[1]:.1f}, max {b[2]:.1f}); scans: {scan_summary(b[3]) or 'n/a'}", "",
               "```", b[3], "```", "", f"**After** - median {a[0]:.1f} ms (min {a[1]:.1f}, max {a[2]:.1f}); scans: {scan_summary(a[3]) or 'n/a'}", "", "```", a[3], "```", ""]
        with open(os.path.join(out, "output_traces", f"explain_{q[0][:2].lower()}_before.txt"), "w") as f:
            f.write(q[1] + "\n\n" + b[3] + "\n")
        with open(os.path.join(out, "output_traces", f"explain_{q[0][:2].lower()}_after.txt"), "w") as f:
            f.write(q[1] + "\n\n" + a[3] + "\n")
    md += ["## Reading the results", "",
           "* **Q3 was fixed by a query rewrite, not only by an index.** The first benchmark run exposed that `v_salary_slip` computed fiscal-year-to-date totals with a "
           "window function, which aggregates every payroll row before the month filter is applied: 194 ms for one month's register. Replacing it with a per-row "
           "LATERAL lookup (see `sql/05_reports.sql`) brought the same report to about 4.6 ms *before* any Phase 3 index (about 40x), and `ix_payroll_month` then adds the "
           "further gain shown above. The numbers in the table are for the final, rewritten view.",
           "* A plan that reads fewer buffers (8 kB pages) is doing less work regardless of machine speed; compare the buffer counts as well as the milliseconds.",
           "* The trade-off is write cost and disk: each index must be maintained on every INSERT/UPDATE. Attendance is written once per employee per day and read "
           "by every report, so a read-optimized index is the right trade here; the sizes above are small relative to the table.",
           "* Timings vary between machines and runs; the shape of the plan (sequential scan -> index/bitmap/index-only scan) is the reproducible result. "
           "Re-run with `python scripts/benchmark_indexes.py` to regenerate this file."]
    with open(os.path.join(out, "PHASE3_OPTIMIZATION.md"), "w") as f:
        f.write("\n".join(md) + "\n")
    print("written docs/PHASE3_OPTIMIZATION.md")


if __name__ == "__main__":
    main()
