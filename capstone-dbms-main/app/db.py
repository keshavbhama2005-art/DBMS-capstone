"""
Database access layer (PHASE 5 integration point).

The web app connects with ONE login, `payroll_app`, which has no table privileges.
For every request it opens a transaction and drops into the signed-in user's database
role, so PostgreSQL itself enforces the Phase 4 rules:

    BEGIN;
    SET LOCAL ROLE hr_admin | employee_role;
    SELECT set_config('app.user_id', '<emp_id>', true);   -- read by the RLS policies
    ... the request's statements ...
    COMMIT;   (or ROLLBACK on any error)

SET LOCAL / set_config(..., true) last only for the transaction, so a pooled connection
can never leak one user's identity into the next request.
"""
import contextlib
import os

import psycopg2
import psycopg2.extras
import psycopg2.pool
from psycopg2 import sql

# application role (users.role) -> PostgreSQL group role
DB_ROLE = {"HR_ADMIN": "hr_admin", "EMPLOYEE": "employee_role"}

_pool = None


def _settings():
    return dict(
        host=os.environ.get("PGHOST", "127.0.0.1"),
        port=os.environ.get("PGPORT", "5432"),
        dbname=os.environ.get("PAYROLL_DB", "payroll_db"),
        user="payroll_app",
        password=os.environ.get("PAYROLL_APP_PASSWORD", "app_demo_pw"),
        connect_timeout=5,
        application_name="payroll-web",
    )


def reset_pool():
    """Drop the pool (used by tests that switch database)."""
    global _pool
    if _pool is not None:
        _pool.closeall()
        _pool = None


def _get_pool():
    global _pool
    if _pool is None:
        _pool = psycopg2.pool.ThreadedConnectionPool(1, int(os.environ.get("POOL_MAX", "10")), **_settings())
    return _pool


@contextlib.contextmanager
def transaction(role=None, emp_id=None):
    """
    Yield a dict-cursor inside ONE transaction: COMMIT on success, ROLLBACK on any exception.
    role   : 'HR_ADMIN' | 'EMPLOYEE' | None  (None = bare payroll_app; only fn_login is allowed)
    emp_id : the signed-in employee, exposed to the RLS policies as app.user_id
    """
    pool = _get_pool()
    conn = pool.getconn()
    try:
        cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        if role is not None:
            cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(DB_ROLE[role])))
            cur.execute("SELECT set_config('app.user_id', %s, true)", (str(int(emp_id)),))
        yield cur
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


def query(role, emp_id, statement, params=None):
    """Run one read statement and return all rows."""
    with transaction(role, emp_id) as cur:
        cur.execute(statement, params)
        return cur.fetchall()


def query_one(role, emp_id, statement, params=None):
    rows = query(role, emp_id, statement, params)
    return rows[0] if rows else None
