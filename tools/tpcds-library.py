#!/usr/bin/env python3
"""Extract a structured metric definition library from official TPC-DS SQL templates (`replay-bench --schema tpcds`).

Usage: python3 tools/tpcds-library.py --templates DIR --schema tpcds.sql --out LIB.json [--notes NOTES.json]
Requires: pglast (`pip install -r tools/requirements.txt`).
"""

import argparse
import json
import os
import re
import sys

try:
    from pglast import ast, parse_sql
    from pglast.enums import BoolExprType
    from pglast.stream import RawStream
except ImportError:  # pragma: no cover
    sys.exit("Missing dependency pglast: pip install -r tools/requirements.txt")

FACTS = {"store_sales", "store_returns", "catalog_sales", "catalog_returns", "web_sales", "web_returns"}
AGGS = {"sum", "avg", "count", "min", "max"}
WORDS = {"sum", "count", "avg", "min", "max", "distinct", "coalesce", "nullif", "case", "when", "then", "else", "end", "and", "or",
         "not", "null", "is", "in", "between", "like", "as", "round", "abs", "filter", "where", "true", "false", "cast", "numeric",
         "decimal", "int", "integer", "bigint", "float", "double", "precision", "real", "text", "varchar"}  # = metric::SQL_WORDS
ROLE = {"sold": "sold", "returned": "returned", "ship": "ship"}
LEARN = {"kind": "single", "period": {"year": 2001, "m1": 3, "m2": 3}}
HOLDOUT = [
    ("P1", {"kind": "single", "period": {"year": 2002, "m1": 9, "m2": 9}}),
    ("T1", {"kind": "diff", "a": {"year": 2002, "m1": 9, "m2": 9}, "b": {"year": 2001, "m1": 6, "m2": 6}}),
    ("T2", {"kind": "rank_month", "year": 2002}),
]


def load_schema(path):
    text = open(path, encoding="utf-8", errors="replace").read()
    text = re.sub(r"--.*", "", text)
    tables = {}
    for m in re.finditer(r"create table (\w+)\s*\((.*?)\n\);", text, re.S | re.I):
        name, body = m.group(1).lower(), m.group(2)
        cols = [c.lower() for c in re.findall(r"^\s*(\w+)\s+(?:integer|char|varchar|date|time|decimal|int)", body, re.M | re.I)]
        pk = re.search(r"primary key\s*\(([^)]*)\)", body, re.I)
        tables[name] = (cols, tuple(sorted(c.strip().lower() for c in pk.group(1).split(","))) if pk else ())
    return tables


PARAM = "__param__"


def instantiate(tpl):
    """Template parameters: take first option for text({...}) and a for random(a, b, ...); replace other dsqgen macros
    (ulist, dist, date, etc.) with placeholders and drop predicates referencing them while recording notes."""
    defs = {}
    for m in re.finditer(r"define\s+(\w+)\s*=\s*(.*?);", tpl, re.I | re.S):
        name, expr = m.group(1).upper(), m.group(2).strip()
        t = re.search(r'text\(\s*\{\s*"([^"]+)"', expr)
        r = re.match(r"random\(\s*(-?\d+)\s*,", expr, re.I)
        defs[name] = t.group(1) if t else r.group(1) if r else PARAM
    body = re.sub(r"^\s*define\s+.*?;\s*$", "", tpl, flags=re.I | re.M | re.S)
    body = re.sub(r"--.*", "", body)
    body = body.replace("[_LIMITA]", "").replace("[_LIMITB]", "").replace("[_LIMITC]", "limit 100")
    body = re.sub(r"\[([A-Za-z_][A-Za-z0-9_.]*)\]", lambda m: defs.get(m.group(1).upper().split(".")[0], PARAM), body)
    body = re.sub(r"(\d+)\s+days\b", r"interval '\1 days'", body, flags=re.I)
    return body


def walk(n):
    if isinstance(n, ast.Node):
        yield n
        for f in n.__slots__:
            yield from walk(getattr(n, f, None))
    elif isinstance(n, (list, tuple)):
        for x in n:
            yield from walk(x)


def walk_block(n, top=True):
    if isinstance(n, ast.Node):
        if not top and isinstance(n, ast.SelectStmt):
            return
        yield n
        for f in n.__slots__:
            yield from walk_block(getattr(n, f, None), False)
    elif isinstance(n, (list, tuple)):
        for x in n:
            yield from walk_block(x, False)


def colref(node, aliases, cols_of):
    fields = [f.sval for f in (node.fields or ()) if isinstance(f, ast.String)]
    if not fields:
        return None
    col = fields[-1].lower()
    if len(fields) >= 2:
        t = aliases.get(fields[-2].lower())
        return (t, col) if t and col in cols_of.get(t, ()) else None
    owners = {t for t in aliases.values() if col in cols_of.get(t, ())}
    return (next(iter(owners)), col) if len(owners) == 1 else None


def tables_of(expr, aliases, cols_of):
    """Set of base tables referenced by an expression; None if any column reference cannot be resolved."""
    out = set()
    for n in walk(expr):
        if isinstance(n, ast.ColumnRef):
            c = colref(n, aliases, cols_of)
            if c is None:
                return None
            out.add(c[0])
    return out


def deparse(node):
    s = RawStream()(node)
    s = re.sub(r"\b[A-Za-z_]\w*\.([A-Za-z_]\w*)", r"\1", s)  # Strip table aliases: TPC-DS columns carry unambiguous table prefixes
    return re.sub(r"\s+", " ", s).strip()


def words_ok(expr, known_cols):
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", expr):
        w = w.lower()
        if w not in WORDS and w not in known_cols:
            return False
    return True


def conjuncts(n):
    if isinstance(n, ast.BoolExpr) and n.boolop == BoolExprType.AND_EXPR:
        for a in n.args:
            yield from conjuncts(a)
    elif n is not None:
        yield n


def is_join_eq(n, aliases, cols_of):
    if not isinstance(n, ast.A_Expr) or [x.sval for x in n.name] != ["="]:
        return None
    if not (isinstance(n.lexpr, ast.ColumnRef) and isinstance(n.rexpr, ast.ColumnRef)):
        return None
    a, b = colref(n.lexpr, aliases, cols_of), colref(n.rexpr, aliases, cols_of)
    if not a or not b or a[0] == b[0]:
        return None
    return a, b


def block_definition(sel, schema, qid, bid, notes):
    cols_of = {t: set(c) for t, (c, _) in schema.items()}
    aliases, dup = {}, set()
    for n in walk_block(sel.fromClause):
        if isinstance(n, ast.RangeVar) and (n.relname or "").lower() in schema:
            t = n.relname.lower()
            a = (n.alias.aliasname if n.alias else t).lower()
            if t in aliases.values():
                dup.add(t)
            aliases[a] = t
    facts = sorted({t for t in aliases.values() if t in FACTS})
    if len(facts) != 1:
        return None
    fact = facts[0]
    # Join predicates: top-level WHERE conjuncts + JOIN ON
    preds = list(conjuncts(sel.whereClause))
    for n in walk_block(sel.fromClause):
        if isinstance(n, ast.JoinExpr) and n.quals is not None:
            preds += list(conjuncts(n.quals))
    pairs, rest = {}, []
    for p in preds:
        j = is_join_eq(p, aliases, cols_of)
        if j is None:
            rest.append(p)
            continue
        (ta, ca), (tb, cb) = j
        if ta == fact:
            pairs.setdefault(tb, set()).add((ca, cb))
        elif tb == fact:
            pairs.setdefault(ta, set()).add((cb, ca))
        else:
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "indirect join", "pred": deparse(p)})
    if any(t in FACTS for t in pairs):
        return None
    time_cols = sorted({fc for fc, _ in pairs.get("date_dim", ())})
    if len(time_cols) != 1 or sorted(dc for _, dc in pairs["date_dim"]) != ["d_date_sk"]:
        return None
    if any(t in dup for t in pairs):
        return None
    joins = []
    for t, on in sorted(pairs.items()):
        if t == "date_dim":
            continue
        dcols = tuple(sorted(dc for _, dc in on))
        if dcols != schema[t][1]:  # Join key must match dimension primary key for many-to-one
            return None
        joins.append({"key": "", "left": fact, "right": t, "on": [[fc, dc] for fc, dc in sorted(on)], "kind": "inner",
                      "filters": {}, "cardinality": "", "loss_ratio": 0.0, "revision": 0})
    allowed = {fact, *(j["right"] for j in joins)}
    known = set().union(*(cols_of[t] for t in allowed))
    # Measure: first aggregate referencing only fact-table columns
    measure = None
    for n in walk_block(sel.targetList):
        if not isinstance(n, ast.FuncCall):
            continue
        name = [x.sval for x in n.funcname][-1].lower()
        if name not in AGGS:
            continue
        if n.agg_star:
            measure = "count(*)"
            break
        if any(isinstance(m, ast.SubLink) for m in walk(n.args)):
            continue
        ts = tables_of(n.args, aliases, cols_of)
        if ts == {fact}:
            expr = deparse(n)
            if PARAM not in expr and words_ok(expr, known):
                measure = expr
                break
    if measure is None:
        return None
    filters = {}
    for p in rest:
        if any(isinstance(m, ast.SubLink) for m in walk(p)):
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "subquery", "pred": deparse(p)[:120]})
            continue
        ts = tables_of(p, aliases, cols_of)
        if ts is None or len(ts) != 1:
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "multi-table or unresolved", "pred": deparse(p)[:120]})
            continue
        t = next(iter(ts))
        if t == "date_dim":
            continue  # Period is a query parameter
        if t not in allowed:
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "table not directly joined", "pred": deparse(p)[:120]})
            continue
        expr = deparse(p)
        if PARAM in expr:
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "uninstantiated template parameter", "pred": expr[:120]})
            continue
        if time_cols[0] in expr or not words_ok(expr, known) or re.search(r"\d{4}-\d{1,2}", expr):
            notes.append({"query": qid, "block": bid, "fact": fact, "drop": "not expressible as a persistent filter", "pred": expr[:120]})
            continue
        filters[t] = f"{filters[t]} and {expr}" if t in filters else expr
    fc = time_cols[0]
    role = next((r for k, r in ROLE.items() if k in fc), fc)
    name = f"{qid}_b{bid}_{fact}"
    metric = {
        "name": name, "aliases": [],
        "definition": f"TPC-DS {qid} block {bid}: {measure} over {fact}" + (f" with {len(joins)} dimension join(s)" if joins else ""),
        "fact": fact, "measure": measure, "grain": list(schema[fact][1]),
        "time": {"role": role, "fact_col": fc, "dim": "date_dim", "dim_col": "d_date_sk", "grain": "month", "loss_ratio": 0.0},
        "joins": joins, "filters": filters, "empty": "unspecified", "caveats": [], "examples": [], "basis": {"kind": "none"},
    }
    return {
        "key": f"metric:{name}", "status": "Valid", "metric": metric,
        "evidence": {"task": f"{name}-L1", "ask": LEARN, "decimals": 2},
        "holdout": [{"id": f"{name}-{tag}", "ask": ask} for tag, ask in HOLDOUT],
        "source": {"query": qid, "block": bid},
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--templates", required=True)
    ap.add_argument("--schema", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--notes", default=None)
    o = ap.parse_args()
    schema = load_schema(o.schema)
    entries, notes, failed = [], [], []
    files = sorted((f for f in os.listdir(o.templates) if f.endswith(".tpl")), key=lambda f: int(re.sub(r"\D", "", f)))
    for f in files:
        qid = f[:-4]
        sql = instantiate(open(os.path.join(o.templates, f), encoding="utf-8", errors="replace").read())
        try:
            stmts = parse_sql(sql)
        except Exception as e:
            failed.append({"query": qid, "error": str(e)[:200]})
            continue
        bid = 0
        for st in stmts:
            for n in walk(st.stmt):
                if isinstance(n, ast.SelectStmt) and n.fromClause:
                    d = block_definition(n, schema, qid, bid, notes)
                    if d:
                        entries.append(d)
                    bid += 1
    lib = {"cell": "tpcds-templates", "schema": "tpcds", "templates": len(files), "parse_failures": failed,
           "metric_report": {"entries": entries}}
    json.dump(lib, open(o.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if o.notes:
        json.dump(notes, open(o.notes, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    by_fact = {}
    for e in entries:
        by_fact[e["metric"]["fact"]] = by_fact.get(e["metric"]["fact"], 0) + 1
    print(json.dumps({"definitions": len(entries), "by_fact": by_fact, "with_joins": sum(1 for e in entries if e["metric"]["joins"]),
                      "with_filters": sum(1 for e in entries if e["metric"]["filters"]), "dropped_predicates": len(notes),
                      "parse_failures": len(failed)}, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
