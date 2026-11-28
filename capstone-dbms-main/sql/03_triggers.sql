-- =====================================================================
-- 03_triggers.sql  --  PHASE 2: validation & integrity triggers
--
-- Declarative CHECK/UNIQUE/FK constraints (01_schema.sql) handle single-row and
-- key rules. Triggers handle rules that need OTHER rows:
--
--   trg_attendance_validate   working day only, inside employment, not on approved
--                             leave, not in a month whose payroll is locked
--   trg_leave_validate        no overlap with an APPROVED leave, no clash with recorded
--                             attendance, quota check, only a different HR_ADMIN may decide
--   trg_salary_validate       effective-dated periods may not overlap
--   trg_payroll_immutable     FINALIZED / PAID payroll is frozen (except FINALIZED -> PAID)
--   trg_audit                 append-only audit trail on sensitive tables
-- =====================================================================

-- ------------------------------------------------------------ helpers
-- Is there a locked (FINALIZED/PAID) payroll row for this employee and month?
CREATE OR REPLACE FUNCTION fn_payroll_locked(p_emp_id integer, p_date date) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT EXISTS (SELECT 1 FROM payroll
                    WHERE emp_id = p_emp_id
                      AND pay_month = date_trunc('month', p_date)::date
                      AND status IN ('FINALIZED', 'PAID'))
$$;

-- ----------------------------------------------------------- ATTENDANCE
CREATE OR REPLACE FUNCTION trg_attendance_validate() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE emp employee%ROWTYPE; hol varchar;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF fn_payroll_locked(OLD.emp_id, OLD.att_date) THEN
            RAISE EXCEPTION 'Attendance for % cannot be deleted: payroll for that month is already finalized', OLD.att_date
                  USING ERRCODE = 'P0001';
        END IF;
        RETURN OLD;
    END IF;

    SELECT * INTO emp FROM employee WHERE emp_id = NEW.emp_id;

    IF NEW.att_date > current_date THEN
        RAISE EXCEPTION 'Attendance cannot be recorded for a future date (%)', NEW.att_date
              USING ERRCODE = 'P0001';
    END IF;
    IF NEW.att_date < emp.hire_date THEN
        RAISE EXCEPTION 'Attendance date % is before the hire date % of %', NEW.att_date, emp.hire_date, emp.emp_code
              USING ERRCODE = 'P0001';
    END IF;
    IF emp.exit_date IS NOT NULL AND NEW.att_date > emp.exit_date THEN
        RAISE EXCEPTION 'Attendance date % is after the exit date % of %', NEW.att_date, emp.exit_date, emp.emp_code
              USING ERRCODE = 'P0001';
    END IF;
    IF EXTRACT(ISODOW FROM NEW.att_date) >= 6 THEN
        RAISE EXCEPTION 'Attendance cannot be recorded on a weekend (%)', NEW.att_date USING ERRCODE = 'P0001';
    END IF;
    SELECT holiday_name INTO hol FROM holiday WHERE holiday_date = NEW.att_date;
    IF FOUND THEN
        RAISE EXCEPTION 'Attendance cannot be recorded on a public holiday (% - %)', NEW.att_date, hol
              USING ERRCODE = 'P0001';
    END IF;

    IF NEW.status IN ('PRESENT', 'HALF_DAY') AND EXISTS (
           SELECT 1 FROM leave_request l
            WHERE l.emp_id = NEW.emp_id AND l.status = 'APPROVED'
              AND NEW.att_date BETWEEN l.start_date AND l.end_date) THEN
        RAISE EXCEPTION '% is on approved leave on % and cannot be marked present', emp.emp_code, NEW.att_date
              USING ERRCODE = 'P0001';
    END IF;

    IF fn_payroll_locked(NEW.emp_id, NEW.att_date)
       OR (TG_OP = 'UPDATE' AND fn_payroll_locked(OLD.emp_id, OLD.att_date)) THEN
        RAISE EXCEPTION 'Attendance for % cannot change: payroll for that month is already finalized', NEW.att_date
              USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_attendance_validate
    BEFORE INSERT OR UPDATE OR DELETE ON attendance
    FOR EACH ROW EXECUTE FUNCTION trg_attendance_validate();

-- --------------------------------------------------------------- LEAVE
CREATE OR REPLACE FUNCTION trg_leave_validate() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    emp employee%ROWTYPE;
    lt  leave_type%ROWTYPE;
    clash leave_request%ROWTYPE;
    used numeric; asked numeric; yr int;
    m date;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status = 'APPROVED' THEN
            RAISE EXCEPTION 'An approved leave cannot be deleted; cancel it instead' USING ERRCODE = 'P0001';
        END IF;
        RETURN OLD;
    END IF;

    -- check the date order first: daterange() below would otherwise fail with a cryptic error
    IF NEW.end_date < NEW.start_date THEN
        RAISE EXCEPTION 'Leave end date (%) cannot be before its start date (%)', NEW.end_date, NEW.start_date
              USING ERRCODE = '23514', CONSTRAINT = 'ck_leave_dates';
    END IF;

    SELECT * INTO emp FROM employee WHERE emp_id = NEW.emp_id;
    SELECT * INTO lt  FROM leave_type WHERE leave_type_id = NEW.leave_type_id;

    -- an employee can only take leave while employed
    IF NEW.start_date < emp.hire_date THEN
        RAISE EXCEPTION 'Leave cannot start (%) before the hire date (%)', NEW.start_date, emp.hire_date
              USING ERRCODE = 'P0001';
    END IF;
    IF emp.exit_date IS NOT NULL AND NEW.end_date > emp.exit_date THEN
        RAISE EXCEPTION 'Leave cannot extend (%) past the exit date (%)', NEW.end_date, emp.exit_date
              USING ERRCODE = 'P0001';
    END IF;

    -- frozen history: an approved leave whose months are already paid cannot be altered
    IF TG_OP = 'UPDATE' AND OLD.status = 'APPROVED'
       AND (NEW.status <> OLD.status OR NEW.start_date <> OLD.start_date OR NEW.end_date <> OLD.end_date) THEN
        FOR m IN SELECT g::date FROM generate_series(date_trunc('month', OLD.start_date),
                                                     date_trunc('month', OLD.end_date), interval '1 month') g
        LOOP
            IF fn_payroll_locked(OLD.emp_id, m) THEN
                RAISE EXCEPTION 'Approved leave touches % whose payroll is already finalized; it can no longer change',
                      to_char(m, 'Mon YYYY') USING ERRCODE = 'P0001';
            END IF;
        END LOOP;
    END IF;

    IF NEW.status IN ('REJECTED', 'CANCELLED') THEN
        RETURN NEW;
    END IF;

    -- (1) overlapping APPROVED leave of the same employee
    SELECT * INTO clash FROM leave_request l
     WHERE l.emp_id = NEW.emp_id AND l.status = 'APPROVED'
       AND l.leave_id IS DISTINCT FROM NEW.leave_id
       AND daterange(l.start_date, l.end_date, '[]') && daterange(NEW.start_date, NEW.end_date, '[]')
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'Leave % to % overlaps approved leave #% (% to %)',
              NEW.start_date, NEW.end_date, clash.leave_id, clash.start_date, clash.end_date
              USING ERRCODE = 'P0001';
    END IF;

    IF NEW.status = 'APPROVED' THEN
        -- (2) the decision must come from an HR admin who is not the applicant
        IF NEW.decided_by = NEW.emp_id THEN
            RAISE EXCEPTION 'Employees cannot approve their own leave' USING ERRCODE = 'P0001';
        END IF;
        IF NOT EXISTS (SELECT 1 FROM user_account u
                        WHERE u.emp_id = NEW.decided_by AND u.role = 'HR_ADMIN' AND u.is_active) THEN
            RAISE EXCEPTION 'Leave can only be decided by an active HR_ADMIN (employee id %)', NEW.decided_by
                  USING ERRCODE = 'P0001';
        END IF;

        -- (3) cannot approve leave over days the employee already worked
        IF EXISTS (SELECT 1 FROM attendance a
                    WHERE a.emp_id = NEW.emp_id AND a.att_date BETWEEN NEW.start_date AND NEW.end_date
                      AND a.status IN ('PRESENT', 'HALF_DAY')) THEN
            RAISE EXCEPTION 'Cannot approve leave % to %: attendance (present) is already recorded in that range',
                  NEW.start_date, NEW.end_date USING ERRCODE = 'P0001';
        END IF;

        -- (4) annual quota (working days only) for quota-limited leave types
        IF lt.annual_quota IS NOT NULL THEN
            yr := EXTRACT(YEAR FROM NEW.start_date);
            IF EXTRACT(YEAR FROM NEW.end_date) <> yr THEN
                RAISE EXCEPTION 'Leave spanning two calendar years must be split into two requests'
                      USING ERRCODE = 'P0001';
            END IF;
            asked := fn_working_days(NEW.start_date, NEW.end_date);
            SELECT COALESCE(SUM(fn_working_days(l.start_date, l.end_date)), 0) INTO used
              FROM leave_request l
             WHERE l.emp_id = NEW.emp_id AND l.leave_type_id = NEW.leave_type_id
               AND l.status = 'APPROVED' AND l.leave_id IS DISTINCT FROM NEW.leave_id
               AND EXTRACT(YEAR FROM l.start_date) = yr;
            IF used + asked > lt.annual_quota THEN
                RAISE EXCEPTION '% quota exceeded: % days already used + % requested > % allowed for %',
                      lt.type_name, used, asked, lt.annual_quota, yr USING ERRCODE = 'P0001';
            END IF;
        END IF;
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_leave_validate
    BEFORE INSERT OR UPDATE OR DELETE ON leave_request
    FOR EACH ROW EXECUTE FUNCTION trg_leave_validate();

-- -------------------------------------------------------------- SALARY
CREATE OR REPLACE FUNCTION trg_salary_validate() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE clash salary%ROWTYPE;
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF EXISTS (SELECT 1 FROM payroll WHERE salary_id = OLD.salary_id) THEN
            RAISE EXCEPTION 'Salary structure #% is referenced by payroll and cannot be deleted', OLD.salary_id
                  USING ERRCODE = 'P0001';
        END IF;
        RETURN OLD;
    END IF;

    IF NEW.effective_to IS NOT NULL AND NEW.effective_to < NEW.effective_from THEN
        RAISE EXCEPTION 'Salary effective_to (%) cannot be before effective_from (%)', NEW.effective_to, NEW.effective_from
              USING ERRCODE = '23514', CONSTRAINT = 'ck_salary_period';
    END IF;

    SELECT * INTO clash FROM salary s
     WHERE s.emp_id = NEW.emp_id AND s.salary_id IS DISTINCT FROM NEW.salary_id
       AND daterange(s.effective_from, s.effective_to, '[]')
           && daterange(NEW.effective_from, NEW.effective_to, '[]')
     LIMIT 1;
    IF FOUND THEN
        RAISE EXCEPTION 'Salary period starting % overlaps existing structure #% (% to %)',
              NEW.effective_from, clash.salary_id, clash.effective_from,
              COALESCE(clash.effective_to::text, 'open') USING ERRCODE = 'P0001';
    END IF;

    -- once payroll has used a structure, its amounts are history
    IF TG_OP = 'UPDATE'
       AND (NEW.basic_pay, NEW.hra, NEW.other_allowance, NEW.effective_from)
           IS DISTINCT FROM (OLD.basic_pay, OLD.hra, OLD.other_allowance, OLD.effective_from)
       AND EXISTS (SELECT 1 FROM payroll WHERE salary_id = OLD.salary_id) THEN
        RAISE EXCEPTION 'Salary structure #% is already used by payroll; add a revision instead of editing it',
              OLD.salary_id USING ERRCODE = 'P0001';
    END IF;
    RETURN NEW;
END $$;

CREATE TRIGGER trg_salary_validate
    BEFORE INSERT OR UPDATE OR DELETE ON salary
    FOR EACH ROW EXECUTE FUNCTION trg_salary_validate();

-- ------------------------------------------------------------- PAYROLL
-- DRAFT rows are freely recomputable. After that the only legal change is
-- FINALIZED -> PAID (setting paid_on); nothing is ever deleted once finalized.
CREATE OR REPLACE FUNCTION trg_payroll_immutable() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        IF OLD.status <> 'DRAFT' THEN
            RAISE EXCEPTION 'Payroll #% is % and cannot be deleted', OLD.payroll_id, OLD.status
                  USING ERRCODE = 'P0001';
        END IF;
        RETURN OLD;
    END IF;

    IF OLD.status = 'DRAFT' THEN
        RETURN NEW;
    -- (stored GENERATED columns are not yet computed inside a BEFORE trigger, so they are
    --  left out of the comparison; the base columns they derive from are still compared)
    ELSIF OLD.status = 'FINALIZED' AND NEW.status = 'PAID'
          AND (to_jsonb(NEW) - 'status' - 'paid_on' - 'gross_earned' - 'total_deductions' - 'net_pay')
            = (to_jsonb(OLD) - 'status' - 'paid_on' - 'gross_earned' - 'total_deductions' - 'net_pay') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Payroll #% is % and cannot be modified', OLD.payroll_id, OLD.status
          USING ERRCODE = 'P0001';
END $$;

CREATE TRIGGER trg_payroll_immutable
    BEFORE UPDATE OR DELETE ON payroll
    FOR EACH ROW EXECUTE FUNCTION trg_payroll_immutable();

-- ----------------------------------------------------------- AUDIT LOG
-- SECURITY DEFINER: the audit table is writable only through this trigger, so even
-- the HR role cannot forge or erase entries (07_security.sql grants it SELECT only).
-- The application identifies the person via the transaction-local setting app.user_id.
CREATE OR REPLACE FUNCTION trg_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE pk text := TG_ARGV[0]; rec jsonb; who integer;
BEGIN
    rec := CASE WHEN TG_OP = 'DELETE' THEN to_jsonb(OLD) ELSE to_jsonb(NEW) END;
    BEGIN
        who := NULLIF(current_setting('app.user_id', true), '')::integer;
    EXCEPTION WHEN invalid_text_representation THEN who := NULL;
    END;
    INSERT INTO audit_log (table_name, record_id, action, changed_by, app_user_id, old_data, new_data)
    VALUES (TG_TABLE_NAME, rec ->> pk, TG_OP, session_user, who,
            CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
            CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END);
    RETURN NULL;
END $$;

CREATE TRIGGER trg_audit AFTER INSERT OR UPDATE OR DELETE ON employee
    FOR EACH ROW EXECUTE FUNCTION trg_audit('emp_id');
CREATE TRIGGER trg_audit AFTER INSERT OR UPDATE OR DELETE ON salary
    FOR EACH ROW EXECUTE FUNCTION trg_audit('salary_id');
CREATE TRIGGER trg_audit AFTER INSERT OR UPDATE OR DELETE ON payroll
    FOR EACH ROW EXECUTE FUNCTION trg_audit('payroll_id');
CREATE TRIGGER trg_audit AFTER INSERT OR UPDATE OR DELETE ON leave_request
    FOR EACH ROW EXECUTE FUNCTION trg_audit('leave_id');
