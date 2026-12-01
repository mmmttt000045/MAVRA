//! Exact append summaries for a declared fact grain, star joins and monthly measures.
//! All summary changes commit with the INSERT. Unsupported conditions use their original SQL.

use crate::{
    catalog::{self, Catalog},
    checks::{Check, SCALE_MIN_ROWS},
    db::{lit, Db, QKind},
    knowledge::TimeSpec,
    metric,
};
use anyhow::{ensure, Context, Result};
use serde::Deserialize;
use std::collections::{BTreeSet, HashSet};
use std::fmt::Write;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    fact: String,
    grain: Vec<String>,
    #[serde(default)]
    nonnull: Vec<String>,
    #[serde(default)]
    joins: Vec<Link>,
    scale: Option<Scale>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Link {
    column: String,
    dimension: String,
    key: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Scale {
    time: TimeSpec,
    columns: Vec<String>,
}

impl Spec {
    pub fn load(path: &str) -> Result<Self> {
        Ok(serde_json::from_slice(&std::fs::read(path).with_context(|| format!("reading {path}"))?)?)
    }

    /// Keep each period contiguous in the frozen replay heap. G8 runs the
    /// reference and period-filtered DISTINCT against the same unchanged rows.
    pub async fn index_learning_calendar(&self, db: &Db, schema: &str) -> Result<()> {
        self.validate(&Catalog::load(db).await?)?;
        if let Some(scale) = &self.scale {
            let table = format!("{schema}.{}", self.fact);
            let oid = db
                .query(QKind::Meta, &format!("select {}::regclass::oid", lit(&table)))
                .await?
                .i64(0, 0)
                .context("missing snapshot fact")?;
            let index = format!("mavra_calendar_{oid}");
            db.execute(&format!(
                "create index {index} on {table} ({}); cluster {table} using {index}; analyze {table}",
                scale.time.fact_col
            ))
            .await?;
        }
        Ok(())
    }

    pub async fn storage_bytes(&self, db: &Db) -> Result<i64> {
        let sql = format!(
            "select coalesce(sum(pg_total_relation_size(c.oid)),0) from mavra_delta.plans p
            join pg_namespace n on n.nspname=p.namespace join pg_class c on c.relnamespace=n.oid
            where c.relkind='r' and p.fact={}::regclass",
            lit(&format!("public.{}", self.fact))
        );
        db.query(QKind::Meta, &sql).await?.i64(0, 0).context("invalid summary storage size")
    }

    fn dependencies(&self) -> BTreeSet<&str> {
        std::iter::once(self.fact.as_str())
            .chain(self.joins.iter().map(|l| l.dimension.as_str()))
            .chain(self.scale.iter().map(|s| s.time.dim.as_str()))
            .collect()
    }

    fn validate(&self, cat: &Catalog) -> Result<()> {
        let ident = |s: &str| {
            s.starts_with(|c: char| c == '_' || c.is_ascii_lowercase())
                && s.bytes().all(|c| c == b'_' || c.is_ascii_lowercase() || c.is_ascii_digit())
        };
        let column = |t: &str, c: &str| -> Result<&catalog::Column> {
            ensure!(ident(t) && ident(c), "expected a simple PostgreSQL identifier: {t}.{c}");
            cat.table(t).and_then(|table| table.col(c)).with_context(|| format!("unknown column {t}.{c}"))
        };
        ensure!(!self.grain.is_empty() && self.grain.iter().collect::<HashSet<_>>().len() == self.grain.len(), "invalid fact grain");
        for c in self.grain.iter().chain(&self.nonnull) {
            column(&self.fact, c)?;
        }
        for l in &self.joins {
            ensure!(l.dimension != self.fact, "self join");
            column(&self.fact, &l.column)?;
            column(&l.dimension, &l.key)?;
        }
        if let Some(scale) = &self.scale {
            let t = &scale.time;
            ensure!(!t.is_column() && t.key_alias.is_none() && t.dim != self.fact, "expected a calendar dimension");
            column(&self.fact, &t.fact_col)?;
            for c in [&t.dim_col, &t.year_col, &t.month_col] {
                column(&t.dim, c)?;
            }
            for c in &scale.columns {
                let ty = &column(&self.fact, c)?.dtype;
                ensure!(
                    ty.starts_with("numeric") || matches!(ty.as_str(), "smallint" | "integer" | "bigint"),
                    "unsupported scale type {ty}"
                );
            }
        }
        Ok(())
    }
}

/// SQL statements for bootstrap and for processing a statement's transition relation.
struct Plan {
    fact: String,
    ns: String,
    ddl: String,
    capture: String,
    checks: BTreeSet<String>,
}

/// The exact value at the discrete median rank, and the counts strictly below
/// and at-or-below it. The caller can restrict bins to a single month.
fn ranked_medians(fine: &str, coarse: &str, predicate: &str) -> String {
    format!(
        "with bins as (
            select b.*, sum(n) over(partition by mo order by bin) as running, sum(n) over(partition by mo) as total
            from {coarse} b {predicate}
        ), chosen as (
            select *, floor((total+1)/2) - (running-n) as pos from bins
            where floor((total+1)/2) between running-n+1 and running
        )
        select c.mo, m.val, c.total, c.running-c.n+m.r-m.n as lt, c.running-c.n+m.r as le
        from chosen c cross join lateral (
            select val,n,r from (
                select val,n,sum(n) over(order by val) as r from {fine} v
                where (v.mo=c.mo or (v.mo is null and c.mo is null)) and v.bin=c.bin
            ) ranked where r >= c.pos order by val limit 1
        ) m"
    )
}

impl Plan {
    fn view(&mut self, check: Check, query: &str) {
        let key = check.key();
        assert!(self.checks.insert(key.clone()));
        let slot = self.checks.len();
        let ns = &self.ns;
        writeln!(
            self.ddl,
            "create view {ns}.check_{slot} as {query};
            insert into mavra_delta.checks values ({}, 'public.{}'::regclass, {slot});",
            lit(&key),
            self.fact
        )
        .unwrap();
    }

    fn grain(&mut self, grain: &[String]) {
        let f = self.fact.clone();
        let ns = self.ns.clone();
        let mut cols = grain.to_vec();
        cols.sort();
        let keys = (0..cols.len()).map(|i| format!("k{i}")).collect::<Vec<_>>().join(", ");
        let project = cols.iter().enumerate().map(|(i, c)| format!("s.{c} as k{i}")).collect::<Vec<_>>().join(", ");
        let present = cols.iter().map(|c| format!("s.{c} is not null")).collect::<Vec<_>>().join(" and ");
        // A sorted window can spill to disk even when millions of rows have the same key.
        // Compare typed whole rows with SQL null semantics; no payload hashes are involved.
        let batches = |source: &str| {
            format!(
                "select {keys}, any_value(payload) as sample, count(*) as n,
            bool_or(payload is distinct from first_payload) as mixed from (
                select {keys}, payload, first_value(payload) over(partition by {keys}) as first_payload
                from (select {project}, row(s.*)::{ns}.row_image as payload from {source} s where {present}) p
            ) compared group by {keys}"
            )
        };
        // Existing immutable heap rows need only a TID. Non-append DML and heap rewrites
        // invalidate the plan, so the TID can only be used in the same storage generation.
        // Transition tables omit system columns; keep a typed representative for new keys.
        // Use a private composite type so a later fact-column type change can invalidate the
        // summary and proceed without a dependency from the ledger to the live table type.
        writeln!(
            self.ddl,
            "create table {ns}.row_image (like public.{f});
            create table {ns}.grain as select {project}, s.ctid as base_tid, null::{ns}.row_image as sample,
                1::bigint as n, 0::bigint as previous_n, false as mixed from public.{f} s where {present};
            do $grain$ begin
                alter table {ns}.grain add primary key ({keys});
            exception when unique_violation then
                truncate {ns}.grain;
                insert into {ns}.grain ({keys},sample,n,mixed,previous_n) select {keys},sample,n,mixed,0 from ({}) grouped;
                alter table {ns}.grain add primary key ({keys});
            end $grain$;
            create table {ns}.totals as select 0 as shard, coalesce(sum(n),0)::bigint as n, count(*) as keys,
                count(*) filter(where n>1) as duplicates, coalesce(bool_or(mixed),false) as mixed from {ns}.grain;
            alter table {ns}.totals add primary key(shard);",
            batches(&format!("public.{f}"))
        )
        .unwrap();
        // ON CONFLICT observes concurrent writers of the same key. Count only transitions
        // from absent to present and from unique to duplicated, once per key.
        writeln!(
            self.capture,
            "with batches as ({}), changed as (
                insert into {ns}.grain as g ({keys}, sample, n, previous_n, mixed)
                select {keys}, sample, n, 0, mixed from batches order by {keys}
                on conflict ({keys}) do update set previous_n = g.n, n = g.n + excluded.n,
                    mixed = g.mixed or excluded.mixed or case when g.base_tid is null
                        then g.sample is distinct from excluded.sample
                        else coalesce((select row(b.*)::{ns}.row_image is distinct from excluded.sample
                                       from only public.{f} b where b.ctid=g.base_tid), true) end
                returning n, previous_n, mixed
            ), delta as (
                select coalesce(sum(n - previous_n),0) as n, count(*) filter (where previous_n = 0) as keys,
                    count(*) filter (where previous_n < 2 and n >= 2) as duplicates, bool_or(mixed) as mixed from changed
            ) insert into {ns}.totals as t select pg_backend_pid() % {shards}, n, keys, duplicates, coalesce(mixed,false) from delta
              on conflict(shard) do update set n=t.n+excluded.n, keys=t.keys+excluded.keys,
                duplicates=t.duplicates+excluded.duplicates, mixed=t.mixed or excluded.mixed;",
            batches("new_rows"),
            shards = catalog::TX_SHARDS
        )
        .unwrap();
        self.view(
            Check::KeyUnique { table: f.clone(), cols: cols.clone(), filter: None },
            &format!("select sum(n)::text a, sum(keys)::text b, null::text c from {ns}.totals"),
        );
        // A mixed key requires the original query for the exact distinct-payload count.
        self.view(
            Check::DistinctKeyUnique { table: f, cols, filter: None },
            &format!("select sum(duplicates)::text a, sum(duplicates)::text b, null::text c from {ns}.totals having not bool_or(mixed)"),
        );
    }

    fn counts(&mut self, spec: &Spec) {
        let ns = self.ns.clone();
        let mut columns = vec!["n".to_string()];
        let mut sums = vec!["count(*) as n".to_string()];
        let mut joins = String::new();
        let mut sizes = Vec::new();
        let mut views = Vec::new();
        for col in spec.nonnull.iter().collect::<BTreeSet<_>>() {
            let v = format!("v{}", columns.len());
            sums.push(format!("count(s.{col}) as {v}"));
            views.push((Check::NotNull { table: spec.fact.clone(), col: col.clone() }, format!("sum({v})::text b, null::text c")));
            columns.push(v);
        }
        let mut registered = HashSet::new();
        for link in &spec.joins {
            let d = &link.dimension;
            let key = &link.key;
            let c = Check::RowConservation {
                left: spec.fact.clone(),
                right: d.clone(),
                on: vec![(link.column.clone(), key.clone())],
                lf: None,
                rf: None,
            };
            if !registered.insert(c.key()) {
                continue;
            }
            let i = sizes.len();
            let lookup = format!("{ns}.lookup_{i}");
            // One lookup row per dimension key keeps different joins from multiplying
            // each other. Its multiplicity reproduces COUNT(*) even on a nonunique dimension.
            writeln!(
                self.ddl,
                "create table {lookup} as select {key} as k,count(*) as mult from public.{d}
                where {key} is not null group by {key}; create unique index on {lookup}(k); analyze {lookup};"
            )
            .unwrap();
            write!(joins, " left join {lookup} d{i} on s.{}=d{i}.k", link.column).unwrap();
            sizes.push(format!("(select count(*) from public.{d}) as r{i}"));
            let v = format!("v{}", columns.len());
            sums.push(format!("coalesce(sum(d{i}.mult),0)::bigint as {v}"));
            views.push((c, format!("(select r{i}::text from {ns}.dim_sizes) b, sum({v})::text c")));
            columns.push(v);
        }
        if views.is_empty() {
            return;
        }
        if !sizes.is_empty() {
            writeln!(self.ddl, "create table {ns}.dim_sizes as select {};", sizes.join(", ")).unwrap();
        }
        let aggregates = sums.join(", ");
        writeln!(
            self.ddl,
            "create table {ns}.counts as select 0 as shard,{aggregates} from public.{} s{joins};
            alter table {ns}.counts add primary key(shard);",
            spec.fact
        )
        .unwrap();
        let additions = columns.iter().map(|v| format!("{v}=t.{v}+excluded.{v}")).collect::<Vec<_>>().join(", ");
        writeln!(
            self.capture,
            "insert into {ns}.counts as t select pg_backend_pid() % {},{aggregates} from new_rows s{joins}
            on conflict(shard) do update set {additions};",
            catalog::TX_SHARDS
        )
        .unwrap();
        for (check, fields) in views {
            self.view(check, &format!("select sum(n)::text a,{fields} from {ns}.counts"));
        }
    }

    fn scale(&mut self, time: &TimeSpec, col: &str) {
        let f = self.fact.clone();
        let ns = &self.ns;
        let id = self.checks.len() + 1;
        let fine = format!("{ns}.values_{id}");
        let coarse = format!("{ns}.bins_{id}");
        let ranks = format!("{ns}.ranks_{id}");
        let (from, month, tables) = metric::dimension_month_source(&f, time);
        // NULL month is a real GROUP BY bucket. NULLS NOT DISTINCT keeps it as one bucket.
        let hist = |source: &str| {
            format!(
                "select {month} as mo, floor(abs({f}.{col}::numeric)/10) as bin,
            abs({f}.{col}::numeric) as val, count(*) as n from {source} {f} join public.{d} on {f}.{fk}={d}.{dk}
            where {f}.{col} <> 0 group by 1,2,3",
                d = time.dim,
                fk = time.fact_col,
                dk = time.dim_col
            )
        };
        // Place neighboring numeric values on the same pages. Leave room for
        // updates to their frequencies so moved ranks stay cheap to read.
        writeln!(
            self.ddl,
            "create table {fine} with (fillfactor=85) as {} order by mo,bin,val;
            create unique index on {fine}(mo,bin,val) nulls not distinct;
            create table {coarse} with (fillfactor=85) as select mo,bin,sum(n)::bigint as n from {fine} group by 1,2 order by 1,2;
            create unique index on {coarse}(mo,bin) nulls not distinct; analyze {fine}; analyze {coarse};
            create table {ranks} as select mo,0 as shard,val as anchor,total::bigint as n,lt::bigint,le::bigint
                from ({}) ranked;
            create unique index on {ranks}(mo,shard) nulls not distinct; analyze {ranks};",
            hist(&format!("public.{f}")),
            ranked_medians(&fine, &coarse, "")
        )
        .unwrap();
        writeln!(
            self.capture,
            "with h as materialized ({}), fine_update as (
            insert into {fine} as h0 select * from h order by mo,bin,val
            on conflict (mo,bin,val) do update set n=h0.n+excluded.n), rank_update as (
            insert into {ranks} as t (mo,shard,n,lt,le)
            select h.mo,pg_backend_pid() % {shards},sum(h.n),
                coalesce(sum(h.n) filter(where h.val<a.anchor),0),coalesce(sum(h.n) filter(where h.val<=a.anchor),0)
            from h left join {ranks} a on a.shard=0 and a.mo is not distinct from h.mo group by h.mo order by h.mo
            on conflict (mo,shard) do update set n=t.n+excluded.n,lt=t.lt+excluded.lt,le=t.le+excluded.le)
            insert into {coarse} as b select mo,bin,sum(n) from h group by mo,bin order by mo,bin
            on conflict (mo,bin) do update set n=b.n+excluded.n;",
            hist("new_rows"),
            shards = catalog::TX_SHARDS
        )
        .unwrap();
        // An anchor is still the exact median iff lt < rank <= le. A new
        // month, or a rank that crossed the original anchor, uses its histogram.
        let fallback = ranked_medians(&fine, &coarse, "where (b.mo=d.mo or (b.mo is null and d.mo is null))");
        let sql = format!(
            "with months as materialized (
            select mo,max(anchor) as anchor, floor((sum(n)+1)/2) between sum(lt)+1 and sum(le) as at_anchor
            from {ranks} group by mo having sum(n) >= {SCALE_MIN_ROWS}
        ), medians as (
            select anchor as val from months where at_anchor
            union all
            select m.val from months d cross join lateral ({fallback}) m where not d.at_anchor
        ) select count(*)::text a,min(val)::text b,max(val)::text c from medians"
        );
        self.view(Check::MeasureScale { fact: f, col: col.into(), from, month, tables }, &sql);
    }
}

pub async fn install(db: &Db, spec: &Spec) -> Result<()> {
    spec.validate(&Catalog::load(db).await?)?;
    let deps = spec.dependencies();
    let known = if catalog::VersionSources::load(db).await?.transactional {
        let rows = db.query(QKind::Meta, "select table_name from public.mavra_version_state where tracked").await?;
        rows.rows.into_iter().filter_map(|r| r.into_iter().next().flatten()).collect::<HashSet<_>>()
    } else {
        HashSet::new()
    };
    let missing: Vec<_> = deps.iter().copied().filter(|t| !known.contains(*t)).collect();
    if !missing.is_empty() {
        catalog::install_tx_versions(db, &missing).await?;
    }
    let f = &spec.fact;
    let names = deps.iter().map(|t| lit(t)).collect::<Vec<_>>().join(",");
    let locks = deps.iter().map(|t| format!("public.{t}")).collect::<Vec<_>>().join(",");
    let oid = db.query(QKind::Meta, &format!("select 'public.{f}'::regclass::oid")).await?.i64(0, 0).context("missing fact OID")?;
    let ns = format!("mavra_append_{oid}");
    let mut plan = Plan { fact: f.clone(), ns: ns.clone(), ddl: String::new(), capture: String::new(), checks: BTreeSet::new() };
    plan.grain(&spec.grain);
    plan.counts(spec);
    if let Some(scale) = &spec.scale {
        for c in scale.columns.iter().collect::<BTreeSet<_>>() {
            plan.scale(&scale.time, c);
        }
    }
    // An invalid generation already falls back to full SQL. Retire it before building
    // so recovering after a non-append does not require two copies of a warehouse ledger.
    let retire = format!(
        "lock table {locks} in share row exclusive mode;
        {meta}
        select mavra_delta.retire(d.fact) from mavra_delta.dependencies d
        where d.append_only and d.table_name={name} and not mavra_delta.valid(d.fact);",
        meta = include_str!("sql/append.sql"),
        name = lit(f)
    );
    db.execute(&retire).await?;
    let sql = format!(
        "lock table {locks} in share row exclusive mode;
        do $$ begin
            perform * from (select distinct * from public.{f} limit 0) comparable;
            if exists (select from pg_class where relnamespace='public'::regnamespace and relname in ({names})
                and (relkind <> 'r' or relhassubclass or relispartition or relrowsecurity or relam<>(select oid from pg_am where amname='heap')))
                or 'public.{f}'::regclass::oid <> {oid} then
                raise exception 'append summaries require ordinary non-inherited heap tables without row security';
            end if;
            if exists(select from mavra_delta.plans where fact={oid} and namespace='{ns}') then
                perform mavra_delta.retire({oid}::oid);
            end if;
        end $$;
        create schema {ns};
        insert into mavra_delta.plans values ({oid},'{ns}');
        {ddl}
        create function {ns}.capture() returns trigger language plpgsql security definer
        set search_path=pg_catalog, public, pg_temp as $capture$
        begin
            if exists(select from new_rows) and mavra_delta.valid({oid}::oid) then {capture} end if;
            return null;
        end $capture$;
        revoke all on function {ns}.capture() from public;
        create trigger mavra_append after insert on public.{f} referencing new table as new_rows
            for each statement execute function {ns}.capture();
        insert into mavra_delta.dependencies select {oid}, table_name, table_name='{f}',
            case when table_name='{f}' then nonappend else v end, stamp from public.mavra_version_state
            where table_name in ({names}) and tracked;
        do $$ begin if (select count(*) from mavra_delta.dependencies where fact={oid}) <> {n}
            then raise exception 'incomplete version tracking'; end if; end $$;",
        ddl = plan.ddl,
        capture = plan.capture,
        n = deps.len()
    );
    db.execute(&sql).await?;
    Ok(())
}

pub async fn installed(db: &Db) -> Result<HashSet<String>> {
    let readable = "select exists(select from pg_namespace n join pg_class c on c.relnamespace=n.oid
        where n.nspname='mavra_delta' and c.relname='checks' and has_schema_privilege(n.oid,'USAGE') and has_table_privilege(c.oid,'SELECT'))";
    if db.query(QKind::Meta, readable).await?.cell(0, 0) != Some("t") {
        return Ok(HashSet::new());
    }
    let rows = db.query(QKind::Meta, "select signature from mavra_delta.checks").await?;
    Ok(rows.rows.into_iter().filter_map(|r| r.into_iter().next().flatten()).collect())
}
