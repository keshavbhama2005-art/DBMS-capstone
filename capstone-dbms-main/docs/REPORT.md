# Payroll & Attendance Management - Final Report

## 1. What was built

A working payroll and attendance system for a mid-sized company, built as **one application with five layers**. Each layer uses the previous one unchanged:

1. **Schema (Phase 1)** - 14 tables in 3NF/BCNF with 13 foreign keys and 43 check constraints; ER diagram generated from the live database.
2. **Logic (Phase 2)** - salary calculation, Indian new-regime tax with rebate and marginal relief, PF, and triggers that refuse bad attendance/leave/salary/payroll changes. 13 employees, 750 attendance rows, 16 leave requests, 38 payslips across Aug-Oct 2026, with deliberate edge cases (mid-month joiner, leaver, raise, cross-month leave, unpaid leave).
3. **Reports (Phase 3)** - monthly attendance summary, salary slip, late-marks report; indexes measured with `EXPLAIN ANALYZE`.
4. **Security & testing (Phase 4)** - role-based access enforced by PostgreSQL row-level security, transactional payroll runs, a 146-case test suite.
5. **Application (Phase 5)** - Flask web app with an HR/Admin area and a read-only employee area, calling exactly the functions, views and roles above.

## 2. Results

| Area | Result |
|---|---|
| Correctness of salary logic | All 38 stored payslips match an **independent Python recomputation** from the raw attendance, leave and salary rows (days, earnings, PF, tax, net). |
| Tax | Boundary cases at 0, 4 L, the 12 L rebate limit, Rs 1 above it, inside the marginal-relief band, its end (12.75 L) and the top slab all agree with the oracle. |
| Test suite | **146 / 146 passed**: 27 valid, 55 invalid, 17 boundary, 43 security, 4 transaction cases ([`TEST_REPORT.md`](TEST_REPORT.md)). |
| Index impact (783,000 attendance rows) | Monthly attendance summary **1,128 ms -> 121 ms (9.3x)**, 301,427 -> 41,309 buffer reads, because the partial leave index replaced 1,500 repeated sequential scans. Late-marks report: 37,542 -> 191 buffers (about 200x fewer pages) but only **1.5x** in time, because the table was cached and PostgreSQL already scanned it in parallel ([`PHASE3_OPTIMIZATION.md`](PHASE3_OPTIMIZATION.md)). |
| A defect the benchmark found | The salary-slip view computed year-to-date totals with a window function that aggregated every payroll row before the month filter applied: 194 ms for one month's register. Rewritten as a per-row lookup: 4.6 ms (about 40x). |
| A defect the tests found | A leave request ending before it started was refused with a cryptic range error, because the overlap trigger ran before the check constraint. Fixed by validating date order first, so the user gets a clear message. |

## 3. How the security model works

* The web app connects as one database login, `payroll_app`, that owns no privileges. For each request it opens a transaction, runs `SET LOCAL ROLE hr_admin` or `employee_role`, and stores the signed-in employee id in a transaction-local setting.
* **Employee**: `SELECT` only; row-level security shows only rows whose `emp_id` is the signed-in employee, and only *finalized/paid* payslips. Asking for a colleague's payslip by id returns no row (HTTP 404). Every write fails with `permission denied`.
* **HR/Admin**: full access to business tables, but **no** access to password hashes and only `SELECT` on the audit log, so even an HR account cannot rewrite history.
* Because the rules sit in the database, they hold for any future client, not only this UI. Tests R01-R30 (database) and A06-A22 (HTTP) check both layers.

## 4. Real-world use cases

* **Month-end payroll for a 50-500 person company.** HR generates drafts, reviews exceptions (high loss-of-pay, mid-month joiners), finalizes (which locks the month), and marks paid. Employees open payslips themselves instead of emailing HR.
* **Attendance compliance.** The late-marks report gives managers per-employee counts and minutes against each employee's own shift and grace period; HR can export CSV for a disciplinary or policy review.
* **Leave administration.** The database prevents double-booked leave, leave over days already worked, and quota overruns, so HR does not have to catch them by eye.
* **Audit and dispute resolution.** "What was my basic pay in August?" is answered from the effective-dated salary history; "who changed this?" from the audit log, which records the application user, not just the database login.
* **Statutory changes.** A new Budget is a few `INSERT`s into `statutory_config` and `tax_slab`; no code is redeployed.

## 5. Scaling to a larger firm

These are design projections based on the structure of the system; **only the 783,000-row measurement above was actually run.**

| Pressure at ~10,000-50,000 employees | Approach |
|---|---|
| Attendance grows by roughly 250 rows per employee per year (millions of rows per year) | Range-partition `attendance` by month (the date-range indexes and the lock-on-finalize rule already align with months); archive old partitions. Partitioning would change the physical layout, not the logical Phase 1 model. |
| Monthly payroll run is one long transaction | Run per department/legal entity in separate transactions, or queue per-employee jobs; the all-or-nothing guarantee then applies per batch. `fn_generate_payroll(month, emp_id)` already supports per-employee runs. |
| Many concurrent web users | Connection pooling (PgBouncer in transaction mode is compatible because identity is `SET LOCAL`), read replicas for reports, caching of the dashboard queries. |
| Bulk punch data from biometric devices | Load into a staging table and `INSERT ... SELECT` with the same validation, or `COPY` with triggers enabled for correctness. |
| Several companies / countries | Add a `company_id` to the core tables and extend the RLS policies with it; make holidays and statutory tables per jurisdiction. |
| Identity | Replace the local password check with SSO (OIDC) and map identity providers to the same two database roles. |
| Reporting load | Materialized views for monthly summaries refreshed after finalization (finalized months never change, so they are cache-safe). |

## 6. Limitations

Listed in the README: public demo passwords, plain HTTP, `app.user_id` trust model (safe only because the app runs fixed parameterized queries), no half-day leave, single weekly-off pattern, new tax regime only, statutory numbers to be verified by a payroll professional.

## 7. What is original

* Business rules, including month locking, are enforced in the database; the UI is a thin layer.
* Tax parameters are data, with marginal relief implemented.
* The ER diagram is generated from the catalog and cardinalities are derived from constraints.
* Verification uses an independent oracle and a benchmark that reported its own disappointing results and led to a real query fix.
