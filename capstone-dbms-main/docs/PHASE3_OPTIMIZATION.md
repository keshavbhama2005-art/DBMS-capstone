# Phase 3 - Index optimization: execution plans before / after

*Measured on PostgreSQL 16.15 (Ubuntu 16.15-0ubuntu0.24.04.1); run 2026-11-25 18:24. Median of 7 timed `EXPLAIN (ANALYZE, BUFFERS)` runs after a warm-up; tables were `VACUUM (ANALYZE)`d in both states.*

## Why a scaled dataset

The Phase 2 sample data has 13 employees and about 750 attendance rows. At that size PostgreSQL correctly prefers a sequential scan (reading 6 pages is cheaper than walking an index), so an index cannot show a benefit. To measure the effect honestly, `scripts/benchmark_indexes.py` builds a **scaled copy of the identical Phase 1 schema** in a separate database and runs the **same report SQL** against it:

| Table | Rows |
|---|---:|
| employee | 1,500 |
| attendance | 783,000 |
| leave_request | 15,000 |
| payroll | 36,000 |

Index sizes: attendance table 51 MB; `ix_attendance_date_cover` 30 MB; `ix_leave_approved_range` 480 kB; `ix_payroll_month` 1768 kB.

## Results

| Report query | Before (ms) | After (ms) | Speed-up | Buffers before -> after | Plan after |
|---|---:|---:|---:|---|---|
| Q1 Late-marks report (one month, all employees) | 28.9 | 19.7 | **1.5x** | 37,542 -> 191 | Index Only Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department |
| Q2 Late-marks detail list (one week) | 5.8 | 4.6 | **1.3x** | 12,024 -> 127 | Index Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department |
| Q3 Payroll register / salary slips for one month | 3.2 | 2.1 | **1.5x** | 691 -> 77 | Index Scan on payroll, Seq Scan on employee, Seq Scan on department, Seq Scan on designation, Seq Scan on salary |
| Q4 Monthly attendance summary (one month, all employees) | 1127.9 | 120.9 | **9.3x** | 301,427 -> 41,309 | Index Scan on employee, Index Scan on department, Index Scan on shift, Index Scan on uq_attendance_emp_date, Index Scan on ix_leave_approved_range, Index Scan on leave_type, Bitmap Heap Scan on attendance, Bitmap Heap Scan on leave_request, Seq Scan on holiday |

Indexes created by `sql/06_indexes.sql` that these reports use: `ix_attendance_date_cover (att_date) INCLUDE (emp_id, status, check_in)`, `ix_leave_approved_range (emp_id, start_date, end_date) WHERE status = 'APPROVED'`, `ix_payroll_month (pay_month) INCLUDE (emp_id, status, net_pay)`.

## Q1 Late-marks report (one month, all employees)

`SELECT * FROM rpt_late_marks_summary(DATE '2026-03-01', DATE '2026-03-31')`

att_date range over the whole attendance table; the unique (emp_id, att_date) index cannot help because the filter is on date alone.

**Before** - median 28.9 ms (min 28.1, max 33.4); scans: Index Scan on uq_attendance_emp_date, Bitmap Heap Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department

```
Sort (actual time=27.945..27.999 rows=1456 loops=1)
  Sort Key: (count(*)) DESC, (("*SELECT*".emp_code)::character varying)
  Sort Method: quicksort  Memory: 181kB
  Buffers: shared hit=37542
  ->  HashAggregate (actual time=26.854..27.350 rows=1456 loops=1)
        Group Key: "*SELECT*".emp_id, ("*SELECT*".emp_code)::character varying, "*SELECT*"."?column?", "*SELECT*".dept_name
        Batches: 1  Memory Usage: 833kB
        Buffers: shared hit=37542
        ->  Subquery Scan on "*SELECT*" (actual time=24.697..25.401 rows=5320 loops=1)
              Buffers: shared hit=37542
              ->  Sort (actual time=24.696..24.915 rows=5320 loops=1)
                    Sort Key: a.att_date, e.emp_code
                    Sort Method: quicksort  Memory: 612kB
                    Buffers: shared hit=37542
                    ->  Nested Loop (actual time=0.035..22.021 rows=5320 loops=1)
                          Join Filter: (a.check_in > (s.start_time + make_interval(0, 0, 0, 0, 0, (s.grace_minutes)::integer, '0'::double precision)))
                          Rows Removed by Join Filter: 27680
                          Buffers: shared hit=37542
                          ->  Hash Join (actual time=0.017..0.681 rows=1500 loops=1)
                                Hash Cond: (e.dept_id = d.dept_id)
                                Buffers: shared hit=24
                                ->  Hash Join (actual time=0.007..0.419 rows=1500 loops=1)
                                      Hash Cond: (e.shift_id = s.shift_id)
                                      Buffers: shared hit=23
                                      ->  Seq Scan on employee e (actual time=0.002..0.120 rows=1500 loops=1)
                                            Buffers: shared hit=22
                                      ->  Hash (actual time=0.003..0.003 rows=3 loops=1)
                                            Buckets: 1024  Batches: 1  Memory Usage: 9kB
                                            Buffers: shared hit=1
                                            ->  Seq Scan on shift s (actual time=0.001..0.002 rows=3 loops=1)
                                                  Buffers: shared hit=1
                                ->  Hash (actual time=0.008..0.008 rows=12 loops=1)
                                      Buckets: 1024  Batches: 1  Memory Usage: 9kB
                                      Buffers: shared hit=1
                                      ->  Seq Scan on department d (actual time=0.003..0.004 rows=12 loops=1)
                                            Buffers: shared hit=1
                          ->  Bitmap Heap Scan on attendance a (actual time=0.004..0.011 rows=22 loops=1500)
                                Recheck Cond: ((emp_id = e.emp_id) AND (att_date >= '2026-03-01'::date) AND (att_date <= '2026-03-31'::date))
                                Filter: ((status)::text <> 'ABSENT'::text)
                                Heap Blocks: exact=33000
                                Buffers: shared hit=37518
                                ->  Bitmap Index Scan on uq_attendance_emp_date (actual time=0.003..0.003 rows=22 loops=1500)
                                      Index Cond: ((emp_id = e.emp_id) AND (att_date >= '2026-03-01'::date) AND (att_date <= '2026-03-31'::date))
                                      Buffers: shared hit=4518
Planning:
  Buffers: shared hit=1
Planning Time: 0.414 ms
Execution Time: 28.086 ms
```

**After** - median 19.7 ms (min 19.6, max 22.7); scans: Index Only Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department

```
Sort (actual time=19.465..19.528 rows=1456 loops=1)
  Sort Key: (count(*)) DESC, (("*SELECT*".emp_code)::character varying)
  Sort Method: quicksort  Memory: 181kB
  Buffers: shared hit=191
  ->  HashAggregate (actual time=18.244..18.814 rows=1456 loops=1)
        Group Key: "*SELECT*".emp_id, ("*SELECT*".emp_code)::character varying, "*SELECT*"."?column?", "*SELECT*".dept_name
        Batches: 1  Memory Usage: 1169kB
        Buffers: shared hit=191
        ->  Subquery Scan on "*SELECT*" (actual time=16.119..16.781 rows=5320 loops=1)
              Buffers: shared hit=191
              ->  Sort (actual time=16.117..16.306 rows=5320 loops=1)
                    Sort Key: a.att_date, e.emp_code
                    Sort Method: quicksort  Memory: 612kB
                    Buffers: shared hit=191
                    ->  Hash Join (actual time=0.448..13.688 rows=5320 loops=1)
                          Hash Cond: (e.dept_id = d.dept_id)
                          Buffers: shared hit=191
                          ->  Hash Join (actual time=0.432..11.911 rows=5320 loops=1)
                                Hash Cond: (e.shift_id = s.shift_id)
                                Join Filter: (a.check_in > (s.start_time + make_interval(0, 0, 0, 0, 0, (s.grace_minutes)::integer, '0'::double precision)))
                                Rows Removed by Join Filter: 27680
                                Buffers: shared hit=190
                                ->  Hash Join (actual time=0.424..7.677 rows=33000 loops=1)
                                      Hash Cond: (a.emp_id = e.emp_id)
                                      Buffers: shared hit=189
                                      ->  Index Only Scan using ix_attendance_date_cover on attendance a (actual time=0.009..3.087 rows=33000 loops=1)
                                            Index Cond: ((att_date >= '2026-03-01'::date) AND (att_date <= '2026-03-31'::date))
                                            Filter: ((status)::text <> 'ABSENT'::text)
                                            Heap Fetches: 0
                                            Buffers: shared hit=167
                                      ->  Hash (actual time=0.411..0.412 rows=1500 loops=1)
                                            Buckets: 2048  Batches: 1  Memory Usage: 122kB
                                            Buffers: shared hit=22
                                            ->  Seq Scan on employee e (actual time=0.003..0.163 rows=1500 loops=1)
                                                  Buffers: shared hit=22
                                ->  Hash (actual time=0.003..0.003 rows=3 loops=1)
                                      Buckets: 1024  Batches: 1  Memory Usage: 9kB
                                      Buffers: shared hit=1
                                      ->  Seq Scan on shift s (actual time=0.002..0.002 rows=3 loops=1)
                                            Buffers: shared hit=1
                          ->  Hash (actual time=0.009..0.010 rows=12 loops=1)
                                Buckets: 1024  Batches: 1  Memory Usage: 9kB
                                Buffers: shared hit=1
                                ->  Seq Scan on department d (actual time=0.004..0.005 rows=12 loops=1)
                                      Buffers: shared hit=1
Planning:
  Buffers: shared hit=23
Planning Time: 0.587 ms
Execution Time: 19.653 ms
```

## Q2 Late-marks detail list (one week)

`SELECT * FROM rpt_late_marks(DATE '2026-03-09', DATE '2026-03-15')`

Same predicate, narrower range: the more selective the range, the bigger the win.

**Before** - median 5.8 ms (min 5.7, max 6.4); scans: Index Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department

```
Subquery Scan on "*SELECT*" (actual time=5.497..5.668 rows=1275 loops=1)
  Buffers: shared hit=12024
  ->  Sort (actual time=5.496..5.542 rows=1275 loops=1)
        Sort Key: a.att_date, e.emp_code
        Sort Method: quicksort  Memory: 192kB
        Buffers: shared hit=12024
        ->  Nested Loop (actual time=0.023..4.822 rows=1275 loops=1)
              Join Filter: (a.check_in > (s.start_time + make_interval(0, 0, 0, 0, 0, (s.grace_minutes)::integer, '0'::double precision)))
              Rows Removed by Join Filter: 6225
              Buffers: shared hit=12024
              ->  Hash Join (actual time=0.013..0.526 rows=1500 loops=1)
                    Hash Cond: (e.dept_id = d.dept_id)
                    Buffers: shared hit=24
                    ->  Hash Join (actual time=0.005..0.343 rows=1500 loops=1)
                          Hash Cond: (e.shift_id = s.shift_id)
                          Buffers: shared hit=23
                          ->  Seq Scan on employee e (actual time=0.001..0.090 rows=1500 loops=1)
                                Buffers: shared hit=22
                          ->  Hash (actual time=0.002..0.003 rows=3 loops=1)
                                Buckets: 1024  Batches: 1  Memory Usage: 9kB
                                Buffers: shared hit=1
                                ->  Seq Scan on shift s (actual time=0.001..0.001 rows=3 loops=1)
                                      Buffers: shared hit=1
                    ->  Hash (actual time=0.006..0.006 rows=12 loops=1)
                          Buckets: 1024  Batches: 1  Memory Usage: 9kB
                          Buffers: shared hit=1
                          ->  Seq Scan on department d (actual time=0.003..0.004 rows=12 loops=1)
                                Buffers: shared hit=1
              ->  Index Scan using uq_attendance_emp_date on attendance a (actual time=0.001..0.002 rows=5 loops=1500)
                    Index Cond: ((emp_id = e.emp_id) AND (att_date >= '2026-03-09'::date) AND (att_date <= '2026-03-15'::date))
                    Filter: ((status)::text <> 'ABSENT'::text)
                    Buffers: shared hit=12000
Planning:
  Buffers: shared hit=1
Planning Time: 0.295 ms
Execution Time: 5.753 ms
```

**After** - median 4.6 ms (min 4.6, max 5.9); scans: Index Scan on attendance, Seq Scan on employee, Seq Scan on shift, Seq Scan on department

```
Subquery Scan on "*SELECT*" (actual time=4.407..4.578 rows=1275 loops=1)
  Buffers: shared hit=127
  ->  Sort (actual time=4.405..4.451 rows=1275 loops=1)
        Sort Key: a.att_date, e.emp_code
        Sort Method: quicksort  Memory: 192kB
        Buffers: shared hit=127
        ->  Hash Join (actual time=0.456..3.761 rows=1275 loops=1)
              Hash Cond: (e.dept_id = d.dept_id)
              Buffers: shared hit=127
              ->  Hash Join (actual time=0.441..3.319 rows=1275 loops=1)
                    Hash Cond: (e.shift_id = s.shift_id)
                    Join Filter: (a.check_in > (s.start_time + make_interval(0, 0, 0, 0, 0, (s.grace_minutes)::integer, '0'::double precision)))
                    Rows Removed by Join Filter: 6225
                    Buffers: shared hit=126
                    ->  Hash Join (actual time=0.434..2.335 rows=7500 loops=1)
                          Hash Cond: (a.emp_id = e.emp_id)
                          Buffers: shared hit=125
                          ->  Index Scan using ix_attendance_date_cover on attendance a (actual time=0.006..0.914 rows=7500 loops=1)
                                Index Cond: ((att_date >= '2026-03-09'::date) AND (att_date <= '2026-03-15'::date))
                                Filter: ((status)::text <> 'ABSENT'::text)
                                Buffers: shared hit=103
                          ->  Hash (actual time=0.424..0.424 rows=1500 loops=1)
                                Buckets: 2048  Batches: 1  Memory Usage: 122kB
                                Buffers: shared hit=22
                                ->  Seq Scan on employee e (actual time=0.001..0.156 rows=1500 loops=1)
                                      Buffers: shared hit=22
                    ->  Hash (actual time=0.002..0.003 rows=3 loops=1)
                          Buckets: 1024  Batches: 1  Memory Usage: 9kB
                          Buffers: shared hit=1
                          ->  Seq Scan on shift s (actual time=0.001..0.001 rows=3 loops=1)
                                Buffers: shared hit=1
              ->  Hash (actual time=0.008..0.009 rows=12 loops=1)
                    Buckets: 1024  Batches: 1  Memory Usage: 9kB
                    Buffers: shared hit=1
                    ->  Seq Scan on department d (actual time=0.004..0.005 rows=12 loops=1)
                          Buffers: shared hit=1
Planning:
  Buffers: shared hit=23
Planning Time: 0.439 ms
Execution Time: 4.646 ms
```

## Q3 Payroll register / salary slips for one month

`SELECT emp_code, employee_name, gross_earned, net_pay FROM v_salary_slip WHERE pay_month = DATE '2026-03-01'`

payroll filtered on pay_month only (the unique index starts with emp_id).

**Before** - median 3.2 ms (min 3.1, max 3.6); scans: Seq Scan on payroll, Seq Scan on salary, Seq Scan on employee, Seq Scan on department, Seq Scan on designation

```
Nested Loop (actual time=1.389..3.098 rows=1500 loops=1)
  Buffers: shared hit=691
  ->  Hash Join (actual time=1.387..2.693 rows=1500 loops=1)
        Hash Cond: (e.designation_id = g.designation_id)
        Buffers: shared hit=691
        ->  Hash Join (actual time=1.379..2.532 rows=1500 loops=1)
              Hash Cond: (e.dept_id = d.dept_id)
              Buffers: shared hit=690
              ->  Hash Join (actual time=1.376..2.375 rows=1500 loops=1)
                    Hash Cond: (p.emp_id = e.emp_id)
                    Buffers: shared hit=689
                    ->  Hash Join (actual time=0.917..1.728 rows=1500 loops=1)
                          Hash Cond: (p.salary_id = s.salary_id)
                          Buffers: shared hit=667
                          ->  Seq Scan on payroll p (actual time=0.728..1.292 rows=1500 loops=1)
                                Filter: (pay_month = '2026-03-01'::date)
                                Rows Removed by Filter: 34500
                                Buffers: shared hit=655
                          ->  Hash (actual time=0.185..0.185 rows=1500 loops=1)
                                Buckets: 2048  Batches: 1  Memory Usage: 69kB
                                Buffers: shared hit=12
                                ->  Seq Scan on salary s (actual time=0.003..0.086 rows=1500 loops=1)
                                      Buffers: shared hit=12
                    ->  Hash (actual time=0.457..0.457 rows=1500 loops=1)
                          Buckets: 2048 (originally 1024)  Batches: 1 (originally 1)  Memory Usage: 122kB
                          Buffers: shared hit=22
                          ->  Seq Scan on employee e (actual time=0.001..0.156 rows=1500 loops=1)
                                Buffers: shared hit=22
              ->  Hash (actual time=0.002..0.003 rows=12 loops=1)
                    Buckets: 1024  Batches: 1  Memory Usage: 9kB
                    Buffers: shared hit=1
                    ->  Seq Scan on department d (actual time=0.001..0.001 rows=12 loops=1)
                          Buffers: shared hit=1
        ->  Hash (actual time=0.006..0.006 rows=20 loops=1)
              Buckets: 1024  Batches: 1  Memory Usage: 9kB
              Buffers: shared hit=1
              ->  Seq Scan on designation g (actual time=0.002..0.004 rows=20 loops=1)
                    Buffers: shared hit=1
  ->  Result (actual time=0.000..0.000 rows=1 loops=1500)
Planning:
  Buffers: shared hit=1
Planning Time: 0.358 ms
Execution Time: 3.161 ms
```

**After** - median 2.1 ms (min 2.1, max 2.4); scans: Index Scan on payroll, Seq Scan on employee, Seq Scan on department, Seq Scan on designation, Seq Scan on salary

```
Nested Loop (actual time=0.656..2.049 rows=1500 loops=1)
  Buffers: shared hit=77
  ->  Hash Join (actual time=0.653..1.568 rows=1500 loops=1)
        Hash Cond: (p.salary_id = s.salary_id)
        Buffers: shared hit=77
        ->  Hash Join (actual time=0.456..1.201 rows=1500 loops=1)
              Hash Cond: (e.designation_id = g.designation_id)
              Buffers: shared hit=65
              ->  Hash Join (actual time=0.450..1.039 rows=1500 loops=1)
                    Hash Cond: (e.dept_id = d.dept_id)
                    Buffers: shared hit=64
                    ->  Hash Join (actual time=0.446..0.865 rows=1500 loops=1)
                          Hash Cond: (p.emp_id = e.emp_id)
                          Buffers: shared hit=63
                          ->  Index Scan using ix_payroll_month on payroll p (actual time=0.006..0.147 rows=1500 loops=1)
                                Index Cond: (pay_month = '2026-03-01'::date)
                                Buffers: shared hit=41
                          ->  Hash (actual time=0.436..0.436 rows=1500 loops=1)
                                Buckets: 2048  Batches: 1  Memory Usage: 122kB
                                Buffers: shared hit=22
                                ->  Seq Scan on employee e (actual time=0.002..0.162 rows=1500 loops=1)
                                      Buffers: shared hit=22
                    ->  Hash (actual time=0.003..0.003 rows=12 loops=1)
                          Buckets: 1024  Batches: 1  Memory Usage: 9kB
                          Buffers: shared hit=1
                          ->  Seq Scan on department d (actual time=0.001..0.001 rows=12 loops=1)
                                Buffers: shared hit=1
              ->  Hash (actual time=0.004..0.005 rows=20 loops=1)
                    Buckets: 1024  Batches: 1  Memory Usage: 9kB
                    Buffers: shared hit=1
                    ->  Seq Scan on designation g (actual time=0.001..0.003 rows=20 loops=1)
                          Buffers: shared hit=1
        ->  Hash (actual time=0.195..0.195 rows=1500 loops=1)
              Buckets: 2048  Batches: 1  Memory Usage: 69kB
              Buffers: shared hit=12
              ->  Seq Scan on salary s (actual time=0.005..0.092 rows=1500 loops=1)
                    Buffers: shared hit=12
  ->  Result (actual time=0.000..0.000 rows=1 loops=1500)
Planning:
  Buffers: shared hit=29
Planning Time: 0.551 ms
Execution Time: 2.124 ms
```

## Q4 Monthly attendance summary (one month, all employees)

`SELECT * FROM rpt_monthly_attendance_summary(DATE '2026-03-01')`

per-employee LATERAL lookups into attendance (unique index, unchanged) and into approved leave (new partial index).

**Before** - median 1127.9 ms (min 1025.3, max 1168.6); scans: Index Scan on employee, Index Scan on department, Index Scan on shift, Index Scan on uq_attendance_emp_date, Index Scan on leave_type, Bitmap Heap Scan on attendance, Seq Scan on leave_request, Seq Scan on holiday

```
Subquery Scan on "*SELECT*" (actual time=1.032..1128.976 rows=1500 loops=1)
  Buffers: shared hit=301427
  ->  Nested Loop Left Join (actual time=1.031..1127.843 rows=1500 loops=1)
        Buffers: shared hit=301427
        ->  Nested Loop Left Join (actual time=0.062..66.134 rows=1500 loops=1)
              Buffers: shared hit=43547
              ->  Nested Loop (actual time=0.020..10.912 rows=1500 loops=1)
                    Buffers: shared hit=6029
                    ->  Nested Loop (actual time=0.017..7.900 rows=1500 loops=1)
                          Buffers: shared hit=3029
                          ->  Index Scan using uq_employee_code on employee e (actual time=0.012..2.854 rows=1500 loops=1)
                                Filter: (((exit_date IS NULL) OR (exit_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date)) AND (hire_date <= ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon -1 days'::interval))::date))
                                Buffers: shared hit=29
                          ->  Index Scan using pk_department on department d (actual time=0.002..0.002 rows=1 loops=1500)
                                Index Cond: (dept_id = e.dept_id)
                                Buffers: shared hit=3000
                    ->  Index Scan using pk_shift on shift s (actual time=0.001..0.001 rows=1 loops=1500)
                          Index Cond: (shift_id = e.shift_id)
                          Buffers: shared hit=3000
              ->  Aggregate (actual time=0.035..0.035 rows=1 loops=1500)
                    Buffers: shared hit=37518
                    ->  Bitmap Heap Scan on attendance x (actual time=0.011..0.026 rows=22 loops=1500)
                          Recheck Cond: ((emp_id = e.emp_id) AND (att_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND (att_date < ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon'::interval))::date))
                          Heap Blocks: exact=33000
                          Buffers: shared hit=37518
                          ->  Bitmap Index Scan on uq_attendance_emp_date (actual time=0.008..0.008 rows=22 loops=1500)
                                Index Cond: ((emp_id = e.emp_id) AND (att_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND (att_date < ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon'::interval))::date))
                                Buffers: shared hit=4518
        ->  Aggregate (actual time=0.653..0.653 rows=1 loops=1500)
              Buffers: shared hit=257876
              ->  Sort (actual time=0.651..0.651 rows=0 loops=1500)
                    Sort Key: g.d
                    Sort Method: quicksort  Memory: 25kB
                    Buffers: shared hit=257876
                    ->  Nested Loop Anti Join (actual time=0.514..0.649 rows=0 loops=1500)
                          Join Filter: (h.holiday_date = (g.d)::date)
                          Buffers: shared hit=257876
                          ->  Nested Loop (actual time=0.513..0.648 rows=0 loops=1500)
                                Buffers: shared hit=257876
                                ->  Nested Loop (actual time=0.511..0.646 rows=0 loops=1500)
                                      Buffers: shared hit=257876
                                      ->  Seq Scan on leave_request l (actual time=0.510..0.644 rows=0 loops=1500)
                                            Filter: ((emp_id = e.emp_id) AND ((status)::text = 'APPROVED'::text) AND (end_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND (start_date <= ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon -1 days'::interval))::date))
                                            Rows Removed by Filter: 15000
                                            Buffers: shared hit=256500
                                      ->  Index Scan using pk_leave_type on leave_type lt (actual time=0.002..0.002 rows=1 loops=688)
                                            Index Cond: (leave_type_id = l.leave_type_id)
                                            Buffers: shared hit=1376
                                ->  Function Scan on generate_series g (actual time=0.003..0.003 rows=1 loops=688)
                                      Filter: (EXTRACT(isodow FROM d) < '6'::numeric)
                          ->  Seq Scan on holiday h (actual time=0.000..0.000 rows=0 loops=688)
Planning:
  Buffers: shared hit=3
Planning Time: 0.928 ms
Execution Time: 1129.341 ms
```

**After** - median 120.9 ms (min 116.3, max 143.9); scans: Index Scan on employee, Index Scan on department, Index Scan on shift, Index Scan on uq_attendance_emp_date, Index Scan on ix_leave_approved_range, Index Scan on leave_type, Bitmap Heap Scan on attendance, Bitmap Heap Scan on leave_request, Seq Scan on holiday

```
Subquery Scan on "*SELECT*" (actual time=26.765..113.535 rows=1500 loops=1)
  Buffers: shared hit=41309
  ->  Nested Loop Left Join (actual time=26.724..113.295 rows=1500 loops=1)
        Buffers: shared hit=41309
        ->  Nested Loop Left Join (actual time=26.202..59.838 rows=1500 loops=1)
              Buffers: shared hit=37577
              ->  Nested Loop (actual time=26.113..28.263 rows=1500 loops=1)
                    Buffers: shared hit=59
                    ->  Nested Loop (actual time=26.098..27.732 rows=1500 loops=1)
                          Buffers: shared hit=53
                          ->  Index Scan using uq_employee_code on employee e (actual time=26.043..27.064 rows=1500 loops=1)
                                Filter: (((exit_date IS NULL) OR (exit_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date)) AND (hire_date <= ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon -1 days'::interval))::date))
                                Buffers: shared hit=29
                          ->  Memoize (actual time=0.000..0.000 rows=1 loops=1500)
                                Cache Key: e.dept_id
                                Cache Mode: logical
                                Hits: 1488  Misses: 12  Evictions: 0  Overflows: 0  Memory Usage: 2kB
                                Buffers: shared hit=24
                                ->  Index Scan using pk_department on department d (actual time=0.003..0.003 rows=1 loops=12)
                                      Index Cond: (dept_id = e.dept_id)
                                      Buffers: shared hit=24
                    ->  Memoize (actual time=0.000..0.000 rows=1 loops=1500)
                          Cache Key: e.shift_id
                          Cache Mode: logical
                          Hits: 1497  Misses: 3  Evictions: 0  Overflows: 0  Memory Usage: 1kB
                          Buffers: shared hit=6
                          ->  Index Scan using pk_shift on shift s (actual time=0.004..0.004 rows=1 loops=3)
                                Index Cond: (shift_id = e.shift_id)
                                Buffers: shared hit=6
              ->  Aggregate (actual time=0.021..0.021 rows=1 loops=1500)
                    Buffers: shared hit=37518
                    ->  Bitmap Heap Scan on attendance x (actual time=0.006..0.016 rows=22 loops=1500)
                          Recheck Cond: ((emp_id = e.emp_id) AND (att_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND (att_date < ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon'::interval))::date))
                          Heap Blocks: exact=33000
                          Buffers: shared hit=37518
                          ->  Bitmap Index Scan on uq_attendance_emp_date (actual time=0.004..0.004 rows=22 loops=1500)
                                Index Cond: ((emp_id = e.emp_id) AND (att_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND (att_date < ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon'::interval))::date))
                                Buffers: shared hit=4518
        ->  Aggregate (actual time=0.004..0.004 rows=1 loops=1500)
              Buffers: shared hit=3728
              ->  Sort (actual time=0.004..0.004 rows=0 loops=1500)
                    Sort Key: g.d
                    Sort Method: quicksort  Memory: 25kB
                    Buffers: shared hit=3728
                    ->  Hash Anti Join (actual time=0.003..0.004 rows=0 loops=1500)
                          Hash Cond: ((g.d)::date = h.holiday_date)
                          Buffers: shared hit=3728
                          ->  Nested Loop (actual time=0.003..0.003 rows=0 loops=1500)
                                Buffers: shared hit=3728
                                ->  Nested Loop (actual time=0.002..0.002 rows=0 loops=1500)
                                      Buffers: shared hit=3728
                                      ->  Bitmap Heap Scan on leave_request l (actual time=0.002..0.002 rows=0 loops=1500)
                                            Recheck Cond: ((emp_id = e.emp_id) AND (start_date <= ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon -1 days'::interval))::date) AND (end_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date) AND ((status)::text = 'APPROVED'::text))
                                            Heap Blocks: exact=688
                                            Buffers: shared hit=3722
                                            ->  Bitmap Index Scan on ix_leave_approved_range (actual time=0.001..0.001 rows=0 loops=1500)
                                                  Index Cond: ((emp_id = e.emp_id) AND (start_date <= ((date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone) + '1 mon -1 days'::interval))::date) AND (end_date >= (date_trunc('month'::text, ('2026-03-01'::date)::timestamp with time zone))::date))
                                                  Buffers: shared hit=3034
                                      ->  Memoize (actual time=0.000..0.000 rows=1 loops=688)
                                            Cache Key: l.leave_type_id
                                            Cache Mode: logical
                                            Hits: 685  Misses: 3  Evictions: 0  Overflows: 0  Memory Usage: 1kB
                                            Buffers: shared hit=6
                                            ->  Index Scan using pk_leave_type on leave_type lt (actual time=0.003..0.003 rows=1 loops=3)
                                                  Index Cond: (leave_type_id = l.leave_type_id)
                                                  Buffers: shared hit=6
                                ->  Function Scan on generate_series g (actual time=0.001..0.001 rows=1 loops=688)
                                      Filter: (EXTRACT(isodow FROM d) < '6'::numeric)
                          ->  Hash (actual time=0.002..0.003 rows=0 loops=1)
                                Buckets: 1024  Batches: 1  Memory Usage: 8kB
                                ->  Seq Scan on holiday h (actual time=0.001..0.001 rows=0 loops=1)
Planning:
  Buffers: shared hit=11
Planning Time: 1.133 ms
Execution Time: 117.390 ms
```

## Reading the results

* **Q3 was fixed by a query rewrite, not only by an index.** The first benchmark run exposed that `v_salary_slip` computed fiscal-year-to-date totals with a window function, which aggregates every payroll row before the month filter is applied: 194 ms for one month's register. Replacing it with a per-row LATERAL lookup (see `sql/05_reports.sql`) brought the same report to about 4.6 ms *before* any Phase 3 index (about 40x), and `ix_payroll_month` then adds the further gain shown above. The numbers in the table are for the final, rewritten view.
* A plan that reads fewer buffers (8 kB pages) is doing less work regardless of machine speed; compare the buffer counts as well as the milliseconds.
* The trade-off is write cost and disk: each index must be maintained on every INSERT/UPDATE. Attendance is written once per employee per day and read by every report, so a read-optimized index is the right trade here; the sizes above are small relative to the table.
* Timings vary between machines and runs; the shape of the plan (sequential scan -> index/bitmap/index-only scan) is the reproducible result. Re-run with `python scripts/benchmark_indexes.py` to regenerate this file.
