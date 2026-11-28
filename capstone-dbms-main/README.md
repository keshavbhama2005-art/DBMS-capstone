# Payroll & Attendance Management System

**Capstone project - Database Management Systems**

| | |
|---|---|
| **Name** | KESHAV |
| **Roll No.** | 2501010040 |
| **Section** | C |
| **Programme** | B.Tech CSE (Core) |

One connected application on **PostgreSQL 16** and **Flask**: a normalized schema, payroll logic in stored functions and triggers,
SQL reports with measured indexes, role-based access enforced by the database itself, and a web interface for HR/Admin and employees.
The five phases are layers of the same system, not separate scripts: the web app calls the Phase 2 functions, reads the Phase 3 reports,
and runs under the Phase 4 roles on the unchanged Phase 1 schema.

| Phase | What it is | Where | Evidence |
|---|---|---|---|
| 1 Data model | 14 tables, ER diagram, 3NF/BCNF argument | `sql/01_schema.sql`, [`docs/PHASE1_DESIGN.md`](docs/PHASE1_DESIGN.md) | `docs/er/er_diagram.png` |
| 2 Procedures | salary + tax functions, 4 validation triggers + an audit trigger, 13 employees x 3 months of data | `sql/02_functions.sql`, `03_triggers.sql`, `04_seed_data.sql` | `docs/output_traces/02_*.txt`, tests S/L/P |
| 3 Reports | monthly attendance summary, salary slip, late-marks report, indexes, before/after plans | `sql/05_reports.sql`, `06_indexes.sql` | [`docs/PHASE3_OPTIMIZATION.md`](docs/PHASE3_OPTIMIZATION.md), `output_traces/03-05_*` |
| 4 Security & testing | RBAC with row-level security, transactions, 146 tests | `sql/07_security.sql`, `08_transaction_demo.sql`, `tests/run_tests.py` | [`docs/TEST_REPORT.md`](docs/TEST_REPORT.md), `output_traces/06-07_*` |
| 5 Application | role-based web UI over the exact backend above | `app/`, `run.py` | `docs/screenshots/` (19), [`docs/REPORT.md`](docs/REPORT.md) |

## Quick start

Requirements: **PostgreSQL 16 or newer** (developed and tested on 16; database setup also verified on 19) (the role setup uses PG16 `GRANT ... WITH INHERIT FALSE`; security-invoker views need 15+), Python 3.10+, Graphviz (`dot`, only for the ER diagram).

```bash
pip install -r requirements.txt

# 1. build the database (needs a PostgreSQL superuser to create roles and the database)
export PG_SUPER_PASSWORD='<password of the postgres superuser>'
scripts/setup_db.sh                       # creates payroll_db with schema, logic, data, reports, indexes, security

# 2. run the web app
python run.py                             # http://127.0.0.1:5000
```

`setup_db.sh` is idempotent (it drops and recreates the database). Use `scripts/setup_db.sh mydb --empty` for everything except sample data.
Connection settings: `PGHOST`, `PGPORT`, `PAYROLL_DB` (default `payroll_db`), `PAYROLL_APP_PASSWORD`, `PAYROLL_OWNER_PASSWORD`, `SECRET_KEY`, `PORT`.

### Demo logins (sample data only - the passwords are public, change them for anything real)

| Role | Username | Password | Can do |
|---|---|---|---|
| HR / Admin | `meera.iyer` or `vikram.singh` | `Admin@123` | everything: employees, attendance, leave decisions, payroll runs, all reports, audit log |
| Employee | `priya.sharma` (and any `first.last`) | `Welcome@123` | **read-only, own records**: attendance, leave, payslips |

## What to try (a 5-minute tour)

1. Sign in as **meera.iyer**. Dashboard shows headcount, latest attendance, payroll status, most late arrivals.
2. **Employees -> Karthik Reddy**: salary history shows the 1 Sep raise as two effective-dated rows. **Reports -> Late-marks** and **Monthly attendance**: change the month; export CSV.
3. **Payroll -> Oct 2026**: the register with column totals; click a row for the salary slip (print-friendly). *Generate drafts* for Nov 2026, then try *Finalize*.
4. **Attendance**: try to record a duplicate day, a weekend, a holiday or a day inside a finalized month; the database refuses each with a plain message.
5. **Leave**: record two overlapping requests and approve both; the second approval is refused.
6. Sign out, sign in as **priya.sharma**. She sees only herself. Open `/hr/employees` (403) or change the payslip id in the URL to someone else's (404).

## Tests, benchmark, traces

```bash
export PG_SUPER_PASSWORD=...
python tests/run_tests.py                 # builds a fresh payroll_test DB, runs 146 tests, writes docs/TEST_REPORT.md
python scripts/benchmark_indexes.py       # builds a 783k-row copy, EXPLAIN ANALYZE before/after, writes docs/PHASE3_OPTIMIZATION.md
scripts/make_traces.sh                    # psql output of reports, RBAC and COMMIT/ROLLBACK demos -> docs/output_traces/
python scripts/make_er_diagram.py         # ER diagram from the live catalog (docs/er/)
python scripts/take_screenshots.py        # needs the app running; Playwright + Chromium
```

Test result: **146 / 146 passed** (27 valid, 55 invalid, 17 boundary, 43 security, 4 transaction). Highlights: every stored payslip is recomputed independently in Python
from raw rows (38/38 match); tax boundaries at the rebate limit; negative salary; duplicate attendance; unauthorized reads/writes at database and HTTP level; rollback of half-finished operations.

## Project layout

```
sql/        01_schema  02_functions  03_triggers  04_seed_data  05_reports  06_indexes  07_security   (run in this order by setup_db.sh)
            08_transaction_demo  09_rbac_demo                                                        (demonstrations, run by make_traces.sh)
app/        db.py (the only place that talks to PostgreSQL)  auth.py  hr.py  me.py  util.py  templates/  static/
tests/      run_tests.py
scripts/    setup_db.sh  benchmark_indexes.py  make_traces.sh  make_er_diagram.py  take_screenshots.py
docs/       PHASE1_DESIGN.md  PHASE3_OPTIMIZATION.md  TEST_REPORT.md  REPORT.md  er/  screenshots/  output_traces/
```

## How the pieces fit (design decisions worth knowing)

* **Business rules live in the database.** The web layer is thin: it validates nothing the database does not also validate. A second client (an API, a CSV import) inherits every rule.
* **Salary calculation** (`fn_calc_payroll`): `earned = structure x (days present + paid-leave days) / working days in the month`; half-day = 0.5; absent, unpaid leave and the other half of a half-day are loss-of-pay;
  PF = 12 % of basic capped at a Rs 15,000 wage; mid-month joiners and leavers are pro-rated by employed working days.
* **Tax deduction** (`fn_annual_tax`, `fn_monthly_tds`): new-regime slabs read from `tax_slab`, standard deduction, Section 87A rebate, **marginal relief** just above the rebate limit, 4 % cess; monthly TDS = tax on the projected year / 12.
  All parameters are rows in `statutory_config` / `tax_slab`, so a new budget needs data, not code.
* **Triggers** reject: attendance on weekends/holidays/future/outside employment/on approved leave; leave that overlaps approved leave, clashes with worked days, exceeds the annual quota,
  or is "approved" by the applicant or a non-HR user; overlapping salary periods; edits to a salary structure already used by payroll; **any** change to attendance or approved leave in a month whose payroll is finalized; any edit/delete of FINALIZED/PAID payroll.
* **Lifecycle:** payroll goes `DRAFT -> FINALIZED -> PAID`. Drafts can be regenerated freely (idempotent); once finalized a month is locked and employees can see their payslip.
* **RBAC:** the app logs in as a single database user (`payroll_app`) with no table privileges, then `SET LOCAL ROLE hr_admin | employee_role` per transaction and passes the user id to row-level-security policies.
  `employee_role` is read-only and sees only rows with its own `emp_id` (and only finalized payslips). `hr_admin` has full DML but cannot read password hashes, and cannot edit or forge the audit log.
* **Transactions:** every write in `app/hr.py` runs in one transaction (`app/db.py`): COMMIT on success, ROLLBACK on any error. A payroll run for 12 employees is all-or-nothing; creating an employee (row + salary + login) is all-or-nothing. See `docs/output_traces/07_transaction_demo.txt`.
* **Passwords** are bcrypt hashes made and checked inside PostgreSQL (`pgcrypto`); login attempts are throttled; every POST carries a CSRF token; responses are `no-store`.

## Honest limitations

* **Impersonation inside a compromised session:** RLS trusts the transaction-local setting `app.user_id`, which the application sets from the authenticated session. Any code running as `employee_role` could call `set_config` and change it.
  This is safe here because the app only runs fixed, parameterized queries; a design that lets users run arbitrary SQL would need per-user database roles instead.
* Demo passwords are public; the app serves plain HTTP (put it behind TLS); there is no password reset, MFA or email.
* Employees are read-only by specification, so they cannot apply for leave themselves; HR records requests for them (a natural extension: an `INSERT`-only policy limited to their own `emp_id`).
* Statutory numbers (slabs, rebate, PF ceiling) are sample-data entries from public Budget information and must be verified by a payroll professional before real use.
* Index timings come from one machine; the reproducible result is the change of plan and buffer counts. Details and caveats in `docs/PHASE3_OPTIMIZATION.md`.
