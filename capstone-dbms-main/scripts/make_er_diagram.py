#!/usr/bin/env python3
"""
Generate the ER diagram FROM THE LIVE DATABASE CATALOG so the picture can never
drift from the real schema.  Cardinalities are derived, not hand-drawn:

  * parent side  : exactly one  if every FK column is NOT NULL, else zero-or-one
  * child  side  : zero-or-one  if the FK columns are the PK / a UNIQUE key (1:1),
                   else zero-or-many

Outputs (docs/er/):  er_diagram.dot, er_diagram.png, er_diagram.svg, er_diagram.mmd
"""
import os
import subprocess
import sys
from collections import defaultdict

import psycopg2

DB = os.environ.get("PAYROLL_DB", "payroll_db")
CONN = dict(
    host=os.environ.get("PGHOST", "127.0.0.1"),
    port=os.environ.get("PGPORT", "5432"),
    user="payroll_owner",
    password=os.environ.get("PAYROLL_OWNER_PASSWORD", "owner_demo_pw"),
    dbname=DB,
)
OUT = os.path.join(os.path.dirname(__file__), "..", "docs", "er")

CORE = {"employee", "attendance", "leave_request", "salary", "payroll"}
LABELS = {  # (child table, fk column) -> verb phrase read parent -> child
    ("employee", "dept_id"): "employs",
    ("employee", "designation_id"): "classifies",
    ("employee", "shift_id"): "schedules",
    ("employee", "manager_id"): "manages",
    ("user_account", "emp_id"): "has login",
    ("attendance", "emp_id"): "has",
    ("leave_request", "emp_id"): "applies for",
    ("leave_request", "leave_type_id"): "categorises",
    ("leave_request", "decided_by"): "decides",
    ("salary", "emp_id"): "is paid via",
    ("payroll", "emp_id"): "receives",
    ("payroll", "salary_id"): "priced by",
    ("tax_slab", "fiscal_year"): "defines",
}
SHORT = {"character varying": "varchar", "timestamp with time zone": "timestamptz",
         "time without time zone": "time", "integer": "int", "double precision": "float"}


def short_type(dtype, prec, scale):
    t = SHORT.get(dtype, dtype)
    return f"numeric({prec},{scale})" if t == "numeric" and prec else t


def load():
    cx = psycopg2.connect(**CONN)
    cur = cx.cursor()
    cur.execute("""SELECT table_name, column_name, data_type, numeric_precision, numeric_scale,
                          character_maximum_length, is_nullable, is_generated, ordinal_position
                   FROM information_schema.columns c WHERE table_schema='public'
                     AND EXISTS (SELECT 1 FROM information_schema.tables t WHERE t.table_schema = c.table_schema
                                  AND t.table_name = c.table_name AND t.table_type = 'BASE TABLE')
                   ORDER BY table_name, ordinal_position""")
    tables = defaultdict(list)
    for t, c, dt, p, s, ml, nul, gen, _ in cur.fetchall():
        ty = short_type(dt, p, s)
        if ty == "varchar" and ml:
            ty = f"varchar({ml})"
        tables[t].append(dict(name=c, type=ty, nullable=nul == "YES", generated=gen == "ALWAYS"))
    cur.execute("""SELECT conrelid::regclass::text, contype, conkey, confrelid::regclass::text, confkey, oid
                   FROM pg_constraint WHERE connamespace='public'::regnamespace AND contype IN ('p','f','u')""")
    pk, uq, fks = {}, defaultdict(list), []
    colname = {}
    cur.execute("""SELECT c.relname, a.attnum, a.attname FROM pg_attribute a
                   JOIN pg_class c ON c.oid=a.attrelid WHERE c.relnamespace='public'::regnamespace AND a.attnum>0""")
    for rel, num, name in cur.fetchall():
        colname[(rel, num)] = name
    cur.execute("""SELECT conrelid::regclass::text, contype, conkey, confrelid::regclass::text, confkey
                   FROM pg_constraint WHERE connamespace='public'::regnamespace AND contype IN ('p','f','u')""")
    for rel, ctype, ck, frel, fk in cur.fetchall():
        cols = tuple(colname[(rel, n)] for n in ck)
        if ctype == "p":
            pk[rel] = cols
        elif ctype == "u":
            uq[rel].append(cols)
        else:
            fks.append((rel, cols, frel, tuple(colname[(frel, n)] for n in fk)))
    cx.close()
    return tables, pk, uq, fks


def derive(tables, pk, uq, fks):
    rels = []
    for child, cols, parent, pcols in fks:
        nullable = any(c["nullable"] for c in tables[child] if c["name"] in cols)
        parent_card = "zero_or_one" if nullable else "exactly_one"
        one_to_one = pk.get(child) == cols or cols in uq[child]
        child_card = "zero_or_one" if one_to_one else "zero_or_many"
        rels.append(dict(child=child, cols=cols, parent=parent, pcols=pcols,
                         pc=parent_card, cc=child_card,
                         label=LABELS.get((child, cols[0]), "references")))
    return rels


# ------------------------------------------------------------------ Graphviz
DOT_ARROW = {"exactly_one": "teetee", "zero_or_one": "teeodot",
             "zero_or_many": "crowodot", "one_or_many": "crowtee"}


def to_dot(tables, pk, uq, fks, rels):
    fk_cols = defaultdict(set)
    for r in rels:
        fk_cols[r["child"]].update(r["cols"])
    uk_cols = defaultdict(set)
    for t, lst in uq.items():
        for cols in lst:
            if len(cols) == 1:
                uk_cols[t].update(cols)
    L = ['digraph ER {', '  graph [rankdir=TB, splines=true, nodesep=0.55, ranksep=1.15, '
         'fontname="Helvetica", bgcolor="white", pad=0.3, dpi=130];',
         '  node [shape=plain, fontname="Helvetica", fontsize=10];',
         '  edge [fontname="Helvetica", fontsize=9, color="#475569", dir=both, arrowsize=0.9];']
    for t in sorted(tables):
        head = "#1e3a8a" if t in CORE else "#475569"
        rows = []
        for c in tables[t]:
            flags = []
            if c["name"] in pk.get(t, ()):
                flags.append("PK")
            if c["name"] in fk_cols[t]:
                flags.append("FK")
            if c["name"] in uk_cols[t]:
                flags.append("UK")
            fl = ",".join(flags)
            name = f"<B>{c['name']}</B>" if "PK" in flags else c["name"]
            if c["generated"]:
                name += " <I>(generated)</I>"
            flag_cell = (f'<FONT COLOR="#b45309"><B>{fl}</B></FONT>' if fl else " ")
            rows.append(
                f'<TR><TD ALIGN="LEFT" PORT="{c["name"]}">{name}</TD>'
                f'<TD ALIGN="LEFT"><FONT COLOR="#64748b">{c["type"]}</FONT></TD>'
                f'<TD ALIGN="LEFT">{flag_cell}</TD></TR>')
        L.append(f'  {t} [label=<<TABLE BORDER="1" CELLBORDER="0" CELLSPACING="0" CELLPADDING="3" '
                 f'COLOR="{head}"><TR><TD COLSPAN="3" BGCOLOR="{head}"><FONT COLOR="white"><B>'
                 f'{t.upper()}</B></FONT></TD></TR>{"".join(rows)}</TABLE>>];')
    for r in rels:
        L.append(f'  {r["parent"]} -> {r["child"]} [label="  {r["label"]}  ", '
                 f'arrowtail={DOT_ARROW[r["pc"]]}, arrowhead={DOT_ARROW[r["cc"]]}];')
    L.append("}")
    return "\n".join(L)


# ------------------------------------------------------------------ Mermaid
MM = {"exactly_one": "||", "zero_or_one": "|o", "zero_or_many": "o{"}


def to_mermaid(tables, pk, uq, fks, rels):
    fk_cols = defaultdict(set)
    for r in rels:
        fk_cols[r["child"]].update(r["cols"])
    L = ["erDiagram"]
    for r in rels:
        right = {"exactly_one": "||", "zero_or_one": "o|", "zero_or_many": "o{"}[r["cc"]]
        L.append(f'    {r["parent"]} {MM[r["pc"]]}--{right} {r["child"]} : "{r["label"]}"')
    for t in sorted(tables):
        L.append(f"    {t} {{")
        for c in tables[t]:
            ty = c["type"].split("(")[0]
            keys = []
            if c["name"] in pk.get(t, ()):
                keys.append("PK")
            if c["name"] in fk_cols[t]:
                keys.append("FK")
            L.append(f'        {ty} {c["name"]} {",".join(keys)}'.rstrip())
        L.append("    }")
    return "\n".join(L)


def main():
    os.makedirs(OUT, exist_ok=True)
    tables, pk, uq, fks = load()
    rels = derive(tables, pk, uq, fks)
    dot = to_dot(tables, pk, uq, fks, rels)
    with open(os.path.join(OUT, "er_diagram.dot"), "w") as f:
        f.write(dot)
    with open(os.path.join(OUT, "er_diagram.mmd"), "w") as f:
        f.write(to_mermaid(tables, pk, uq, fks, rels) + "\n")
    for fmt in ("png", "svg"):
        subprocess.run(["dot", f"-T{fmt}", os.path.join(OUT, "er_diagram.dot"),
                        "-o", os.path.join(OUT, f"er_diagram.{fmt}")], check=True)
    print(f"{len(tables)} entities, {len(rels)} relationships written to {os.path.abspath(OUT)}")
    for r in rels:
        print(f'  {r["parent"]:<17}{r["pc"]:<12} -- {r["label"]:<12} -- {r["cc"]:<13}{r["child"]}.{",".join(r["cols"])}')


if __name__ == "__main__":
    sys.exit(main())
