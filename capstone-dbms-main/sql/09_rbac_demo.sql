-- =====================================================================
-- 09_rbac_demo.sql  --  PHASE 4: access-control demonstration (output -> 06_rbac_demo.txt)
-- Run as the application login `payroll_app`, exactly as the web app does.
-- =====================================================================
\set ON_ERROR_STOP off
\pset pager off

\echo '=== The bare application login holds no table privileges'
SELECT count(*) FROM employee;

\echo
\echo '=== EMPLOYEE (Priya Sharma, emp 3): sees only her own rows'
BEGIN; SET LOCAL ROLE employee_role; SELECT set_config('app.user_id', '3', true);
SELECT emp_code, first_name, last_name FROM employee;
SELECT count(*) AS attendance_rows, count(DISTINCT emp_id) AS distinct_employees FROM attendance;
SELECT emp_code, pay_period, net_pay, status FROM v_salary_slip ORDER BY pay_month;
\echo '-- asking for a colleague by id returns nothing:'
SELECT count(*) AS rows_for_emp_1 FROM payroll WHERE emp_id = 1;
\echo '-- read-only: every write is refused'
UPDATE salary SET basic_pay = 999999 WHERE emp_id = 3;
ROLLBACK;
BEGIN; SET LOCAL ROLE employee_role; SELECT set_config('app.user_id', '3', true);
INSERT INTO attendance (emp_id, att_date, status, check_in) VALUES (3, '2026-11-17', 'PRESENT', '09:00');
ROLLBACK;
BEGIN; SET LOCAL ROLE employee_role; SELECT set_config('app.user_id', '3', true);
SELECT fn_generate_payroll(DATE '2026-11-01');
ROLLBACK;
BEGIN; SET LOCAL ROLE employee_role; SELECT set_config('app.user_id', '3', true);
SELECT * FROM audit_log;
ROLLBACK;

\echo
\echo '=== HR_ADMIN (Meera Iyer, emp 1): full access'
BEGIN; SET LOCAL ROLE hr_admin; SELECT set_config('app.user_id', '1', true);
SELECT count(*) AS employees_visible FROM employee;
SELECT count(*) AS payslips_visible FROM payroll;
\echo '-- but not the password hashes, and not the audit log:'
SELECT password_hash FROM user_account;
DELETE FROM audit_log;
ROLLBACK;

\echo
\echo '=== Login function (bcrypt check inside PostgreSQL)'
SELECT emp_id, role, full_name FROM fn_login('priya.sharma', 'Welcome@123');
SELECT count(*) AS rows_for_wrong_password FROM fn_login('priya.sharma', 'wrong');
SELECT count(*) AS rows_for_injection_attempt FROM fn_login($q$' OR '1'='1$q$, 'x');
