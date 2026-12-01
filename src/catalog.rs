//! Database catalog metadata: tables, columns, comments, statistics, and per-table version fingerprints (16-shard transactional triggers + stat counters).

use crate::db::{lit, Db, QKind};
use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, HashMap};

/// Internal tables hidden from agent schema discovery.
pub const INTERNAL_TABLES: &[&str] = &["etl_batch_log", "mavra_versions"];

/// Ordinary heaps use origin statement triggers and a replica-only row trigger. On a
/// partition root an ALWAYS row trigger is cloned to the leaves, including future leaves.
/// Each row-triggered transaction advances its logical table once. Counters are sharded
/// by backend, and the reader checks both their sum and the current storage/trigger shape.
pub async fn install_tx_versions(db: &Db, tables: &[&str]) -> Result<()> {
    install_tx_versions_sharded(db, tables, TX_SHARDS).await
}

pub const TX_SHARDS: u32 = 16;

/// Only complete, currently enabled trigger coverage can certify a cached snapshot.
pub const TX_VERSIONS_SQL: &str = "select table_name, v, stamp from public.mavra_version_state where tracked";

pub struct VersionSources {
    pub transactional: bool,
    batch_log: bool,
}

impl VersionSources {
    pub async fn load(db: &Db) -> Result<Self> {
        let rows = db
            .query(
                QKind::Meta,
                "select to_regclass('public.mavra_version_state') is not null,
            to_regclass('public.etl_batch_log') is not null",
            )
            .await?;
        Ok(Self { transactional: rows.cell(0, 0) == Some("t"), batch_log: rows.cell(0, 1) == Some("t") })
    }
}

pub async fn install_tx_versions_sharded(db: &Db, tables: &[&str], shards: u32) -> Result<()> {
    anyhow::ensure!(shards > 0, "shards must be greater than 0");
    let mut sql = include_str!("sql/versions.sql").to_owned();
    for table in tables.iter().copied().collect::<std::collections::BTreeSet<_>>() {
        anyhow::ensure!(table.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_') && !table.is_empty(), "invalid public table name");
        let name = lit(table);
        sql.push_str(&format!(
            "do $mavra_install$ declare
                rel regclass := format('public.%I', {name})::regclass;
                row_name text := 'mavra_r_' || rel::oid;
                partitioned boolean := (select relkind = 'p' or relispartition from pg_class where oid = rel);
             begin
                execute format('lock table %s in share row exclusive mode', rel);
                insert into public.mavra_versions as m (table_name, shard, v, nonappend) values ({name}, 0, 1, 1)
                    on conflict (table_name, shard) do update set v = m.v + 1, nonappend = m.nonappend + 1;
                execute format('drop trigger if exists mavra_bump on %s', rel);
                execute format('drop trigger if exists %I on %s', row_name, rel);
                execute format('drop trigger if exists mavra_truncate on %s', rel);
                if not partitioned then
                    execute format('create trigger mavra_bump after insert or update or delete on %s
                        for each statement execute function public.mavra_bump(%L, %L)', rel, {name}, {shards});
                end if;
                execute format('create trigger %I after insert or update or delete on %s
                    for each row execute function public.mavra_bump(%L, %L)', row_name, rel, {name}, {shards});
                execute format('alter table %s enable %s trigger %I', rel, case when partitioned then 'always' else 'replica' end, row_name);
                execute format('create trigger mavra_truncate after truncate on %s
                    for each statement execute function public.mavra_bump(%L, %L)', rel, {name}, {shards});
                execute format('alter table %s enable always trigger mavra_truncate', rel);
             end $mavra_install$;"
        ));
    }
    db.execute(&sql).await?;
    Ok(())
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TxVersion {
    pub counter: i64,
    pub shape: String,
}

pub fn tx_versions(rows: &crate::db::Rows) -> HashMap<String, TxVersion> {
    (0..rows.rows.len())
        .filter_map(|i| Some((rows.cell(i, 0)?.to_owned(), TxVersion { counter: rows.i64(i, 1)?, shape: rows.cell(i, 2)?.to_owned() })))
        .collect()
}

#[derive(Clone, Debug, Serialize)]
pub struct Column {
    pub name: String,
    pub dtype: String,
    pub comment: Option<String>,
    /// pg_stats.n_distinct：>0 为绝对值，<0 为占行数的比例
    pub n_distinct: Option<f64>,
}

#[derive(Clone, Debug, Serialize)]
pub struct Table {
    pub name: String,
    pub comment: Option<String>,
    pub rows_est: f64,
    pub cols: Vec<Column>,
}

impl Table {
    pub fn col(&self, c: &str) -> Option<&Column> {
        self.cols.iter().find(|x| x.name == c)
    }
    /// 估计的不同值个数（绝对值）。
    pub fn distinct_est(&self, c: &str) -> f64 {
        match self.col(c).and_then(|x| x.n_distinct) {
            Some(d) if d < 0.0 => -d * self.rows_est,
            Some(d) => d,
            None => 0.0,
        }
    }
}

pub struct Catalog {
    pub tables: BTreeMap<String, Table>,
    /// 列名 → 含有该列的表（按表名排序）
    col_table: HashMap<String, Vec<String>>,
}

/// 表版本 = 结构指纹 + DML 计数 + ETL 批次号。任何一项变化都视为“依赖已变”。
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct TableVersion {
    pub schema: String,
    pub dml: i64,
    pub batch: i64,
    /// 列清单 `列:类型,…`（结构指纹的原文），用于只比较口径引用的列；不写入报告与 find_metric 返回
    #[serde(default, skip_serializing)]
    pub cols: String,
}

impl TableVersion {
    /// 某列的 `列:类型`；列不存在时为 None。
    pub fn col_sig(&self, col: &str) -> Option<&str> {
        self.cols.split(',').find(|x| x.split_once(':').is_some_and(|(n, _)| n == col))
    }
}

impl Catalog {
    /// 工具输入只能引用目录中实际存在的列，不能作为 SQL 片段直接拼接。
    pub fn validate_join(&self, left: &str, right: &str, on: &crate::checks::On) -> Result<()> {
        anyhow::ensure!(left != right, "暂不支持自关联");
        anyhow::ensure!(!on.is_empty(), "关联列 on 不能为空");
        let a = self.table(left).ok_or_else(|| anyhow::anyhow!("表不存在：{left}"))?;
        let b = self.table(right).ok_or_else(|| anyhow::anyhow!("表不存在：{right}"))?;
        let mut seen = std::collections::BTreeSet::new();
        for (l, r) in on {
            anyhow::ensure!(a.col(l).is_some(), "列不存在：{left}.{l}");
            anyhow::ensure!(b.col(r).is_some(), "列不存在：{right}.{r}");
            anyhow::ensure!(seen.insert((l, r)), "关联列重复：{l} = {r}");
        }
        Ok(())
    }

    pub async fn load(db: &Db) -> Result<Catalog> {
        let cols = db
            .query(
                QKind::Meta,
                "select c.relname, a.attname, format_type(a.atttypid, a.atttypmod), \
                        col_description(c.oid, a.attnum), obj_description(c.oid, 'pg_class'), c.reltuples \
                 from pg_class c join pg_namespace n on n.oid = c.relnamespace \
                 join pg_attribute a on a.attrelid = c.oid \
                 where n.nspname = 'public' and c.relkind in ('r','p') and a.attnum > 0 and not a.attisdropped \
                 order by c.relname, a.attnum",
            )
            .await?;
        let stats = db.query(QKind::Meta, "select tablename, attname, n_distinct from pg_stats where schemaname = 'public'").await?;
        let mut nd: HashMap<(String, String), f64> = HashMap::new();
        for i in 0..stats.rows.len() {
            if let (Some(t), Some(c), Some(v)) = (stats.cell(i, 0), stats.cell(i, 1), stats.f64(i, 2)) {
                nd.insert((t.to_string(), c.to_string()), v);
            }
        }
        let mut tables: BTreeMap<String, Table> = BTreeMap::new();
        let mut col_table = HashMap::new();
        for i in 0..cols.rows.len() {
            let t = cols.cell(i, 0).unwrap_or_default().to_string();
            if INTERNAL_TABLES.contains(&t.as_str()) {
                continue;
            }
            let c = cols.cell(i, 1).unwrap_or_default().to_string();
            let entry = tables.entry(t.clone()).or_insert_with(|| Table {
                name: t.clone(),
                comment: cols.cell(i, 4).map(str::to_string),
                rows_est: cols.f64(i, 5).unwrap_or(0.0).max(0.0),
                cols: vec![],
            });
            entry.cols.push(Column {
                name: c.clone(),
                dtype: cols.cell(i, 2).unwrap_or_default().to_string(),
                comment: cols.cell(i, 3).map(str::to_string),
                n_distinct: nd.get(&(t.clone(), c.clone())).copied(),
            });
            let owners: &mut Vec<String> = col_table.entry(c).or_default();
            if !owners.contains(&t) {
                owners.push(t);
                owners.sort();
            }
        }
        Ok(Catalog { tables, col_table })
    }

    pub fn table(&self, t: &str) -> Option<&Table> {
        self.tables.get(t)
    }

    /// 由列名反查表：只有一张表含有该列时才确定（TPC-DS 这类带表前缀的列名总是如此）；
    /// 多张表同名的列（如 account_id）需要按口径涉及的表判断，见 `owners`。
    pub fn table_of(&self, col: &str) -> Option<&str> {
        match self.col_table.get(col).map(Vec::as_slice) {
            Some([t]) => Some(t.as_str()),
            _ => None,
        }
    }

    /// 含有该列的全部表。
    pub fn owners(&self, col: &str) -> &[String] {
        self.col_table.get(col).map(Vec::as_slice).unwrap_or(&[])
    }

    #[cfg(test)]
    pub fn from_tables(tables: Vec<Table>) -> Catalog {
        let mut col_table: HashMap<String, Vec<String>> = HashMap::new();
        for t in &tables {
            for c in &t.cols {
                col_table.entry(c.name.clone()).or_default().push(t.name.clone());
            }
        }
        for v in col_table.values_mut() {
            v.sort();
            v.dedup();
        }
        Catalog { tables: tables.into_iter().map(|t| (t.name.clone(), t)).collect(), col_table }
    }

    pub fn rows(&self, t: &str) -> f64 {
        self.table(t).map(|x| x.rows_est).unwrap_or(0.0)
    }

    /// 两表之间“名字对得上”的候选关联列：去掉表前缀后相同，或一方是另一方的后缀
    /// （如 ss_sold_date_sk ↔ d_date_sk）。返回 (a 的列, b 的列, 是否完全同名)。
    pub fn match_pairs(&self, a: &str, b: &str) -> Vec<(String, String, bool)> {
        let (Some(ta), Some(tb)) = (self.table(a), self.table(b)) else { return vec![] };
        let mut out = vec![];
        for ca in ta.cols.iter().filter(|c| id_like(&c.name)) {
            for cb in tb.cols.iter().filter(|c| id_like(&c.name)) {
                let (sa, sb) = (strip_prefix(&ca.name), strip_prefix(&cb.name));
                let exact = sa == sb;
                if exact || sa.ends_with(&format!("_{sb}")) || sb.ends_with(&format!("_{sa}")) {
                    out.push((ca.name.clone(), cb.name.clone(), exact));
                }
            }
        }
        out
    }
}

fn id_like(c: &str) -> bool {
    c.ends_with("_sk") || c.ends_with("_number") || c.ends_with("_id")
}

fn strip_prefix(c: &str) -> &str {
    c.split_once('_').map(|(_, r)| r).unwrap_or(c)
}

/// Fetch version fingerprints for all public tables in a single query.
pub async fn versions(db: &Db) -> Result<HashMap<String, TableVersion>> {
    versions_with_tracking(db, &VersionSources { transactional: false, batch_log: true }).await
}

pub async fn versions_with_tracking(db: &Db, sources: &VersionSources) -> Result<HashMap<String, TableVersion>> {
    let (counter, shape, join) = if sources.transactional {
        (
            "v.v, ",
            " || coalesce(v.stamp,'') || case when not v.tracked then pg_current_snapshot()::text else '' end",
            "left join public.mavra_version_state v on v.table_name=c.relname",
        )
    } else {
        ("", "", "")
    };
    let batch = if sources.batch_log {
        "coalesce((select max(b.batch_id) from public.etl_batch_log b where b.table_name = c.relname), 0)"
    } else {
        "0"
    };
    let sql = format!(
        "select c.relname, \
                    coalesce({counter}s.n_tup_ins + s.n_tup_upd + s.n_tup_del, 0), \
                    {batch}, \
                    md5(x.cols{shape}), x.cols \
             from pg_class c join pg_namespace n on n.oid = c.relnamespace \
             {join} left join pg_stat_user_tables s on s.relid = c.oid \
             cross join lateral (select coalesce(string_agg(a.attname || ':' || format_type(a.atttypid, a.atttypmod), ',' order by a.attnum), '') as cols \
                                 from pg_attribute a where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped) x \
             where n.nspname = 'public' and c.relkind in ('r','p')"
    );
    let rows = db.query(QKind::Meta, &sql).await?;
    let mut out = HashMap::new();
    for i in 0..rows.rows.len() {
        let t = rows.cell(i, 0).unwrap_or_default().to_string();
        out.insert(
            t,
            TableVersion {
                dml: rows.i64(i, 1).unwrap_or(0),
                batch: rows.i64(i, 2).unwrap_or(0),
                schema: rows.cell(i, 3).unwrap_or_default().to_string(),
                cols: rows.cell(i, 4).unwrap_or_default().to_string(),
            },
        );
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn join_input_must_reference_real_columns() {
        let tables = ["left", "right"]
            .into_iter()
            .map(|name| {
                (
                    name.into(),
                    Table {
                        name: name.into(),
                        comment: None,
                        rows_est: 1.0,
                        cols: vec![Column { name: "id".into(), dtype: "integer".into(), comment: None, n_distinct: None }],
                    },
                )
            })
            .collect();
        let cat = Catalog { tables, col_table: HashMap::new() };
        let valid = vec![("id".into(), "id".into())];
        assert!(cat.validate_join("left", "right", &valid).is_ok());
        assert!(cat.validate_join("left", "right", &vec![]).is_err());
        assert!(cat.validate_join("left", "left", &valid).is_err());
        assert!(cat.validate_join("left", "missing", &valid).is_err());
        assert!(cat.validate_join("left", "right", &vec![valid[0].clone(), valid[0].clone()]).is_err());
        for name in ["missing", "id); select 1; --"] {
            assert!(cat.validate_join("left", "right", &vec![(name.into(), "id".into())]).is_err());
        }
    }
}
