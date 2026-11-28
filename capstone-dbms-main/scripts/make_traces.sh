#!/usr/bin/env bash
# =====================================================================
# make_traces.sh  --  regenerate every output trace in docs/output_traces/
#
#   PG_SUPER_PASSWORD=... scripts/make_traces.sh
#
# Builds a throw-away database (payroll_trace), runs the demonstration scripts as the
# application login, and saves the real output. The database is dropped at the end,
# so the demo's committed salary change never touches payroll_db.
# =====================================================================
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; ROOT="$HERE/.."; OUT="$ROOT/docs/output_traces"
mkdir -p "$OUT"
export PGHOST="${PGHOST:-127.0.0.1}" PGPORT="${PGPORT:-5432}"
DB=payroll_trace
: "${PG_SUPER_PASSWORD:?set PG_SUPER_PASSWORD}"

"$HERE/setup_db.sh" "$DB" > "$OUT/01_setup_log.txt" 2>&1 || { cat "$OUT/01_setup_log.txt"; exit 1; }

owner() { PGPASSWORD="${PAYROLL_OWNER_PASSWORD:-owner_demo_pw}" psql -X -h "$PGHOST" -U payroll_owner -d "$DB" "$@"; }
app()   { PGPASSWORD="${PAYROLL_APP_PASSWORD:-app_demo_pw}"     psql -X -h "$PGHOST" -U payroll_app     -d "$DB" "$@"; }

{ echo "### Tables"; owner -c '\dt'
  echo "### Functions and procedures"; owner -c "SELECT proname AS name, CASE prokind WHEN 'p' THEN 'procedure' ELSE 'function' END AS kind, pg_get_function_arguments(oid) AS arguments FROM pg_proc WHERE pronamespace = 'public'::regnamespace AND proname ~ '^(fn_|sp_|rpt_|trg_)' ORDER BY 2, 1"
  echo "### Triggers"; owner -c "SELECT event_object_table AS table, trigger_name, string_agg(event_manipulation, ' OR ' ORDER BY event_manipulation) AS events, action_timing AS timing FROM information_schema.triggers WHERE trigger_schema='public' GROUP BY 1,2,4 ORDER BY 1,2"
  echo "### Row counts"; owner -c "SELECT 'employee' t, count(*) FROM employee UNION ALL SELECT 'attendance', count(*) FROM attendance UNION ALL SELECT 'leave_request', count(*) FROM leave_request UNION ALL SELECT 'salary', count(*) FROM salary UNION ALL SELECT 'payroll', count(*) FROM payroll"
} > "$OUT/02_schema_objects.txt" 2>&1

{ echo "### rpt_monthly_attendance_summary('2026-10-01')"
  owner -c "SELECT emp_code, employee_name, working_days wd, days_present present, half_days half, absent_days absent, paid_leave_days pl, unpaid_leave_days ul, late_marks late, total_late_minutes late_min, attendance_pct pct FROM rpt_monthly_attendance_summary('2026-10-01')"
} > "$OUT/03_report_monthly_attendance.txt" 2>&1

{ echo "### rpt_late_marks_summary('2026-08-01','2026-10-31')"
  owner -c "SELECT emp_code, employee_name, dept_name, late_count, total_minutes_late, avg_minutes_late, worst_minutes_late FROM rpt_late_marks_summary('2026-08-01','2026-10-31')"
  echo "### rpt_late_marks('2026-10-01','2026-10-09')  (every late arrival)"
  owner -c "SELECT att_date, emp_code, employee_name, shift_start, check_in, minutes_late, remarks FROM rpt_late_marks('2026-10-01','2026-10-09')"
} > "$OUT/04_report_late_marks.txt" 2>&1

{ for pair in "EMP002|2026-10-01" "EMP004|2026-08-01" "EMP004|2026-09-01" "EMP012|2026-08-01" "EMP005|2026-10-01"; do
    c="${pair%|*}"; m="${pair#*|}"
    echo "### Salary slip: $c, $m"
    owner -x -c "SELECT emp_code, employee_name, dept_name, designation, pay_period, status, working_days, days_present, paid_leave_days, lop_days, basic_structure, hra_structure, allowance_structure, basic_earned, hra_earned, allowance_earned, gross_earned, pf_deduction, tax_deduction, total_deductions, net_pay, ytd_gross, ytd_tax, ytd_net FROM v_salary_slip WHERE emp_code='$c' AND pay_month='$m'"
  done; } > "$OUT/05_report_salary_slips.txt" 2>&1

app -f "$ROOT/sql/09_rbac_demo.sql" > "$OUT/06_rbac_demo.txt" 2>&1
app -f "$ROOT/sql/08_transaction_demo.sql" > "$OUT/07_transaction_demo.txt" 2>&1

PGPASSWORD="$PG_SUPER_PASSWORD" psql -X -q -h "$PGHOST" -U "${PG_SUPER_USER:-postgres}" -d postgres -c "DROP DATABASE IF EXISTS $DB WITH (FORCE)"
echo "traces written to $OUT"; ls -1 "$OUT"
