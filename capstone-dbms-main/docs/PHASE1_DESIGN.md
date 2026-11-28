# Phase 1 - Data Modeling & Schema Design

The schema in [`sql/01_schema.sql`](../sql/01_schema.sql) is the one and only schema. Phases 2-5 **add behaviour on top of it**
(functions, triggers, views, indexes, privileges, the web app) and never alter a table or column. This is checkable: `01_schema.sql`
is the only file containing `CREATE TABLE`.

![ER diagram](er/er_diagram.png)

*The diagram is generated from the live database catalog by [`scripts/make_er_diagram.py`](../scripts/make_er_diagram.py), so the picture cannot drift
from the real schema. Cardinalities are derived from the constraints (nullable FK => "zero or one" parent; FK that is also PK/UNIQUE => "zero or one" child).
Crow's-foot notation: `||` exactly one, `o|` zero or one, `o{` zero or many. Editable text version: [`er/er_diagram.mmd`](er/er_diagram.mmd) (Mermaid).*

## 1. Entities

The five required entities, plus the supporting tables a real payroll needs. **Core entities are in blue** in the diagram.

| Entity | Table | One row is... | Why it is its own entity |
|---|---|---|---|
| **Employee** | `employee` | one person employed by the firm | identity, job placement, employment dates |
| **Attendance** | `attendance` | one employee on one working day | the daily fact table; "late" and "present days" derive from it |
| **Leave** | `leave_request` (+ `leave_type`) | one request for a date range | has its own approval life-cycle (PENDING -> APPROVED/REJECTED/CANCELLED) |
| **Salary** | `salary` | one effective-dated pay structure of one employee | pay changes over time; history must survive |
| **Payroll** | `payroll` | one employee's payslip for one month | the immutable monthly result |
| Department, Designation | `department`, `designation` | lookup | removes repeated text (3NF) |
| Shift | `shift` | a working pattern (start, end, grace) | "late" is defined relative to the shift |
| Holiday | `holiday` | one public holiday | working-day count excludes it |
| Leave type | `leave_type` | CL / SL / EL / LWP | paid-or-unpaid flag and yearly quota are properties of the type |
| Statutory config, Tax slab | `statutory_config`, `tax_slab` | one fiscal year's tax parameters / one slab | tax rules are **data, not code**: a new budget is an `INSERT`, not a code change |
| User account | `user_account` | one login, 1:1 with an employee | separates credentials from HR data (Phase 4 RBAC) |
| Audit log | `audit_log` | one change to a sensitive row | append-only history (filled by triggers) |

## 2. Relationships and cardinalities

| Parent (one side) | Relationship | Child (many side) | Cardinality | Implemented as |
|---|---|---|---|---|
| department | employs | employee | 1 : N (a department may be empty) | `employee.dept_id` NOT NULL FK |
| designation | classifies | employee | 1 : N | `employee.designation_id` NOT NULL FK |
| shift | schedules | employee | 1 : N | `employee.shift_id` NOT NULL FK |
| employee | manages | employee | 1 : N, optional (**recursive**) | `employee.manager_id` nullable FK, `CHECK (manager_id <> emp_id)` |
| employee | has | attendance | 1 : N | `attendance.emp_id` FK, `UNIQUE (emp_id, att_date)` => at most one row per day |
| employee | applies for | leave_request | 1 : N | `leave_request.emp_id` FK |
| employee | decides | leave_request | 1 : N, optional | `leave_request.decided_by` nullable FK |
| leave_type | categorises | leave_request | 1 : N | `leave_request.leave_type_id` FK |
| employee | is paid via | salary | 1 : N (history of structures) | `salary.emp_id` FK, `UNIQUE (emp_id, effective_from)` |
| employee | receives | payroll | 1 : N | `payroll.emp_id` FK, `UNIQUE (emp_id, pay_month)` => one payslip per month |
| salary | priced by | payroll | 1 : N | **composite** FK `(salary_id, emp_id)` -> `salary (salary_id, emp_id)` |
| employee | has login | user_account | 1 : 0..1 | `user_account.emp_id` is both PK and FK |
| statutory_config | defines | tax_slab | 1 : N | `tax_slab.fiscal_year` FK |

Counts: **14 tables, 14 primary keys, 13 foreign keys, 14 unique constraints, 43 check constraints.**
There is no many-to-many relationship that needs a junction table: Employee-Leave and Employee-Salary are 1:N, and the only M:N-looking pair
(employee-holiday) is deliberately modelled as a company-wide calendar.

## 3. Normalization to 3NF (and where I stop on purpose)

### 3.1 Starting point: the spreadsheet everyone begins with (UNF)

```
PAYROLL_SHEET( emp_code, emp_name, email, department, designation, manager_name,
               shift_name, shift_start, grace_minutes,
               { att_date, check_in, check_out, att_status }*,         -- repeating group
               { leave_from, leave_to, leave_type, leave_is_paid, leave_quota, approver_name }*,
               basic, hra, allowance, salary_effective_from,
               pay_month, days_present, lop_days, gross, pf, tax, net )
```

### 3.2 First normal form: no repeating groups, atomic values

The two `{ ... }*` groups become their own relations keyed by what identifies a row; names are split (`first_name`, `last_name`).
The empty `pay_month ... net` group becomes a per-month relation. Result: EMPLOYEE, ATTENDANCE(emp, date), LEAVE(emp, from, ...), SALARY, PAYROLL(emp, month).

### 3.3 Second normal form: no attribute depends on part of a composite key

ATTENDANCE has the composite key (emp_code, att_date). `shift_start`, `department`, `email`... depend on `emp_code` alone, which is *part* of the key:
partial dependency. They move up to EMPLOYEE. Likewise `leave_is_paid` and `leave_quota` depend only on `leave_type`, so they move into LEAVE_TYPE.
All remaining tables then have a **single-column surrogate key**, which makes 2NF automatic for them; the natural keys are kept as `UNIQUE` constraints.

### 3.4 Third normal form: no attribute depends on a non-key attribute

| Transitive dependency found | Resolution |
|---|---|
| emp -> `dept_id` -> `dept_name` | DEPARTMENT table |
| emp -> `designation_id` -> `title` | DESIGNATION table |
| emp -> `shift_id` -> `start_time, end_time, grace_minutes` | SHIFT table |
| emp -> `manager_id` -> manager's name | the manager *is* an employee: recursive FK, no copied name |
| leave -> `leave_type_id` -> `is_paid, annual_quota` | LEAVE_TYPE table |
| leave -> `decided_by` -> approver's name | FK to EMPLOYEE |
| tax -> `fiscal_year` -> `standard_deduction, cess_rate, ...` | STATUTORY_CONFIG + TAX_SLAB |
| payroll -> `salary_id` -> `emp_id` | see 3.6 (kept, and *enforced* by a composite foreign key) |

### 3.5 Functional dependencies per table (proof that each is 3NF, in fact BCNF)

Every determinant below is a candidate key, which is the BCNF condition (and therefore implies 3NF).

| Table | Candidate keys | Non-key attributes depend on... |
|---|---|---|
| department | `dept_id`, `dept_name` | `dept_id -> dept_name` |
| designation | `designation_id`, `title` | - |
| shift | `shift_id`, `shift_name` | `shift_id -> start_time, end_time, grace_minutes` |
| holiday | `holiday_id`, `holiday_date` | `holiday_id -> holiday_name` |
| leave_type | `leave_type_id`, `code`, `type_name` | `leave_type_id -> is_paid, annual_quota` |
| statutory_config | `fiscal_year` | `fiscal_year -> standard_deduction, rebate_threshold, cess_rate, pf_rate, pf_wage_ceiling` |
| tax_slab | `slab_id`, `(fiscal_year, lower_limit)` | `slab_id -> upper_limit, rate_percent` |
| employee | `emp_id`, `emp_code`, `email` | `emp_id -> ` every other column |
| user_account | `emp_id`, `username` | `emp_id -> password_hash, role, is_active, last_login` |
| attendance | `attendance_id`, `(emp_id, att_date)` | `-> check_in, check_out, status, remarks` |
| leave_request | `leave_id` | `leave_id -> emp_id, leave_type_id, dates, status, decided_*` |
| salary | `salary_id`, `(emp_id, effective_from)`, `(salary_id, emp_id)` | `-> basic_pay, hra, other_allowance, effective_to` |
| payroll | `payroll_id`, `(emp_id, pay_month)` | `-> salary_id, working_days, ..., status` |
| audit_log | `audit_id` | `-> table_name, record_id, ...` |

### 3.6 Deliberate, documented deviations (I would rather state these than hide them)

1. **PAYROLL is a snapshot, so it stores derived values** (`working_days`, `days_present`, `basic_earned`, ...). A payslip must not change when someone later
   edits attendance or a salary row; the trigger `trg_payroll_immutable` plus the lock on attendance of finalized months make it a true historical record.
   `gross_earned`, `total_deductions` and `net_pay` are `GENERATED ALWAYS ... STORED` columns, so they can never disagree with their components.
2. **`payroll.emp_id` is redundant with `salary.emp_id`** (via `salary_id`). I keep it because `UNIQUE (emp_id, pay_month)` ("one payslip per employee per month")
   needs it, and I prevent the redundancy from ever becoming an inconsistency with a **composite foreign key** `(salary_id, emp_id) -> salary (salary_id, emp_id)`.
   Test P25 proves a payslip pointing at another employee's salary is refused.
3. **`employee.status` vs `exit_date`** overlap. Both are kept (an `ACTIVE` employee may have a future exit date during a notice period) and
   `CHECK (status <> 'INACTIVE' OR exit_date IS NOT NULL)` stops them contradicting each other.
4. **"Late" and "working days" are not stored.** They are derived on demand from `shift` + `check_in` and from the calendar + `holiday`, so changing a grace period
   or adding a holiday is a one-row change that every report picks up.

## 4. Why this schema suits payroll and attendance logic

| Business rule | Where the schema carries it |
|---|---|
| One attendance record per employee per day | `UNIQUE (emp_id, att_date)` |
| Present records need a check-in; absent records have no times; out after in | `ck_att_times`, `ck_att_order` |
| Pay changes over time and old payslips must stay correct | effective-dated `salary` (`effective_from/to`) + `payroll.salary_id` pointing at the exact structure used |
| One payslip per employee per month, dated the 1st | `UNIQUE (emp_id, pay_month)`, `ck_payroll_month` |
| Net pay can never be negative; totals always add up | `ck_payroll_net`, generated columns |
| A payslip is never edited after finalization | `status` life-cycle `DRAFT -> FINALIZED -> PAID` + trigger (Phase 2) |
| Paid vs unpaid leave, annual quotas | `leave_type.is_paid`, `annual_quota` |
| Tax law changes every budget | `statutory_config` + `tax_slab` rows per fiscal year |
| Who approved what, and who changed what | `leave_request.decided_by`, `audit_log` |
| Mid-month joiners and leavers | `employee.hire_date`, `exit_date` drive pro-rating |

## 5. Assumptions and known limits of the model

* One company, one currency (INR), five-day week (Mon-Fri) plus a holiday table. A different weekly-off pattern would need a `work_calendar` table.
* Leave is in whole days; half-day *leave* is not modelled (half-day *attendance* is).
* One check-in/check-out pair per day (no multiple punches, overtime or shift-crossing-midnight).
* Tax: new regime only, no investment declarations/regime choice per employee, no professional tax or state-wise rules. Those would be additional
  rows/tables, not changes to the five core entities.
* The statutory figures in the sample data are public Budget numbers entered as data; verify them before any real use.
