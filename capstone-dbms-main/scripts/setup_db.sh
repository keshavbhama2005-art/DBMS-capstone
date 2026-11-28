#!/usr/bin/env bash
# =====================================================================
# setup_db.sh  --  build the Payroll & Attendance database from scratch
#
#   usage:  scripts/setup_db.sh [DBNAME] [--empty]
#
#   DBNAME   database to (re)create          (default: payroll_db)
#   --empty  load schema + logic + security only, skip sample data
#
# Needs a PostgreSQL superuser to create roles/databases:
#   PG_SUPER_USER (default postgres)   PG_SUPER_PASSWORD (required)
# Everything else is created by this script:
#   payroll_owner  owns all objects (used only for migrations/tests)
#   hr_admin       NOLOGIN group role: full access
#   employee_role  NOLOGIN group role: read-only, own records (RLS)
#   payroll_app    the ONLY login the web app uses; it can SET ROLE to the
#                  two group roles but holds no table privileges itself
# =====================================================================
set -euo pipefail

DB="${1:-payroll_db}"
MODE="${2:-}"
HERE="$(cd "$(dirname "$0")" && pwd)"
SQL_DIR="$HERE/../sql"

export PGHOST="${PGHOST:-127.0.0.1}"
export PGPORT="${PGPORT:-5432}"
SUPER_USER="${PG_SUPER_USER:-postgres}"
SUPER_PW="${PG_SUPER_PASSWORD:?set PG_SUPER_PASSWORD to the postgres superuser password}"
OWNER_PW="${PAYROLL_OWNER_PASSWORD:-owner_demo_pw}"
APP_PW="${PAYROLL_APP_PASSWORD:-app_demo_pw}"

super() { PGPASSWORD="$SUPER_PW" psql -X -q -v ON_ERROR_STOP=1 -U "$SUPER_USER" "$@"; }
owner() { PGPASSWORD="$OWNER_PW" psql -X -q -v ON_ERROR_STOP=1 -U payroll_owner -d "$DB" "$@"; }

echo ">> roles"
super -d postgres -v owner_pw="$OWNER_PW" -v app_pw="$APP_PW" <<'SQL'
SELECT format('CREATE ROLE payroll_owner LOGIN PASSWORD %L', :'owner_pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'payroll_owner') \gexec
SELECT format('ALTER ROLE payroll_owner PASSWORD %L', :'owner_pw') \gexec
SELECT 'CREATE ROLE hr_admin NOLOGIN'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hr_admin') \gexec
SELECT 'CREATE ROLE employee_role NOLOGIN'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'employee_role') \gexec
SELECT format('CREATE ROLE payroll_app LOGIN NOINHERIT PASSWORD %L', :'app_pw')
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'payroll_app') \gexec
SELECT format('ALTER ROLE payroll_app PASSWORD %L', :'app_pw') \gexec
-- the app login may switch to a group role, but does not inherit its privileges
GRANT hr_admin      TO payroll_app WITH INHERIT FALSE, SET TRUE;
GRANT employee_role TO payroll_app WITH INHERIT FALSE, SET TRUE;
SQL

echo ">> database $DB"
super -d postgres -c "DROP DATABASE IF EXISTS \"$DB\" WITH (FORCE)"
super -d postgres -c "CREATE DATABASE \"$DB\" OWNER payroll_owner"
super -d "$DB" -c "REVOKE ALL ON DATABASE \"$DB\" FROM PUBLIC" \
                -c "GRANT CONNECT ON DATABASE \"$DB\" TO payroll_app, payroll_owner"
super -d "$DB" -c "ALTER SCHEMA public OWNER TO payroll_owner"

FILES=(01_schema 02_functions 03_triggers)
[[ "$MODE" == "--empty" ]] || FILES+=(04_seed_data)
FILES+=(05_reports 06_indexes 07_security)

for f in "${FILES[@]}"; do
    echo ">> $f.sql"
    owner -f "$SQL_DIR/$f.sql"
done
echo ">> done: database '$DB' is ready"
