# Phase 4 - Test Report

Run: 2026-11-25 18:27  |  Database: fresh `payroll_test` built by `scripts/setup_db.sh`  |  PostgreSQL + Flask test client

**Result: 146 / 146 passed.**

| Category | Tests | Passed |
|---|---:|---:|
| boundary | 17 | 17 |
| invalid | 55 | 55 |
| security | 43 | 43 |
| transaction | 4 | 4 |
| valid | 27 | 27 |

Every row below is the *observed* outcome of a real execution. Probing tests ran inside a transaction that was rolled back, so they did not change the data; the few tests that commit (T03, T04, A23-A34) run last.

| ID | Category | Test | Input | Expected | Actual | Result |
|---|---|---|---|---|---|---|
| D01 | valid | All 14 tables exist and every one has a primary key | inspect catalog | 14 tables, 14 primary keys | 14 tables, 14 primary keys | **PASS** |
| D02 | valid | Sample data covers >= 10 employees and 3 months of attendance | count distinct employees / months in attendance | >= 10 employees, 3 months | 13 employees, 3 months, 750 rows | **PASS** |
| S01 | valid | Insert a valid employee | EMP090 with valid fields | accepted | accepted | **PASS** |
| S02 | invalid | Duplicate employee code | EMP001 again | unique violation uq_employee_code | rejected [23505] uq_employee_code - duplicate key value violates unique constraint "uq_employee_code" | **PASS** |
| S03 | invalid | Duplicate e-mail | existing meera.iyer@acmetech.example | unique violation uq_employee_email | rejected [23505] uq_employee_email - duplicate key value violates unique constraint "uq_employee_email" | **PASS** |
| S04 | invalid | Malformed employee code | code 'ABC1' | check violation ck_emp_code | rejected [23514] ck_emp_code - new row for relation "employee" violates check constraint "ck_emp_code" | **PASS** |
| S05 | invalid | Employee is their own manager | UPDATE manager_id = emp_id | check violation ck_emp_not_own_manager | rejected [23514] ck_emp_not_own_manager - new row for relation "employee" violates check constraint "ck_emp_not_own_manager" | **PASS** |
| S06 | invalid | Exit date before hire date | exit 2020-01-01 for EMP003 (hired 2020-02-03) | check violation ck_emp_exit | rejected [23514] ck_emp_exit - new row for relation "employee" violates check constraint "ck_emp_exit" | **PASS** |
| S07 | invalid | Inactive employee without exit date | status INACTIVE, exit NULL | check violation ck_emp_inactive_has_exit | rejected [23514] ck_emp_inactive_has_exit - new row for relation "employee" violates check constraint "ck_emp_inactive_has_exit" | **PASS** |
| S08 | invalid | Negative basic salary | basic_pay = -5000 | check violation ck_salary_basic | rejected [23514] ck_salary_basic - new row for relation "salary" violates check constraint "ck_salary_basic" | **PASS** |
| S09 | boundary | Zero basic salary | basic_pay = 0 | check violation ck_salary_basic | rejected [23514] ck_salary_basic - new row for relation "salary" violates check constraint "ck_salary_basic" | **PASS** |
| S10 | boundary | Smallest positive basic salary | basic_pay = 0.01 | accepted | accepted | **PASS** |
| S11 | invalid | Negative HRA | hra = -1 | check violation ck_salary_hra | rejected [23514] ck_salary_hra - new row for relation "salary" violates check constraint "ck_salary_hra" | **PASS** |
| S12 | invalid | Overlapping salary period | new open structure from 2026-09-15 for EMP005 | rejected by trigger (overlaps existing structure) | rejected [P0001] Salary period starting 2026-09-15 overlaps existing structure #6 (2023-01-09 to open) | **PASS** |
| S13 | invalid | Edit a salary structure already used by payroll | UPDATE basic_pay of a paid structure | rejected by trigger | rejected [P0001] Salary structure #1 is already used by payroll; add a revision instead of editing it | **PASS** |
| S14 | invalid | Delete a salary structure used by payroll | DELETE referenced structure | rejected by trigger | rejected [P0001] Salary structure #1 is referenced by payroll and cannot be deleted | **PASS** |
| S15 | valid | Record attendance on a normal working day | EMP004, 2026-11-17, PRESENT 09:20-18:30 | accepted | accepted | **PASS** |
| S16 | invalid | Duplicate attendance entry (same employee + date) | EMP004 on 2026-11-17 twice | unique violation uq_attendance_emp_date | rejected [23505] uq_attendance_emp_date - duplicate key value violates unique constraint "uq_attendance_emp_date" | **PASS** |
| S17 | invalid | Check-out before check-in | in 18:00, out 09:00 | check violation ck_att_order | rejected [23514] ck_att_order - new row for relation "attendance" violates check constraint "ck_att_order" | **PASS** |
| S18 | boundary | Check-out equal to check-in | in 09:00, out 09:00 | check violation ck_att_order | rejected [23514] ck_att_order - new row for relation "attendance" violates check constraint "ck_att_order" | **PASS** |
| S19 | invalid | PRESENT without a check-in time | status PRESENT, no times | check violation ck_att_times | rejected [23514] ck_att_times - new row for relation "attendance" violates check constraint "ck_att_times" | **PASS** |
| S20 | invalid | ABSENT with a check-in time | status ABSENT, in 09:00 | check violation ck_att_times | rejected [23514] ck_att_times - new row for relation "attendance" violates check constraint "ck_att_times" | **PASS** |
| S21 | invalid | Unknown attendance status | status 'LATE' | check violation ck_att_status | rejected [23514] ck_att_status - new row for relation "attendance" violates check constraint "ck_att_status" | **PASS** |
| S22 | invalid | Attendance for a non-existent employee | emp_id 9999 | foreign-key violation | rejected [23503] fk_attendance_emp - insert or update on table "attendance" violates foreign key constraint "fk_attendance_emp" | **PASS** |
| S23 | invalid | Attendance on a Saturday | EMP004, 2026-11-14 | rejected by trigger (weekend) | rejected [P0001] Attendance cannot be recorded on a weekend (2026-11-14) | **PASS** |
| S24 | invalid | Attendance on a public holiday | EMP004, 2026-11-09 (Diwali) | rejected by trigger (holiday) | rejected [P0001] Attendance cannot be recorded on a public holiday (2026-11-09 - Diwali (Govardhan Puja)) | **PASS** |
| S25 | invalid | Attendance in the future | EMP004, 2026-12-02 | rejected by trigger (future date) | rejected [P0001] Attendance cannot be recorded for a future date (2026-12-02) | **PASS** |
| S26 | boundary | Attendance the day BEFORE the hire date | EMP012 hired 2026-08-17, entry 2026-08-14 | rejected by trigger | rejected [P0001] Attendance date 2026-08-14 is before the hire date 2026-08-17 of EMP012 | **PASS** |
| S27 | boundary | Attendance the day AFTER the exit date | EMP013 exit 2026-09-30, entry 2026-10-01 | rejected by trigger | rejected [P0001] Attendance date 2026-10-01 is after the exit date 2026-09-30 of EMP013 | **PASS** |
| S28 | invalid | Mark PRESENT on a day of approved leave | EMP008 on leave 2026-10-26..30, entry 2026-10-27 | rejected by trigger | rejected [P0001] EMP008 is on approved leave on 2026-10-27 and cannot be marked present | **PASS** |
| S29 | invalid | Delete attendance in a finalized payroll month | DELETE EMP001 attendance, Oct 2026 | rejected by trigger (payroll locked) | rejected [P0001] Attendance for 2026-10-01 cannot be deleted: payroll for that month is already finalized | **PASS** |
| S30 | invalid | Edit attendance in a finalized payroll month | UPDATE status to ABSENT in Sep 2026 | rejected by trigger (payroll locked) | rejected [P0001] Attendance for 2026-09-01 cannot change: payroll for that month is already finalized | **PASS** |
| L01 | valid | Pending leave request | EMP004 CL 2026-11-17..18 | accepted | accepted | **PASS** |
| L02 | invalid | Leave ends before it starts | 2026-11-18 .. 2026-11-17 | check violation ck_leave_dates | rejected [23514] ck_leave_dates - Leave end date (2026-11-17) cannot be before its start date (2026-11-18) | **PASS** |
| L03 | boundary | Leave of exactly 90 days (limit) is allowed | LWP 2026-11-02 .. 2027-01-31 (90 days apart) | accepted | accepted | **PASS** |
| L04 | boundary | Leave of 91 days exceeds the limit | LWP 2026-11-02 .. 2027-02-01 | check violation ck_leave_length | rejected [23514] ck_leave_length - new row for relation "leave_request" violates check constraint "ck_leave_length" | **PASS** |
| L05 | invalid | Overlapping approved leave | EMP003 already approved 24-26 Aug; new approved 25-27 Aug | rejected by trigger (overlap) | rejected [P0001] Leave 2026-08-25 to 2026-08-27 overlaps approved leave #14 (2026-08-24 to 2026-08-26) | **PASS** |
| L06 | boundary | Leave overlapping by exactly ONE day | EMP008 approved to 30 Oct; new 30 Oct..2 Nov | rejected by trigger (overlap) | rejected [P0001] Leave 2026-10-30 to 2026-11-02 overlaps approved leave #15 (2026-10-26 to 2026-10-30) | **PASS** |
| L07 | boundary | Leave starting the day AFTER an approved leave ends | EMP008 approved to 30 Oct; new 31 Oct..2 Nov | accepted (adjacent, not overlapping) | accepted | **PASS** |
| L08 | invalid | Employee approves their own leave | EMP001 leave decided by EMP001 | rejected by trigger | rejected [P0001] Employees cannot approve their own leave | **PASS** |
| L09 | invalid | Leave decided by someone who is not an HR admin | decider EMP003 (EMPLOYEE role) | rejected by trigger | rejected [P0001] Leave can only be decided by an active HR_ADMIN (employee id 3) | **PASS** |
| L10 | invalid | Approve leave on a day the employee already worked | EMP003 CL on a recorded PRESENT day | rejected by trigger | rejected [P0001] Cannot approve leave 2026-10-01 to 2026-10-01: attendance (present) is already recorded in that range | **PASS** |
| L11 | boundary | Sick-leave quota: request that lands exactly on the limit | EMP007 used 3 of 10 SL; request 7 working days (16-24 Nov) | accepted (3 + 7 = 10) | accepted | **PASS** |
| L12 | boundary | Sick-leave quota: one day over the limit | EMP007 used 3 of 10 SL; request 8 working days (16-25 Nov) | rejected by trigger (quota) | rejected [P0001] Sick Leave quota exceeded: 3 days already used + 8 requested > 10.0 allowed for 2026 | **PASS** |
| L13 | invalid | Leave before the hire date | EMP012 hired 2026-08-17, leave 2026-08-10 | rejected by trigger | rejected [P0001] Leave cannot start (2026-08-10) before the hire date (2026-08-17) | **PASS** |
| L14 | invalid | Rejected leave without a decision maker | status REJECTED, decided_by NULL | check violation ck_leave_decided | rejected [23514] ck_leave_decided - new row for relation "leave_request" violates check constraint "ck_leave_decided" | **PASS** |
| L15 | invalid | Cancel an approved leave whose month is already paid | EMP003 EL 24-26 Aug -> CANCELLED | rejected by trigger (payroll locked) | rejected [P0001] Approved leave touches Aug 2026 whose payroll is already finalized; it can no longer change | **PASS** |
| L16 | invalid | Delete an approved leave | DELETE approved leave | rejected by trigger | rejected [P0001] An approved leave cannot be deleted; cancel it instead | **PASS** |
| P01 | valid | Every stored payslip equals an independent Python recomputation from raw data | recompute 38 payslips (days, earnings, PF, tax, net) outside SQL | 0 mismatches | 38 payslips checked, 0 mismatches | **PASS** |
| P02 | boundary | Annual tax: zero income | taxable income 0 | 0 | fn_annual_tax(0) = 0.00; oracle 0.00 | **PASS** |
| P03 | boundary | Annual tax: top of the 0% slab | taxable income 400000 | 0 | fn_annual_tax(400000) = 0.00; oracle 0.00 | **PASS** |
| P04 | boundary | Annual tax: exactly the rebate limit (12 L) | taxable income 1200000 | 0 (87A rebate) | fn_annual_tax(1200000) = 0.00; oracle 0.00 | **PASS** |
| P05 | boundary | Annual tax: Rs 1 above the rebate limit - marginal relief | taxable income 1200001 | tax capped at the excess + cess | fn_annual_tax(1200001) = 1.04; oracle 1.04 | **PASS** |
| P06 | boundary | Annual tax: inside the marginal-relief band | taxable income 1260000 | 62,400.00 | fn_annual_tax(1260000) = 62400.00; oracle 62400.00 | **PASS** |
| P07 | boundary | Annual tax: end of the relief band (12.75 L) | taxable income 1275000 | slab tax 71,250 x 1.04 | fn_annual_tax(1275000) = 74100.00; oracle 74100.00 | **PASS** |
| P08 | valid | Annual tax: 25 L (top slab) | taxable income 2500000 | see oracle | fn_annual_tax(2500000) = 343200.00; oracle 343200.00 | **PASS** |
| P09 | invalid | Annual tax with negative taxable income | -1 | rejected with a clear error | rejected [22023] Taxable income must be zero or positive (got -1) | **PASS** |
| P10 | invalid | Annual tax for a fiscal year with no configuration | FY 2031-32 | rejected with a clear error | rejected [22023] No statutory configuration for fiscal year 2031-32 | **PASS** |
| P11 | valid | Monthly TDS on a Rs 1,60,000 gross structure | gross 160000, Oct 2026 | 14,646.67 | fn_monthly_tds = 14646.67 | **PASS** |
| P12 | valid | Employees under the rebate pay no tax | gross 100000 / month (12 L a year) | 0.00 | fn_monthly_tds = 0.00 | **PASS** |
| P13 | valid | Working days: Oct 2026 (22 weekdays - 2 holidays) | fn_working_days(2026-10-01, 2026-10-31) | 20 | 20 | **PASS** |
| P14 | valid | Mid-month joiner is pro-rated (EMP012 joined 17 Aug; Aug has 21 working days) | fn_calc_payroll(EMP012, Aug 2026) | employed 11 working days, basic earned = 20000 x payable / 21 | employed 11 of 21, basic earned 10476.19 | **PASS** |
| P15 | valid | Leaver gets no payroll after exit (EMP013 left 30 Sep) | fn_calc_payroll(EMP013, Oct 2026) | no rows | 0 rows | **PASS** |
| P16 | valid | Salary revision applies from its effective month (EMP004: 45,000 Aug -> 50,000 Sep) | basic_structure on the Aug and Sep slips | 45000 then 50000 | Aug 45000.00, Sep 50000.00 | **PASS** |
| P17 | valid | Cross-month leave counted in both months (EMP006: 28 Sep - 1 Oct) | paid leave days on Sep and Oct slips | Sep 3 days, Oct 1 day | Sep 3, Oct 1 | **PASS** |
| P18 | valid | Unpaid leave becomes loss-of-pay (EMP005: LWP 12-13 Oct) | lop_days on the Oct slip | >= 2 | lop_days 2.5 | **PASS** |
| P19 | invalid | Generate payroll for a future month | 2027-03-01 | rejected with a clear error | rejected [22007] Cannot generate payroll for a future month (Mar 2027) | **PASS** |
| P20 | valid | Re-running a finalized month changes nothing | fn_generate_payroll(Oct 2026) | 0 rows touched | 0 rows touched | **PASS** |
| P21 | invalid | Finalize a month with nothing in DRAFT | sp_finalize_payroll(Oct 2026) | rejected | rejected [P0002] No DRAFT payroll to finalize for Oct 2026 | **PASS** |
| P22 | invalid | Mark paid when nothing is FINALIZED | sp_mark_paid(Sep 2026) (already paid) | rejected | rejected [P0002] No FINALIZED payroll to pay for Sep 2026 | **PASS** |
| P23 | valid | Full lifecycle: generate -> regenerate -> finalize -> (edit/delete blocked) -> pay -> (revert blocked) | Nov 2026 payroll inside one rolled-back transaction | 12 rows; finalized/paid rows are immutable | generated 12, regenerated 12 (idempotent); finalized rows: edit/delete/un-pay = ['blocked', 'blocked', 'blocked']; 12 rows PAID | **PASS** |
| P24 | invalid | Deductions larger than earnings (negative net pay) | earned 100, PF 500 | check violation ck_payroll_net | rejected [23514] ck_payroll_net - new row for relation "payroll" violates check constraint "ck_payroll_net" | **PASS** |
| P25 | invalid | Payroll that points at ANOTHER employee's salary structure | emp 3 with emp 4's salary_id | foreign-key violation fk_payroll_salary (composite key) | rejected [23503] fk_payroll_salary - insert or update on table "payroll" violates foreign key constraint "fk_payroll_salary" | **PASS** |
| P26 | invalid | Pay month that is not the 1st | 2026-11-15 | check violation ck_payroll_month | rejected [23514] ck_payroll_month - new row for relation "payroll" violates check constraint "ck_payroll_month" | **PASS** |
| P27 | invalid | Second payslip for the same employee and month | EMP003 Oct 2026 again | unique violation uq_payroll_emp_month | rejected [23505] uq_payroll_emp_month - duplicate key value violates unique constraint "uq_payroll_emp_month" | **PASS** |
| P28 | invalid | Salary revision with negative basic pay | sp_revise_salary(EMP005, -1, ...) | rejected; old structure untouched | rejected [23514] Basic pay must be greater than zero (got -1) | **PASS** |
| P29 | invalid | Salary revision dated before the current structure began | EMP005 current from 2023-01-09, revise from 2022-01-01 | rejected | rejected [22007] New effective date 2022-01-01 must be after the current structure start (2023-01-09) | **PASS** |
| P30 | valid | Salary revision closes the old structure the day before the new one | EMP005 -> 40,000 from 2026-12-01 | old ends 2026-11-30, new is open | old row closed on 2026-11-30, new row open from 2026-12-01 at 40000.00 | **PASS** |
| R01 | security | Employee sees exactly one EMPLOYEE row - their own | EMPLOYEE (emp 3): SELECT count(*) FROM employee | 1 | 1 | **PASS** |
| R02 | security | Employee's attendance rows all belong to them | EMPLOYEE (emp 3): attendance rows of anybody else | 0 foreign rows | 0 foreign rows | **PASS** |
| R03 | security | Asking for another employee's payslip by id returns nothing | EMPLOYEE (emp 3): WHERE emp_id = 1 | 0 rows | 0 rows | **PASS** |
| R04 | security | Employee sees all of their own finalized/paid payslips | EMPLOYEE (emp 3): v_salary_slip | 3 (Aug, Sep, Oct) | 3 | **PASS** |
| R05 | security | A DRAFT payslip is invisible to the employee until HR finalizes it | generate a draft for emp 3, read as emp 3 | HR sees 1, employee sees 0 | DRAFT created; HR sees 1, the employee sees 0 | **PASS** |
| R06 | security | No identity set (app.user_id missing) means no rows at all | EMPLOYEE role, app.user_id never set | 0 rows | 0 rows | **PASS** |
| R07 | security | Monthly attendance report called by an employee returns only their row | EMPLOYEE (emp 3): rpt_monthly_attendance_summary(Oct) | 1 row | 1 rows | **PASS** |
| R08 | security | Employee cannot UPDATE salary (unauthorized write) | UPDATE salary SET basic_pay = 999999 WHERE emp_id = 3 | permission denied (42501) | rejected [42501] permission denied for table salary | **PASS** |
| R09 | security | Employee cannot INSERT attendance | INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (3,'2026-11-17','PRE... | permission denied (42501) | rejected [42501] permission denied for table attendance | **PASS** |
| R10 | security | Employee cannot DELETE payroll | DELETE FROM payroll WHERE emp_id = 3 | permission denied (42501) | rejected [42501] permission denied for table payroll | **PASS** |
| R11 | security | Employee cannot approve their own leave | UPDATE leave_request SET status='APPROVED' WHERE emp_id = 3 | permission denied (42501) | rejected [42501] permission denied for table leave_request | **PASS** |
| R12 | security | Employee cannot run payroll functions | SELECT fn_generate_payroll('2026-11-01') | permission denied (42501) | rejected [42501] permission denied for function fn_generate_payroll | **PASS** |
| R13 | security | Employee cannot read login accounts | SELECT * FROM user_account | permission denied (42501) | rejected [42501] permission denied for table user_account | **PASS** |
| R14 | security | Employee cannot read the audit log | SELECT * FROM audit_log | permission denied (42501) | rejected [42501] permission denied for table audit_log | **PASS** |
| R15 | security | HR cannot read password hashes | SELECT password_hash FROM user_account | permission denied (42501) | rejected [42501] permission denied for table user_account | **PASS** |
| R16 | security | HR cannot erase the audit trail | DELETE FROM audit_log | permission denied (42501) | rejected [42501] permission denied for table audit_log | **PASS** |
| R17 | security | HR cannot forge an audit entry | INSERT INTO audit_log (table_name, record_id, action, changed_by) VALUES ('x','1','INSE... | permission denied (42501) | rejected [42501] permission denied for table audit_log | **PASS** |
| R18 | security | HR cannot alter the audit trail | UPDATE audit_log SET changed_by = 'nobody' | permission denied (42501) | rejected [42501] permission denied for table audit_log | **PASS** |
| R19 | security | The bare application login has no table access | SELECT * FROM employee | permission denied (42501) | rejected [42501] permission denied for table employee | **PASS** |
| R20 | security | The application login cannot become the table owner | SET ROLE payroll_owner | permission denied (42501) | rejected [42501] permission denied to set role "payroll_owner" | **PASS** |
| R21 | security | The application login cannot become a superuser | SET ROLE postgres | permission denied (42501) | rejected [42501] permission denied to set role "postgres" | **PASS** |
| R22 | security | HR sees every employee | HR_ADMIN: SELECT count(*) FROM employee | 13 | 13 | **PASS** |
| R23 | valid | HR can record attendance (full access) | HR_ADMIN inserts EMP004 on 2026-11-17 | accepted | accepted | **PASS** |
| R24 | valid | HR can create a login with a bcrypt-hashed password | fn_create_user via HR | accepted; hash starts with $2 | accepted | **PASS** |
| R25 | invalid | Password shorter than 8 characters is refused | fn_create_user(..., 'abc') | rejected | rejected [22023] Password must be at least 8 characters | **PASS** |
| R26 | invalid | Invalid role value on a login | role 'ROOT' | check violation ck_user_account_role | rejected [23514] ck_user_account_role - new row for relation "user_account" violates check constraint "ck_user_account_role" | **PASS** |
| R27 | security | Stored passwords are bcrypt hashes, never plain text | inspect user_account.password_hash as owner | all start with $2 | 0 rows are not bcrypt | **PASS** |
| R28 | security | Login function: correct password | fn_login('priya.sharma','Welcome@123') | 1 row, role EMPLOYEE | {'emp_id': 3, 'role': 'EMPLOYEE', 'full_name': 'Priya Sharma'} | **PASS** |
| R29 | security | Login function: wrong password | fn_login('priya.sharma','x') | 0 rows | 0 rows | **PASS** |
| R30 | security | Login function: SQL-injection style username | ' OR '1'='1 | 0 rows | 0 rows | **PASS** |
| T01 | transaction | Payroll run is all-or-nothing: one employee without a salary aborts the whole month | fn_generate_payroll(Nov 2026) with a 13th employee lacking a salary structure | error, then 0 rows written | error: 'Employee EMP095 has no salary structure for Nov 2026'; after ROLLBACK: 0 Nov payslips, 0 temp employees remain | **PASS** |
| T02 | transaction | Failed salary revision rolls back the half-finished change | close old row, then insert basic_pay = -10 | old structure is open again after ROLLBACK | insert failed on ck_salary_basic; after ROLLBACK old structure effective_to = None | **PASS** |
| T03 | transaction | COMMIT makes a salary revision durable and the audit trail records WHO did it | HR (emp 1) revises EMP005 through the app layer | new session sees 41,000; audit_log names app user 1 | COMMIT visible to a new session (basic 41000.00); audit row: INSERT by app user #1 via payroll_app | **PASS** |
| T04 | transaction | Creating an employee is atomic: employee + salary + login, the 3rd step fails | app-layer transaction, password 'short' | nothing is saved (no orphan employee or salary) | step 3 failed ('Password must be at least 8 characters'); employee rows left: 0, orphan salary rows: 0 | **PASS** |
| A01 | valid | HR login with correct credentials | meera.iyer / Admin@123 | 302 to the home page | 302 -> / | **PASS** |
| A02 | valid | Employee login with correct credentials | priya.sharma / Welcome@123 | 302 to the home page | 302 | **PASS** |
| A03 | invalid | Wrong password | priya.sharma / wrong | 401, no session | 401 | **PASS** |
| A04 | invalid | Unknown user | nobody.here / x | 401, no session | 401 | **PASS** |
| A05 | invalid | SQL-injection in the username field | ' OR '1'='1' -- / x | 401, no session | 401 | **PASS** |
| A06 | security | Unauthenticated user is sent to the login page | GET /hr/ without a session | 302 to /login | 302 -> /login?next=/hr/ | **PASS** |
| A07 | security | Open-redirect attempt after login is ignored | next=//evil.example | redirects to /, not the external host | -> / | **PASS** |
| A08 | security | POST without a CSRF token is refused | POST /hr/attendance with no token | 400 | 400 | **PASS** |
| A09 | security | Employee requests HR page /hr/ | GET /hr/ as priya.sharma | 403 Access denied | 403 | **PASS** |
| A10 | security | Employee requests HR page /hr/employees | GET /hr/employees as priya.sharma | 403 Access denied | 403 | **PASS** |
| A11 | security | Employee requests HR page /hr/employees/new | GET /hr/employees/new as priya.sharma | 403 Access denied | 403 | **PASS** |
| A12 | security | Employee requests HR page /hr/payroll | GET /hr/payroll as priya.sharma | 403 Access denied | 403 | **PASS** |
| A13 | security | Employee requests HR page /hr/reports/attendance | GET /hr/reports/attendance as priya.sharma | 403 Access denied | 403 | **PASS** |
| A14 | security | Employee requests HR page /hr/audit | GET /hr/audit as priya.sharma | 403 Access denied | 403 | **PASS** |
| A15 | security | Employee requests HR page /hr/slip/1 | GET /hr/slip/1 as priya.sharma | 403 Access denied | 403 | **PASS** |
| A16 | security | Employee tries to WRITE through an HR endpoint | POST /hr/attendance as employee (valid CSRF) | 403 | 403 | **PASS** |
| A17 | security | Employee tries to run payroll | POST /hr/payroll/run as employee | 403 | 403 | **PASS** |
| A18 | security | Employee opens ANOTHER employee's payslip by changing the id in the URL | GET /me/payslips/1 as priya (emp 3) | 404 | 404 | **PASS** |
| A19 | valid | Employee opens their OWN payslip | GET /me/payslips/3 | 200 and shows the net pay | 200 | **PASS** |
| A20 | security | HR has no employee self-service pages | GET /me/ as HR | 403 | 403 | **PASS** |
| A21 | security | Employee CSV export contains only their own payslips | GET /me/payslips?format=csv | 3 data rows, no other employee | 3 data rows | **PASS** |
| A22 | security | Security headers present | GET /login | nosniff, DENY framing, no-store | {'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY', 'Cache-Control': 'no-store'} | **PASS** |
| A23 | invalid | HR adds an employee with NEGATIVE basic pay | basic_pay = -100 | friendly error; nothing saved | message shown; employees named EMP098 afterwards: 0 | **PASS** |
| A24 | valid | HR adds an employee with valid data | EMP098 Neha Bose, basic 52,000 | created with salary and login | salary rows 1, login rows 1 | **PASS** |
| A25 | invalid | HR adds an employee with a duplicate e-mail | same e-mail as EMP098 | friendly error; nothing saved | message shown | **PASS** |
| A26 | valid | New employee can sign in; then HR deactivates them and sign-in stops working | login, deactivate, login again | 302 then 401 | 302 then 401 | **PASS** |
| A27 | valid | HR records attendance | EMP004 on 2026-11-18 | 'Attendance recorded' | recorded | **PASS** |
| A28 | invalid | HR records the SAME attendance twice (duplicate entry) | EMP004 on 2026-11-18 again | friendly 'duplicate' error | duplicate message shown | **PASS** |
| A29 | invalid | HR records attendance on a weekend | 2026-11-14 | friendly weekend error | weekend message shown | **PASS** |
| A30 | invalid | Present with no check-in time through the UI | status PRESENT, empty time | friendly error | message shown | **PASS** |
| A31 | invalid | HR approves two overlapping leave requests: the second is refused | EMP005: 23-24 Nov approved, then 24-25 Nov | second approval rejected | first approved; second refused: 'overlaps approved leave' | **PASS** |
| A32 | valid | Payroll page: generate drafts for a new month; finalized month is untouched | POST generate for 2026-11 and 2026-10 | Nov created, Oct 0 rows | Nov drafts generated; re-generating finalized Oct touched 0 rows | **PASS** |
| A33 | invalid | Payroll run for a future month | month 2027-06 | friendly error and 'rolled back' | message shown | **PASS** |
| A34 | security | Repeated failed logins are throttled | 7 wrong passwords for one username | 401 x5 then 429 | status codes: [401, 401, 401, 401, 401, 429, 429] | **PASS** |
