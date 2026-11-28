-- =====================================================================
-- 02_functions.sql  --  PHASE 2: stored functions & procedures
--
--   fn_fiscal_year        date -> '2026-27'
--   fn_working_days       Mon-Fri minus holidays in a date range
--   fn_annual_tax         slab tax + 87A rebate + marginal relief + cess
--   fn_monthly_tds        monthly tax deduction for a salary structure
--   fn_calc_payroll       the salary calculation for ONE employee-month (no writes)
--   fn_generate_payroll   writes DRAFT payroll rows (idempotent, never touches locked rows)
--   sp_finalize_payroll   DRAFT -> FINALIZED
--   sp_mark_paid          FINALIZED -> PAID
--   sp_revise_salary      closes the open salary row and opens a new one
--   fn_login              password check (SECURITY DEFINER; Phase 4 / 5)
--
-- Nothing here COMMITs: the caller owns the transaction, so a multi-employee
-- payroll run is all-or-nothing (Phase 4).
-- =====================================================================

-- ---------------------------------------------------------------- helpers
CREATE OR REPLACE FUNCTION fn_fiscal_year(p_date date) RETURNS varchar
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE WHEN EXTRACT(MONTH FROM p_date) >= 4
                THEN EXTRACT(YEAR FROM p_date)::int      || '-' || lpad(((EXTRACT(YEAR FROM p_date)::int + 1) % 100)::text, 2, '0')
                ELSE (EXTRACT(YEAR FROM p_date)::int - 1) || '-' || lpad((EXTRACT(YEAR FROM p_date)::int % 100)::text, 2, '0')
           END
$$;

-- Working day = Monday..Friday that is not in HOLIDAY.
CREATE OR REPLACE FUNCTION fn_working_days(p_from date, p_to date) RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT count(*)::int
    FROM generate_series(p_from, p_to, interval '1 day') AS g(d)
    WHERE EXTRACT(ISODOW FROM g.d) < 6
      AND NOT EXISTS (SELECT 1 FROM holiday h WHERE h.holiday_date = g.d::date)
$$;

-- ------------------------------------------------------------ tax engine
-- New-regime logic, all parameters read from statutory_config / tax_slab:
--   1. tax on taxable income by slabs
--   2. taxable <= rebate_threshold            -> nil (Section 87A rebate)
--   3. just above the threshold               -> marginal relief: tax <= taxable - threshold
--   4. add health & education cess
CREATE OR REPLACE FUNCTION fn_annual_tax(p_taxable numeric, p_fy varchar) RETURNS numeric
LANGUAGE plpgsql STABLE AS $$
DECLARE
    cfg  statutory_config%ROWTYPE;
    slab_tax numeric;
    tax numeric;
BEGIN
    IF p_taxable IS NULL OR p_taxable < 0 THEN
        RAISE EXCEPTION 'Taxable income must be zero or positive (got %)', p_taxable
              USING ERRCODE = '22023';
    END IF;
    SELECT * INTO cfg FROM statutory_config WHERE fiscal_year = p_fy;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No statutory configuration for fiscal year %', p_fy USING ERRCODE = '22023';
    END IF;

    SELECT COALESCE(SUM((LEAST(p_taxable, COALESCE(upper_limit, p_taxable)) - lower_limit)
                        * rate_percent / 100), 0)
      INTO slab_tax
      FROM tax_slab
     WHERE fiscal_year = p_fy AND p_taxable > lower_limit;

    IF p_taxable <= cfg.rebate_threshold THEN
        tax := 0;
    ELSE
        tax := LEAST(slab_tax, p_taxable - cfg.rebate_threshold);      -- marginal relief
    END IF;
    RETURN round(tax * (1 + cfg.cess_rate), 2);
END $$;

-- Monthly TDS = annual tax on the PROJECTED year (structure x 12 - standard deduction) / 12.
CREATE OR REPLACE FUNCTION fn_monthly_tds(p_gross_monthly numeric, p_pay_month date) RETURNS numeric
LANGUAGE plpgsql STABLE AS $$
DECLARE
    fy  varchar := fn_fiscal_year(p_pay_month);
    sd  numeric;
BEGIN
    SELECT standard_deduction INTO sd FROM statutory_config WHERE fiscal_year = fy;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No statutory configuration for fiscal year %', fy USING ERRCODE = '22023';
    END IF;
    RETURN round(fn_annual_tax(GREATEST(p_gross_monthly * 12 - sd, 0), fy) / 12, 2);
END $$;

-- ------------------------------------------------- salary calculation
-- Pure calculation for one employee-month. Returns zero rows when the employee
-- was not employed at all in that month.
--
--   paid days      = days_present (half day = 0.5) + approved PAID-leave working days
--   LOP days       = employed working days - paid days     (absent, unpaid leave, half-day remainder)
--   earned amount  = component x paid days / working days in the whole month
--   PF             = pf_rate x MIN(basic_earned, pf_wage_ceiling)
--   tax (TDS)      = fn_monthly_tds(full-month gross), capped so net pay can never go negative
CREATE OR REPLACE FUNCTION fn_calc_payroll(p_emp_id integer, p_month date)
RETURNS TABLE (
    salary_id integer, working_days smallint, employed_days smallint,
    days_present numeric, paid_leave_days numeric, lop_days numeric,
    basic_earned numeric, hra_earned numeric, allowance_earned numeric,
    pf_deduction numeric, tax_deduction numeric)
LANGUAGE plpgsql STABLE AS $$
DECLARE
    m_start date := date_trunc('month', p_month)::date;
    m_end   date := (date_trunc('month', p_month) + interval '1 month - 1 day')::date;
    emp     employee%ROWTYPE;
    sal     salary%ROWTYPE;
    cfg     statutory_config%ROWTYPE;
    e_from  date; e_to date;
    wd_total int; wd_emp int;
    v_present numeric; v_paid_leave numeric; v_lop numeric; v_payable numeric;
    v_basic numeric; v_hra numeric; v_allow numeric; v_pf numeric; v_tax numeric; v_gross_earned numeric;
BEGIN
    SELECT * INTO emp FROM employee e WHERE e.emp_id = p_emp_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Employee % does not exist', p_emp_id USING ERRCODE = '23503';
    END IF;

    e_from := GREATEST(emp.hire_date, m_start);
    e_to   := LEAST(COALESCE(emp.exit_date, m_end), m_end);
    IF e_from > e_to THEN RETURN; END IF;                       -- not employed this month

    SELECT * INTO sal FROM salary s
     WHERE s.emp_id = p_emp_id AND s.effective_from <= e_to
       AND (s.effective_to IS NULL OR s.effective_to >= e_from)
     ORDER BY s.effective_from DESC LIMIT 1;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Employee % has no salary structure for %', emp.emp_code, to_char(m_start, 'Mon YYYY')
              USING ERRCODE = '23503';
    END IF;
    SELECT * INTO cfg FROM statutory_config c WHERE c.fiscal_year = fn_fiscal_year(m_start);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'No statutory configuration for fiscal year %', fn_fiscal_year(m_start)
              USING ERRCODE = '22023';
    END IF;

    wd_total := fn_working_days(m_start, m_end);
    wd_emp   := fn_working_days(e_from, e_to);
    IF wd_total = 0 THEN
        RAISE EXCEPTION 'Month % has no working days', to_char(m_start, 'Mon YYYY');
    END IF;

    SELECT COALESCE(SUM(CASE a.status WHEN 'PRESENT' THEN 1 WHEN 'HALF_DAY' THEN 0.5 ELSE 0 END), 0)
      INTO v_present
      FROM attendance a
     WHERE a.emp_id = p_emp_id AND a.att_date BETWEEN e_from AND e_to
       AND EXTRACT(ISODOW FROM a.att_date) < 6
       AND NOT EXISTS (SELECT 1 FROM holiday h WHERE h.holiday_date = a.att_date);

    -- working days covered by approved PAID leave (approved leaves never overlap: trigger)
    SELECT COUNT(DISTINCT g.d::date)
      INTO v_paid_leave
      FROM leave_request l
      JOIN leave_type lt ON lt.leave_type_id = l.leave_type_id AND lt.is_paid
      CROSS JOIN LATERAL generate_series(GREATEST(l.start_date, e_from),
                                         LEAST(l.end_date, e_to), interval '1 day') AS g(d)
     WHERE l.emp_id = p_emp_id AND l.status = 'APPROVED'
       AND l.start_date <= e_to AND l.end_date >= e_from
       AND EXTRACT(ISODOW FROM g.d) < 6
       AND NOT EXISTS (SELECT 1 FROM holiday h WHERE h.holiday_date = g.d::date);

    v_lop     := GREATEST(wd_emp - v_present - v_paid_leave, 0);
    v_payable := wd_emp - v_lop;

    v_basic := round(sal.basic_pay       * v_payable / wd_total, 2);
    v_hra   := round(sal.hra             * v_payable / wd_total, 2);
    v_allow := round(sal.other_allowance * v_payable / wd_total, 2);
    v_gross_earned := v_basic + v_hra + v_allow;

    v_pf  := round(cfg.pf_rate * LEAST(v_basic, cfg.pf_wage_ceiling), 2);
    v_tax := fn_monthly_tds(sal.basic_pay + sal.hra + sal.other_allowance, m_start);
    v_tax := LEAST(v_tax, GREATEST(v_gross_earned - v_pf, 0));   -- net pay can never go negative

    RETURN QUERY SELECT sal.salary_id, wd_total::smallint, wd_emp::smallint,
                        v_present, v_paid_leave, v_lop,
                        v_basic, v_hra, v_allow, v_pf, v_tax;
END $$;

-- Writes DRAFT payroll rows. Re-running refreshes DRAFT rows only; FINALIZED/PAID rows are
-- never touched. Returns the number of rows created or refreshed.
CREATE OR REPLACE FUNCTION fn_generate_payroll(p_month date, p_emp_id integer DEFAULT NULL)
RETURNS integer LANGUAGE plpgsql AS $$
DECLARE
    m_start date := date_trunc('month', p_month)::date;
    r record; c record; n integer := 0; k integer;
BEGIN
    IF m_start > date_trunc('month', current_date)::date THEN
        RAISE EXCEPTION 'Cannot generate payroll for a future month (%)', to_char(m_start, 'Mon YYYY')
              USING ERRCODE = '22007';
    END IF;

    FOR r IN SELECT e.emp_id FROM employee e
              WHERE (p_emp_id IS NULL OR e.emp_id = p_emp_id)
              ORDER BY e.emp_id
    LOOP
        SELECT * INTO c FROM fn_calc_payroll(r.emp_id, m_start);
        IF NOT FOUND THEN CONTINUE; END IF;                      -- not employed that month

        INSERT INTO payroll AS p (emp_id, salary_id, pay_month, working_days, days_present,
                                  paid_leave_days, lop_days, basic_earned, hra_earned,
                                  allowance_earned, pf_deduction, tax_deduction)
        VALUES (r.emp_id, c.salary_id, m_start, c.working_days, c.days_present,
                c.paid_leave_days, c.lop_days, c.basic_earned, c.hra_earned,
                c.allowance_earned, c.pf_deduction, c.tax_deduction)
        ON CONFLICT (emp_id, pay_month) DO UPDATE
           SET salary_id = EXCLUDED.salary_id, working_days = EXCLUDED.working_days,
               days_present = EXCLUDED.days_present, paid_leave_days = EXCLUDED.paid_leave_days,
               lop_days = EXCLUDED.lop_days, basic_earned = EXCLUDED.basic_earned,
               hra_earned = EXCLUDED.hra_earned, allowance_earned = EXCLUDED.allowance_earned,
               pf_deduction = EXCLUDED.pf_deduction, tax_deduction = EXCLUDED.tax_deduction,
               generated_on = now()
         WHERE p.status = 'DRAFT';
        GET DIAGNOSTICS k = ROW_COUNT;
        n := n + k;
    END LOOP;
    RETURN n;
END $$;

CREATE OR REPLACE PROCEDURE sp_finalize_payroll(p_month date)
LANGUAGE plpgsql AS $$
DECLARE m_start date := date_trunc('month', p_month)::date; k integer;
BEGIN
    UPDATE payroll SET status = 'FINALIZED', finalized_on = now()
     WHERE pay_month = m_start AND status = 'DRAFT';
    GET DIAGNOSTICS k = ROW_COUNT;
    IF k = 0 THEN
        RAISE EXCEPTION 'No DRAFT payroll to finalize for %', to_char(m_start, 'Mon YYYY')
              USING ERRCODE = 'P0002';
    END IF;
END $$;

CREATE OR REPLACE PROCEDURE sp_mark_paid(p_month date, p_paid_on date DEFAULT current_date)
LANGUAGE plpgsql AS $$
DECLARE m_start date := date_trunc('month', p_month)::date; k integer;
BEGIN
    UPDATE payroll SET status = 'PAID', paid_on = p_paid_on
     WHERE pay_month = m_start AND status = 'FINALIZED';
    GET DIAGNOSTICS k = ROW_COUNT;
    IF k = 0 THEN
        RAISE EXCEPTION 'No FINALIZED payroll to pay for %', to_char(m_start, 'Mon YYYY')
              USING ERRCODE = 'P0002';
    END IF;
END $$;

-- Effective-dated salary revision: closes the open row the day before the new one starts.
-- The two statements are atomic only inside the caller's transaction (see Phase 4).
CREATE OR REPLACE PROCEDURE sp_revise_salary(p_emp_id integer, p_basic numeric, p_hra numeric,
                                             p_allowance numeric, p_effective_from date)
LANGUAGE plpgsql AS $$
DECLARE cur salary%ROWTYPE;
BEGIN
    IF p_basic IS NULL OR p_basic <= 0 THEN
        RAISE EXCEPTION 'Basic pay must be greater than zero (got %)', p_basic USING ERRCODE = '23514';
    END IF;
    IF COALESCE(p_hra, 0) < 0 OR COALESCE(p_allowance, 0) < 0 THEN
        RAISE EXCEPTION 'HRA and allowance cannot be negative' USING ERRCODE = '23514';
    END IF;
    SELECT * INTO cur FROM salary WHERE emp_id = p_emp_id AND effective_to IS NULL FOR UPDATE;
    IF FOUND THEN
        IF p_effective_from <= cur.effective_from THEN
            RAISE EXCEPTION 'New effective date % must be after the current structure start (%)',
                  p_effective_from, cur.effective_from USING ERRCODE = '22007';
        END IF;
        UPDATE salary SET effective_to = p_effective_from - 1 WHERE salary_id = cur.salary_id;
    END IF;
    INSERT INTO salary (emp_id, basic_pay, hra, other_allowance, effective_from)
    VALUES (p_emp_id, p_basic, COALESCE(p_hra, 0), COALESCE(p_allowance, 0), p_effective_from);
END $$;

-- -------------------------------------------------------- authentication
-- Verifies a password with bcrypt (pgcrypto). Runs with owner rights so the
-- application login needs no direct access to user_account.
CREATE OR REPLACE FUNCTION fn_login(p_username text, p_password text)
RETURNS TABLE (emp_id integer, role varchar, full_name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    RETURN QUERY
    WITH hit AS (
        SELECT u.emp_id, u.role, e.first_name || ' ' || e.last_name AS full_name
          FROM user_account u JOIN employee e ON e.emp_id = u.emp_id
         WHERE u.username = lower(p_username) AND u.is_active AND e.status = 'ACTIVE'
           AND u.password_hash = crypt(p_password, u.password_hash)
    ), stamp AS (
        UPDATE user_account SET last_login = now() WHERE user_account.emp_id IN (SELECT hit.emp_id FROM hit)
    )
    SELECT hit.emp_id, hit.role, hit.full_name FROM hit;
END $$;
