-- =====================================================================
-- Payroll & Attendance Management System
-- 01_schema.sql  --  FINAL RELATIONAL SCHEMA (Phase 1 design, Phase 2 DDL)
--
-- This is the single schema used unchanged by Phases 2-5. Later phases
-- only ADD behaviour on top of it (functions, triggers, views, indexes,
-- privileges). No table or column defined here is altered afterwards.
--
-- Target DBMS : PostgreSQL 16
-- Normal form : every table is in 3NF (see docs/PHASE1_DESIGN.md).
--               The one deliberate, documented exception is the
--               immutable PAYROLL snapshot, whose derived totals are
--               GENERATED columns so they can never disagree.
-- =====================================================================

CREATE EXTENSION IF NOT EXISTS pgcrypto;   -- bcrypt password hashing (Phase 4)

-- ---------------------------------------------------------------------
-- Reference / lookup tables
-- ---------------------------------------------------------------------
CREATE TABLE department (
    dept_id     integer GENERATED ALWAYS AS IDENTITY,
    dept_name   varchar(60) NOT NULL,
    CONSTRAINT pk_department PRIMARY KEY (dept_id),
    CONSTRAINT uq_department_name UNIQUE (dept_name)
);

CREATE TABLE designation (
    designation_id integer GENERATED ALWAYS AS IDENTITY,
    title          varchar(80) NOT NULL,
    CONSTRAINT pk_designation PRIMARY KEY (designation_id),
    CONSTRAINT uq_designation_title UNIQUE (title)
);

-- A shift defines the expected start time; "late" is derived from it.
CREATE TABLE shift (
    shift_id      integer GENERATED ALWAYS AS IDENTITY,
    shift_name    varchar(40) NOT NULL,
    start_time    time NOT NULL,
    end_time      time NOT NULL,
    grace_minutes smallint NOT NULL DEFAULT 15,
    CONSTRAINT pk_shift PRIMARY KEY (shift_id),
    CONSTRAINT uq_shift_name UNIQUE (shift_name),
    CONSTRAINT ck_shift_times CHECK (end_time > start_time),
    CONSTRAINT ck_shift_grace CHECK (grace_minutes BETWEEN 0 AND 120)
);

CREATE TABLE holiday (
    holiday_id   integer GENERATED ALWAYS AS IDENTITY,
    holiday_date date NOT NULL,
    holiday_name varchar(80) NOT NULL,
    CONSTRAINT pk_holiday PRIMARY KEY (holiday_id),
    CONSTRAINT uq_holiday_date UNIQUE (holiday_date)
);

CREATE TABLE leave_type (
    leave_type_id integer GENERATED ALWAYS AS IDENTITY,
    code          varchar(5)  NOT NULL,
    type_name     varchar(40) NOT NULL,
    is_paid       boolean     NOT NULL,
    annual_quota  numeric(4,1),            -- NULL = unlimited (e.g. leave without pay)
    CONSTRAINT pk_leave_type PRIMARY KEY (leave_type_id),
    CONSTRAINT uq_leave_type_code UNIQUE (code),
    CONSTRAINT uq_leave_type_name UNIQUE (type_name),
    CONSTRAINT ck_leave_type_quota CHECK (annual_quota IS NULL OR annual_quota > 0)
);

-- Statutory parameters are data, not code: one row per fiscal year.
CREATE TABLE statutory_config (
    fiscal_year        varchar(7)   NOT NULL,          -- e.g. '2026-27' (Apr-Mar)
    standard_deduction numeric(12,2) NOT NULL,
    rebate_threshold   numeric(14,2) NOT NULL,         -- taxable income up to this => nil tax
    cess_rate          numeric(5,4)  NOT NULL,         -- 0.0400 = 4 %
    pf_rate            numeric(5,4)  NOT NULL,         -- employee PF share
    pf_wage_ceiling    numeric(12,2) NOT NULL,         -- monthly basic cap for PF
    CONSTRAINT pk_statutory_config PRIMARY KEY (fiscal_year),
    CONSTRAINT ck_stat_fy   CHECK (fiscal_year ~ '^[0-9]{4}-[0-9]{2}$'),
    CONSTRAINT ck_stat_sd   CHECK (standard_deduction >= 0),
    CONSTRAINT ck_stat_reb  CHECK (rebate_threshold >= 0),
    CONSTRAINT ck_stat_cess CHECK (cess_rate BETWEEN 0 AND 1),
    CONSTRAINT ck_stat_pf   CHECK (pf_rate BETWEEN 0 AND 1),
    CONSTRAINT ck_stat_pfc  CHECK (pf_wage_ceiling > 0)
);

CREATE TABLE tax_slab (
    slab_id      integer GENERATED ALWAYS AS IDENTITY,
    fiscal_year  varchar(7)    NOT NULL,
    lower_limit  numeric(14,2) NOT NULL,
    upper_limit  numeric(14,2),                        -- NULL = open-ended top slab
    rate_percent numeric(5,2)  NOT NULL,
    CONSTRAINT pk_tax_slab PRIMARY KEY (slab_id),
    CONSTRAINT fk_tax_slab_fy FOREIGN KEY (fiscal_year) REFERENCES statutory_config (fiscal_year),
    CONSTRAINT uq_tax_slab UNIQUE (fiscal_year, lower_limit),
    CONSTRAINT ck_tax_slab_lower CHECK (lower_limit >= 0),
    CONSTRAINT ck_tax_slab_upper CHECK (upper_limit IS NULL OR upper_limit > lower_limit),
    CONSTRAINT ck_tax_slab_rate  CHECK (rate_percent BETWEEN 0 AND 100)
);

-- ---------------------------------------------------------------------
-- Core entity 1 : EMPLOYEE
-- ---------------------------------------------------------------------
CREATE TABLE employee (
    emp_id         integer GENERATED ALWAYS AS IDENTITY,
    emp_code       varchar(10)  NOT NULL,
    first_name     varchar(50)  NOT NULL,
    last_name      varchar(50)  NOT NULL,
    email          varchar(120) NOT NULL,
    phone          varchar(15),
    hire_date      date         NOT NULL,
    exit_date      date,
    status         varchar(10)  NOT NULL DEFAULT 'ACTIVE',
    dept_id        integer      NOT NULL,
    designation_id integer      NOT NULL,
    shift_id       integer      NOT NULL,
    manager_id     integer,
    CONSTRAINT pk_employee PRIMARY KEY (emp_id),
    CONSTRAINT uq_employee_code  UNIQUE (emp_code),
    CONSTRAINT uq_employee_email UNIQUE (email),
    CONSTRAINT fk_employee_dept        FOREIGN KEY (dept_id)        REFERENCES department (dept_id),
    CONSTRAINT fk_employee_designation FOREIGN KEY (designation_id) REFERENCES designation (designation_id),
    CONSTRAINT fk_employee_shift       FOREIGN KEY (shift_id)       REFERENCES shift (shift_id),
    CONSTRAINT fk_employee_manager     FOREIGN KEY (manager_id)     REFERENCES employee (emp_id),
    CONSTRAINT ck_emp_code    CHECK (emp_code ~ '^EMP[0-9]{3,6}$'),
    CONSTRAINT ck_emp_email   CHECK (email LIKE '%_@_%._%'),
    CONSTRAINT ck_emp_phone   CHECK (phone IS NULL OR phone ~ '^[0-9+ -]{7,15}$'),
    CONSTRAINT ck_emp_status  CHECK (status IN ('ACTIVE', 'INACTIVE')),
    CONSTRAINT ck_emp_exit    CHECK (exit_date IS NULL OR exit_date >= hire_date),
    CONSTRAINT ck_emp_inactive_has_exit CHECK (status <> 'INACTIVE' OR exit_date IS NOT NULL),
    CONSTRAINT ck_emp_not_own_manager   CHECK (manager_id IS NULL OR manager_id <> emp_id)
);

-- Login identity, 1:1 with employee (HR_ADMIN or EMPLOYEE).
CREATE TABLE user_account (
    emp_id        integer     NOT NULL,
    username      varchar(40) NOT NULL,
    password_hash text        NOT NULL,
    role          varchar(10) NOT NULL,
    is_active     boolean     NOT NULL DEFAULT true,
    last_login    timestamptz,
    CONSTRAINT pk_user_account PRIMARY KEY (emp_id),
    CONSTRAINT fk_user_account_emp FOREIGN KEY (emp_id) REFERENCES employee (emp_id) ON DELETE CASCADE,
    CONSTRAINT uq_user_account_username UNIQUE (username),
    CONSTRAINT ck_user_account_role CHECK (role IN ('HR_ADMIN', 'EMPLOYEE')),
    CONSTRAINT ck_user_account_username CHECK (username ~ '^[a-z0-9_.]{3,40}$')
);

-- ---------------------------------------------------------------------
-- Core entity 2 : ATTENDANCE   (one row per employee per working day)
-- ---------------------------------------------------------------------
CREATE TABLE attendance (
    attendance_id bigint  GENERATED ALWAYS AS IDENTITY,
    emp_id        integer NOT NULL,
    att_date      date    NOT NULL,
    check_in      time,
    check_out     time,
    status        varchar(10) NOT NULL,
    remarks       varchar(200),
    CONSTRAINT pk_attendance PRIMARY KEY (attendance_id),
    CONSTRAINT fk_attendance_emp FOREIGN KEY (emp_id) REFERENCES employee (emp_id),
    CONSTRAINT uq_attendance_emp_date UNIQUE (emp_id, att_date),       -- no duplicate entry
    CONSTRAINT ck_att_status CHECK (status IN ('PRESENT', 'HALF_DAY', 'ABSENT')),
    CONSTRAINT ck_att_times  CHECK (
        (status = 'ABSENT' AND check_in IS NULL AND check_out IS NULL)
        OR (status IN ('PRESENT', 'HALF_DAY') AND check_in IS NOT NULL)),
    CONSTRAINT ck_att_order  CHECK (check_out IS NULL OR check_in IS NULL OR check_out > check_in)
);

-- ---------------------------------------------------------------------
-- Core entity 3 : LEAVE  (leave_request)
-- ---------------------------------------------------------------------
CREATE TABLE leave_request (
    leave_id      integer GENERATED ALWAYS AS IDENTITY,
    emp_id        integer NOT NULL,
    leave_type_id integer NOT NULL,
    start_date    date    NOT NULL,
    end_date      date    NOT NULL,
    reason        varchar(200),
    status        varchar(10) NOT NULL DEFAULT 'PENDING',
    applied_on    timestamptz NOT NULL DEFAULT now(),
    decided_by    integer,
    decided_on    timestamptz,
    CONSTRAINT pk_leave_request PRIMARY KEY (leave_id),
    CONSTRAINT fk_leave_emp     FOREIGN KEY (emp_id)        REFERENCES employee (emp_id),
    CONSTRAINT fk_leave_type    FOREIGN KEY (leave_type_id) REFERENCES leave_type (leave_type_id),
    CONSTRAINT fk_leave_decider FOREIGN KEY (decided_by)    REFERENCES employee (emp_id),
    CONSTRAINT ck_leave_status  CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'CANCELLED')),
    CONSTRAINT ck_leave_dates   CHECK (end_date >= start_date),
    CONSTRAINT ck_leave_length  CHECK (end_date - start_date <= 90),
    CONSTRAINT ck_leave_decided CHECK (status NOT IN ('APPROVED', 'REJECTED')
                                       OR (decided_by IS NOT NULL AND decided_on IS NOT NULL)),
    CONSTRAINT ck_leave_pending CHECK (status <> 'PENDING' OR decided_by IS NULL)
);

-- ---------------------------------------------------------------------
-- Core entity 4 : SALARY  (monthly salary structure, effective-dated)
-- ---------------------------------------------------------------------
CREATE TABLE salary (
    salary_id       integer GENERATED ALWAYS AS IDENTITY,
    emp_id          integer       NOT NULL,
    basic_pay       numeric(12,2) NOT NULL,
    hra             numeric(12,2) NOT NULL DEFAULT 0,
    other_allowance numeric(12,2) NOT NULL DEFAULT 0,
    effective_from  date NOT NULL,
    effective_to    date,                          -- NULL = currently in force
    CONSTRAINT pk_salary PRIMARY KEY (salary_id),
    CONSTRAINT fk_salary_emp FOREIGN KEY (emp_id) REFERENCES employee (emp_id),
    CONSTRAINT uq_salary_emp_from UNIQUE (emp_id, effective_from),
    CONSTRAINT uq_salary_id_emp   UNIQUE (salary_id, emp_id),      -- target of payroll's composite FK
    CONSTRAINT ck_salary_basic  CHECK (basic_pay > 0),
    CONSTRAINT ck_salary_hra    CHECK (hra >= 0),
    CONSTRAINT ck_salary_allow  CHECK (other_allowance >= 0),
    CONSTRAINT ck_salary_period CHECK (effective_to IS NULL OR effective_to >= effective_from)
);

-- ---------------------------------------------------------------------
-- Core entity 5 : PAYROLL  (one immutable record per employee per month)
-- Totals are GENERATED so gross/deductions/net can never be inconsistent.
-- ---------------------------------------------------------------------
CREATE TABLE payroll (
    payroll_id       bigint  GENERATED ALWAYS AS IDENTITY,
    emp_id           integer NOT NULL,
    salary_id        integer NOT NULL,             -- structure used for this month
    pay_month        date    NOT NULL,             -- always the 1st of the month
    working_days     smallint     NOT NULL,        -- working days in the whole month
    days_present     numeric(4,1) NOT NULL DEFAULT 0,
    paid_leave_days  numeric(4,1) NOT NULL DEFAULT 0,
    lop_days         numeric(4,1) NOT NULL DEFAULT 0,   -- loss-of-pay days
    basic_earned     numeric(12,2) NOT NULL,
    hra_earned       numeric(12,2) NOT NULL,
    allowance_earned numeric(12,2) NOT NULL,
    gross_earned     numeric(12,2) GENERATED ALWAYS AS
                     (basic_earned + hra_earned + allowance_earned) STORED,
    pf_deduction     numeric(12,2) NOT NULL DEFAULT 0,
    tax_deduction    numeric(12,2) NOT NULL DEFAULT 0,
    other_deductions numeric(12,2) NOT NULL DEFAULT 0,
    total_deductions numeric(12,2) GENERATED ALWAYS AS
                     (pf_deduction + tax_deduction + other_deductions) STORED,
    net_pay          numeric(12,2) GENERATED ALWAYS AS
                     (basic_earned + hra_earned + allowance_earned
                      - pf_deduction - tax_deduction - other_deductions) STORED,
    status           varchar(10) NOT NULL DEFAULT 'DRAFT',
    generated_on     timestamptz NOT NULL DEFAULT now(),
    finalized_on     timestamptz,
    paid_on          date,
    CONSTRAINT pk_payroll PRIMARY KEY (payroll_id),
    CONSTRAINT fk_payroll_emp    FOREIGN KEY (emp_id)    REFERENCES employee (emp_id),
    -- composite FK: the salary structure used MUST belong to the same employee
    CONSTRAINT fk_payroll_salary FOREIGN KEY (salary_id, emp_id) REFERENCES salary (salary_id, emp_id),
    CONSTRAINT uq_payroll_emp_month UNIQUE (emp_id, pay_month),
    CONSTRAINT ck_payroll_month   CHECK (EXTRACT(DAY FROM pay_month) = 1),
    CONSTRAINT ck_payroll_wd      CHECK (working_days BETWEEN 0 AND 31),
    CONSTRAINT ck_payroll_days    CHECK (days_present >= 0 AND paid_leave_days >= 0 AND lop_days >= 0
                                         AND days_present + paid_leave_days + lop_days <= working_days),
    CONSTRAINT ck_payroll_earned  CHECK (basic_earned >= 0 AND hra_earned >= 0 AND allowance_earned >= 0),
    CONSTRAINT ck_payroll_deduct  CHECK (pf_deduction >= 0 AND tax_deduction >= 0 AND other_deductions >= 0),
    CONSTRAINT ck_payroll_net     CHECK (net_pay >= 0),
    CONSTRAINT ck_payroll_status  CHECK (status IN ('DRAFT', 'FINALIZED', 'PAID')),
    CONSTRAINT ck_payroll_final   CHECK (status = 'DRAFT' OR finalized_on IS NOT NULL),
    CONSTRAINT ck_payroll_paid    CHECK (status <> 'PAID' OR paid_on IS NOT NULL)
);

-- ---------------------------------------------------------------------
-- Append-only audit trail for sensitive tables (filled by triggers)
-- ---------------------------------------------------------------------
CREATE TABLE audit_log (
    audit_id    bigint GENERATED ALWAYS AS IDENTITY,
    table_name  varchar(40) NOT NULL,
    record_id   text        NOT NULL,
    action      varchar(6)  NOT NULL,
    changed_by  text        NOT NULL,       -- database role in effect
    app_user_id integer,                    -- employee id of the signed-in app user
    changed_at  timestamptz NOT NULL DEFAULT now(),
    old_data    jsonb,
    new_data    jsonb,
    CONSTRAINT pk_audit_log PRIMARY KEY (audit_id),
    CONSTRAINT ck_audit_action CHECK (action IN ('INSERT', 'UPDATE', 'DELETE'))
);
