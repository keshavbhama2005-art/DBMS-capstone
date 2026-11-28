-- =====================================================================
-- 07_security.sql  --  PHASE 4: role-based access control
--
--   hr_admin       full access to every business table (never to password hashes,
--                  never able to edit or delete the audit log)
--   employee_role  READ-ONLY, and only the signed-in employee's OWN rows
--                  (PostgreSQL Row-Level Security); draft payroll is invisible
--   payroll_app    the single login the application uses. It owns no privileges
--                  itself: after authentication the app does   SET LOCAL ROLE <group>
--                  and   set_config('app.user_id', <emp_id>, true)   inside each transaction.
--
-- The rules live in the database, not in the web layer: even a bug in the UI
-- cannot let an employee read a colleague's salary.
-- =====================================================================

SET client_min_messages = error;   -- silence harmless pgcrypto GRANT notices

-- who is the signed-in app user? (NULL when unset  =>  employee policies match nothing)
CREATE OR REPLACE FUNCTION fn_app_user() RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT NULLIF(current_setting('app.user_id', true), '')::integer
$$;

-- ---------------------------------------------------- account management
-- Password hashes are never readable by anybody but fn_login; HR manages accounts
-- through these two functions.
CREATE OR REPLACE FUNCTION fn_create_user(p_emp_id integer, p_username text, p_password text, p_role text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF length(COALESCE(p_password, '')) < 8 THEN
        RAISE EXCEPTION 'Password must be at least 8 characters' USING ERRCODE = '22023';
    END IF;
    INSERT INTO user_account (emp_id, username, password_hash, role)
    VALUES (p_emp_id, lower(p_username), crypt(p_password, gen_salt('bf', 8)), p_role);
END $$;

CREATE OR REPLACE FUNCTION fn_set_password(p_emp_id integer, p_password text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF length(COALESCE(p_password, '')) < 8 THEN
        RAISE EXCEPTION 'Password must be at least 8 characters' USING ERRCODE = '22023';
    END IF;
    UPDATE user_account SET password_hash = crypt(p_password, gen_salt('bf', 8)) WHERE emp_id = p_emp_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'No login account for employee %', p_emp_id USING ERRCODE = 'P0002'; END IF;
END $$;

-- ----------------------------------------------------------- base lock-down
REVOKE ALL ON ALL TABLES    IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
REVOKE EXECUTE ON ALL PROCEDURES IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO hr_admin, employee_role, payroll_app;

-- ------------------------------------------------------------------ HR_ADMIN
GRANT SELECT, INSERT, UPDATE, DELETE ON
      employee, attendance, leave_request, salary, payroll,
      department, designation, shift, holiday, leave_type, statutory_config, tax_slab
   TO hr_admin;
GRANT SELECT (emp_id, username, role, is_active, last_login),
      INSERT (emp_id, username, role, is_active),
      UPDATE (username, role, is_active)
   ON user_account TO hr_admin;
GRANT SELECT ON audit_log TO hr_admin;                       -- read-only: cannot forge or erase history
GRANT SELECT ON v_salary_slip TO hr_admin;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO hr_admin;
GRANT EXECUTE ON ALL FUNCTIONS  IN SCHEMA public TO hr_admin;
GRANT EXECUTE ON ALL PROCEDURES IN SCHEMA public TO hr_admin;
-- hr_admin must not be able to impersonate through the login function or read raw hashes
REVOKE EXECUTE ON FUNCTION fn_login(text, text) FROM hr_admin;

-- ------------------------------------------------------------- EMPLOYEE_ROLE
GRANT SELECT ON employee, attendance, leave_request, salary, payroll TO employee_role;
GRANT SELECT ON department, designation, shift, holiday, leave_type TO employee_role;
GRANT SELECT ON v_salary_slip TO employee_role;
GRANT EXECUTE ON FUNCTION fn_app_user(), fn_working_days(date, date), fn_fiscal_year(date),
                          rpt_monthly_attendance_summary(date),
                          rpt_late_marks(date, date), rpt_late_marks_summary(date, date)
   TO employee_role;

-- --------------------------------------------------------------- payroll_app
GRANT EXECUTE ON FUNCTION fn_login(text, text) TO payroll_app;

-- ------------------------------------------------------- row-level security
ALTER TABLE employee      ENABLE ROW LEVEL SECURITY;
ALTER TABLE attendance    ENABLE ROW LEVEL SECURITY;
ALTER TABLE leave_request ENABLE ROW LEVEL SECURITY;
ALTER TABLE salary        ENABLE ROW LEVEL SECURITY;
ALTER TABLE payroll       ENABLE ROW LEVEL SECURITY;

CREATE POLICY hr_all ON employee      FOR ALL TO hr_admin USING (true) WITH CHECK (true);
CREATE POLICY hr_all ON attendance    FOR ALL TO hr_admin USING (true) WITH CHECK (true);
CREATE POLICY hr_all ON leave_request FOR ALL TO hr_admin USING (true) WITH CHECK (true);
CREATE POLICY hr_all ON salary        FOR ALL TO hr_admin USING (true) WITH CHECK (true);
CREATE POLICY hr_all ON payroll       FOR ALL TO hr_admin USING (true) WITH CHECK (true);

CREATE POLICY own_row ON employee      FOR SELECT TO employee_role USING (emp_id = fn_app_user());
CREATE POLICY own_row ON attendance    FOR SELECT TO employee_role USING (emp_id = fn_app_user());
CREATE POLICY own_row ON leave_request FOR SELECT TO employee_role USING (emp_id = fn_app_user());
CREATE POLICY own_row ON salary        FOR SELECT TO employee_role USING (emp_id = fn_app_user());
-- an employee sees a payslip only once HR has finalized it, never a draft
CREATE POLICY own_row ON payroll       FOR SELECT TO employee_role
       USING (emp_id = fn_app_user() AND status IN ('FINALIZED', 'PAID'));
RESET client_min_messages;
