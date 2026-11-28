-- =====================================================================
-- 06_indexes.sql  --  PHASE 3: indexes chosen from the report queries
--
-- Already provided by Phase 1 constraints (no need to repeat them):
--   attendance (emp_id, att_date)  UNIQUE    -> per-employee, per-month lookups
--   payroll    (emp_id, pay_month) UNIQUE    -> one salary slip
--   salary     (emp_id, effective_from) UNIQUE
--
-- Added here (each one maps to a report; see docs/PHASE3_OPTIMIZATION.md):
--   ix_attendance_date_cover   late-marks / any all-employee date-range report.
--                              Leading column att_date serves the range predicate;
--                              INCLUDE makes it an index-only scan candidate.
--   ix_leave_approved_range    monthly summary: approved leave of one employee that
--                              overlaps a month. Partial index = only APPROVED rows.
--   ix_payroll_month           payroll register / salary slips for one month.
--   ix_employee_*              FK columns: joins to department / shift / designation
--                              and "who reports to X"; also avoids sequential scans when
--                              a parent row is deleted or updated.
--   ix_audit_record            audit trail lookup per record.
-- =====================================================================

CREATE INDEX IF NOT EXISTS ix_attendance_date_cover
    ON attendance (att_date) INCLUDE (emp_id, status, check_in);

CREATE INDEX IF NOT EXISTS ix_leave_approved_range
    ON leave_request (emp_id, start_date, end_date) WHERE status = 'APPROVED';

CREATE INDEX IF NOT EXISTS ix_leave_type_fk   ON leave_request (leave_type_id);
CREATE INDEX IF NOT EXISTS ix_leave_decider   ON leave_request (decided_by) WHERE decided_by IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_payroll_month
    ON payroll (pay_month) INCLUDE (emp_id, status, net_pay);
CREATE INDEX IF NOT EXISTS ix_payroll_salary_fk ON payroll (salary_id, emp_id);

CREATE INDEX IF NOT EXISTS ix_employee_dept        ON employee (dept_id);
CREATE INDEX IF NOT EXISTS ix_employee_shift       ON employee (shift_id);
CREATE INDEX IF NOT EXISTS ix_employee_designation ON employee (designation_id);
CREATE INDEX IF NOT EXISTS ix_employee_manager     ON employee (manager_id) WHERE manager_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_audit_record ON audit_log (table_name, record_id, changed_at DESC);

ANALYZE employee, attendance, leave_request, salary, payroll, holiday, shift, department;
