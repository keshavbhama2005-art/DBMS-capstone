-- =====================================================================
-- 08_transaction_demo.sql  --  PHASE 4: COMMIT / ROLLBACK demonstration
-- NOT part of setup. Run it by hand (psql) or via scripts/make_traces.sh, which
-- captures the output into docs/output_traces/07_transaction_demo.txt.
--
-- The web app does exactly this for every salary / payroll action
-- (app/db.py: BEGIN ... COMMIT, or ROLLBACK on any exception).
-- Run as the application login; the demo steps into the HR role like the app does.
-- =====================================================================
\set ON_ERROR_STOP off
\pset pager off

\echo
\echo '=== 1. COMMIT: a valid salary revision is saved as one unit ======================'
BEGIN;
SET LOCAL ROLE hr_admin;
SELECT set_config('app.user_id', '1', true);                         -- who is acting (audit trail)
SELECT salary_id, basic_pay, effective_from, effective_to FROM salary
 WHERE emp_id = (SELECT emp_id FROM employee WHERE emp_code = 'EMP007') ORDER BY effective_from;
DO $$ DECLARE e int; BEGIN SELECT emp_id INTO e FROM employee WHERE emp_code = 'EMP007';
      CALL sp_revise_salary(e, 35000, 14000, 8000, DATE '2026-12-01'); END $$;
SELECT salary_id, basic_pay, effective_from, effective_to FROM salary
 WHERE emp_id = (SELECT emp_id FROM employee WHERE emp_code = 'EMP007') ORDER BY effective_from;
COMMIT;
\echo '-- after COMMIT, a brand-new transaction still sees the change:'
BEGIN; SET LOCAL ROLE hr_admin;
SELECT count(*) AS structures_for_emp007 FROM salary WHERE emp_id = (SELECT emp_id FROM employee WHERE emp_code = 'EMP007');
COMMIT;

\echo
\echo '=== 2. ROLLBACK: the second step fails, so the first step is undone ================'
BEGIN;
SET LOCAL ROLE hr_admin;
UPDATE salary SET effective_to = DATE '2026-12-31'
 WHERE emp_id = (SELECT emp_id FROM employee WHERE emp_code = 'EMP007') AND effective_to IS NULL;      -- step 1 (valid)
INSERT INTO salary (emp_id, basic_pay, effective_from)
 VALUES ((SELECT emp_id FROM employee WHERE emp_code = 'EMP007'), -500, DATE '2027-01-01');            -- step 2 (negative salary)
ROLLBACK;
\echo '-- the open structure is still open (effective_to IS NULL):'
BEGIN; SET LOCAL ROLE hr_admin;
SELECT basic_pay, effective_from, effective_to FROM salary
 WHERE emp_id = (SELECT emp_id FROM employee WHERE emp_code = 'EMP007') ORDER BY effective_from;
COMMIT;

\echo
\echo '=== 3. ROLLBACK: an all-employee payroll run is all-or-nothing ===================='
BEGIN;
SET LOCAL ROLE hr_admin;
SELECT fn_generate_payroll(DATE '2026-11-01') AS drafts_generated;
SELECT count(*) AS nov_rows_inside_transaction FROM payroll WHERE pay_month = DATE '2026-11-01';
CALL sp_mark_paid(DATE '2026-11-01');                                  -- refused: nothing is FINALIZED yet
ROLLBACK;
BEGIN; SET LOCAL ROLE hr_admin;
SELECT count(*) AS nov_rows_after_rollback FROM payroll WHERE pay_month = DATE '2026-11-01';
COMMIT;

\echo
\echo '=== 4. Audit trail shows who made the committed change ============================'
BEGIN; SET LOCAL ROLE hr_admin;
SELECT table_name, action, changed_by, app_user_id, changed_at::timestamp(0)
  FROM audit_log ORDER BY audit_id DESC LIMIT 3;
COMMIT;
