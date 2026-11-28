-- =====================================================================
-- 05_reports.sql  --  PHASE 3: report queries
--
-- Every report is a plain SQL view/function over the Phase 1 tables and the
-- Phase 2 data. They are SECURITY INVOKER (views: security_invoker = true), so
-- Row-Level Security from Phase 4 applies automatically: HR sees everyone,
-- an employee calling the very same report sees only their own rows.
--
--   rpt_monthly_attendance_summary(month)   one row per employee for a month
--   v_salary_slip                           one row per employee per paid/processed month
--   rpt_late_marks(from, to)                one row per late arrival
--   rpt_late_marks_summary(from, to)        per-employee late totals
--
-- "Late" = check-in later than shift start + the shift's grace period.
-- The report functions are single-SELECT SQL functions so the planner inlines
-- them: EXPLAIN shows the real plan and date predicates can use indexes.
-- =====================================================================

-- ------------------------------------------------ 1. monthly attendance summary
CREATE OR REPLACE FUNCTION rpt_monthly_attendance_summary(p_month date)
RETURNS TABLE (
    emp_id integer, emp_code varchar, employee_name text, dept_name varchar, month date,
    working_days integer, days_present bigint, half_days bigint, absent_days bigint,
    paid_leave_days bigint, unpaid_leave_days bigint, late_marks bigint,
    total_late_minutes numeric, attendance_pct numeric)
LANGUAGE sql STABLE AS $$
    SELECT e.emp_id, e.emp_code, e.first_name || ' ' || e.last_name, d.dept_name,
           date_trunc('month', p_month)::date,
           fn_working_days(date_trunc('month', p_month)::date,
                           (date_trunc('month', p_month) + interval '1 month - 1 day')::date),
           COALESCE(a.present, 0), COALESCE(a.half, 0), COALESCE(a.absent, 0),
           COALESCE(lv.paid_days, 0), COALESCE(lv.unpaid_days, 0),
           COALESCE(a.late, 0), COALESCE(a.late_min, 0),
           round(100.0 * (COALESCE(a.present, 0) + 0.5 * COALESCE(a.half, 0))
                 / NULLIF(fn_working_days(date_trunc('month', p_month)::date,
                          (date_trunc('month', p_month) + interval '1 month - 1 day')::date), 0), 1)
    FROM employee e
    JOIN department d ON d.dept_id = e.dept_id
    JOIN shift s      ON s.shift_id = e.shift_id
    LEFT JOIN LATERAL (
        SELECT count(*) FILTER (WHERE x.status = 'PRESENT')  AS present,
               count(*) FILTER (WHERE x.status = 'HALF_DAY') AS half,
               count(*) FILTER (WHERE x.status = 'ABSENT')   AS absent,
               count(*) FILTER (WHERE x.status <> 'ABSENT'
                                  AND x.check_in > s.start_time + make_interval(mins => s.grace_minutes)) AS late,
               COALESCE(sum(round(extract(epoch FROM (x.check_in - s.start_time)) / 60)) FILTER (
                        WHERE x.status <> 'ABSENT'
                          AND x.check_in > s.start_time + make_interval(mins => s.grace_minutes)), 0) AS late_min
          FROM attendance x
         WHERE x.emp_id = e.emp_id
           AND x.att_date >= date_trunc('month', p_month)::date
           AND x.att_date <  (date_trunc('month', p_month) + interval '1 month')::date
    ) a ON true
    LEFT JOIN LATERAL (
        -- approved leave, counted in working days only, split paid / unpaid
        SELECT count(DISTINCT g.d) FILTER (WHERE lt.is_paid)     AS paid_days,
               count(DISTINCT g.d) FILTER (WHERE NOT lt.is_paid) AS unpaid_days
          FROM leave_request l
          JOIN leave_type lt ON lt.leave_type_id = l.leave_type_id
          CROSS JOIN LATERAL generate_series(
                 GREATEST(l.start_date, date_trunc('month', p_month)::date),
                 LEAST(l.end_date, (date_trunc('month', p_month) + interval '1 month - 1 day')::date),
                 interval '1 day') AS g(d)
         WHERE l.emp_id = e.emp_id AND l.status = 'APPROVED'
           AND l.start_date <= (date_trunc('month', p_month) + interval '1 month - 1 day')::date
           AND l.end_date   >= date_trunc('month', p_month)::date
           AND EXTRACT(ISODOW FROM g.d) < 6
           AND NOT EXISTS (SELECT 1 FROM holiday h WHERE h.holiday_date = g.d::date)
    ) lv ON true
    WHERE e.hire_date <= (date_trunc('month', p_month) + interval '1 month - 1 day')::date
      AND (e.exit_date IS NULL OR e.exit_date >= date_trunc('month', p_month)::date)
    ORDER BY e.emp_code
$$;

-- ------------------------------------------------------------ 2. salary slip
-- One row per employee-month with the contractual structure, what was earned,
-- each deduction, net pay and fiscal-year-to-date totals.
CREATE OR REPLACE VIEW v_salary_slip WITH (security_invoker = true) AS
SELECT p.payroll_id, p.emp_id, e.emp_code,
       e.first_name || ' ' || e.last_name AS employee_name,
       d.dept_name, g.title AS designation, e.hire_date,
       p.pay_month, to_char(p.pay_month, 'Mon YYYY') AS pay_period, p.status, p.paid_on,
       p.working_days, p.days_present, p.paid_leave_days, p.lop_days,
       s.basic_pay AS basic_structure, s.hra AS hra_structure, s.other_allowance AS allowance_structure,
       p.basic_earned, p.hra_earned, p.allowance_earned, p.gross_earned,
       p.pf_deduction, p.tax_deduction, p.other_deductions, p.total_deductions, p.net_pay,
       y.ytd_gross, y.ytd_tax, y.ytd_net
FROM payroll p
JOIN employee    e ON e.emp_id        = p.emp_id
JOIN department  d ON d.dept_id       = e.dept_id
JOIN designation g ON g.designation_id = e.designation_id
JOIN salary      s ON s.salary_id     = p.salary_id
-- Fiscal-year-to-date totals via an index lookup per returned row. (A window function here
-- would aggregate EVERY payroll row before the month filter applies - measured ~40x slower
-- on 36,000 payslips (194 ms vs 4.6 ms); see docs/PHASE3_OPTIMIZATION.md.) Visible rows only, so RLS still applies.
CROSS JOIN LATERAL (
    SELECT SUM(x.gross_earned) AS ytd_gross, SUM(x.tax_deduction) AS ytd_tax, SUM(x.net_pay) AS ytd_net
      FROM payroll x
     WHERE x.emp_id = p.emp_id
       AND x.pay_month <= p.pay_month
       AND x.pay_month >= make_date(EXTRACT(YEAR FROM p.pay_month)::int
                                    - CASE WHEN EXTRACT(MONTH FROM p.pay_month) < 4 THEN 1 ELSE 0 END, 4, 1)
) y;

-- ----------------------------------------------------------- 3. late marks
CREATE OR REPLACE FUNCTION rpt_late_marks(p_from date, p_to date)
RETURNS TABLE (
    att_date date, emp_id integer, emp_code varchar, employee_name text, dept_name varchar,
    shift_name varchar, shift_start time, grace_minutes smallint, check_in time,
    minutes_late numeric, remarks varchar)
LANGUAGE sql STABLE AS $$
    SELECT a.att_date, e.emp_id, e.emp_code, e.first_name || ' ' || e.last_name, d.dept_name,
           s.shift_name, s.start_time, s.grace_minutes, a.check_in,
           round(extract(epoch FROM (a.check_in - s.start_time)) / 60), a.remarks
      FROM attendance a
      JOIN employee   e ON e.emp_id   = a.emp_id
      JOIN shift      s ON s.shift_id = e.shift_id
      JOIN department d ON d.dept_id  = e.dept_id
     WHERE a.att_date BETWEEN p_from AND p_to
       AND a.status <> 'ABSENT'
       AND a.check_in > s.start_time + make_interval(mins => s.grace_minutes)
     ORDER BY a.att_date, e.emp_code
$$;

CREATE OR REPLACE FUNCTION rpt_late_marks_summary(p_from date, p_to date)
RETURNS TABLE (
    emp_id integer, emp_code varchar, employee_name text, dept_name varchar,
    late_count bigint, total_minutes_late numeric, avg_minutes_late numeric, worst_minutes_late numeric)
LANGUAGE sql STABLE AS $$
    SELECT l.emp_id, l.emp_code, l.employee_name, l.dept_name,
           count(*), sum(l.minutes_late), round(avg(l.minutes_late), 1), max(l.minutes_late)
      FROM rpt_late_marks(p_from, p_to) l
     GROUP BY l.emp_id, l.emp_code, l.employee_name, l.dept_name
     ORDER BY count(*) DESC, l.emp_code
$$;
