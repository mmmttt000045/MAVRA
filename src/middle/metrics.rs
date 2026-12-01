//! Analytical metric definition lifecycle: admission gates (`G1`–`G7`), semantic lookup, condition-level maintenance,
//! `REPEATABLE READ` snapshot-bound execution, and restricted repair under source replay (`G8`) and historical invariance (`G9`).

use super::{inc, join_key, outcome_text, scope_prefix, snap_key, task_key, ver_sig, Ctx, Maint, Middle, SqlCall, TaskLog, LOOKUP_NOTE};
use crate::catalog::{self, TableVersion};
use crate::checks::{same_on, Check, On, Outcome, SCALE_FACTOR};
use crate::db::QKind;
use crate::knowledge::{BadPath, Basis, Content, Entry, Example, JoinKind, JoinPath, Metric, Status, TimeSpec, TimeStrategy};
use crate::metric::{self, Answer, Ask, Draft, Trajectory};
use crate::sqlscan;
use anyhow::{ensure, Result};
use serde::Serialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::time::Instant;

/// find_metric 每次最多返回的条目数（各组相同的检索预算）。
const FIND_BUDGET: usize = 3;

/// 覆盖条件的容差：事实表关联不上时间维度的行占比最多比准入基线高 0.1 个百分点。
const COVERAGE_TOLERANCE: f64 = 0.001;

/// 发布时在源快照上物化的紧凑历史摘要：所读事实列的 128 位多集指纹、逐桶序列值与源请求期间桶集合。
#[derive(Clone, Debug)]
pub struct HistorySummary {
    pub cols: Vec<String>,
    pub fp: HashMap<String, (String, String)>,
    pub series: HashMap<String, Option<String>>,
    pub ask_buckets: BTreeSet<String>,
}

/// 验证证据：来源任务、判题值与各门槛记录。不随 find_metric 返回。
#[derive(Clone, Debug, Serialize)]
pub struct MetricEvidence {
    pub task: String,
    pub ask: Ask,
    pub decimals: u32,
    pub value: Option<Answer>,
    /// 轨迹发生时的表版本
    pub versions: BTreeMap<String, TableVersion>,
    pub gates: Vec<Value>,
    /// 同结构口径被其他轨迹再次得出的次数（只作佐证，不改变状态）
    pub corroborations: u32,
    pub repaired: bool,
    /// 学习题的判题查询，供保留学习快照时的 G8 回归重算期望值
    pub judge: Option<String>,
    /// 已发布的优化修订数（等价且更省的改写）
    #[serde(default)]
    pub optimized: u32,
    /// 源快照上已物化的历史摘要桶数（摘要内容随检查点保存，不展开到诊断 JSON）
    #[serde(default)]
    pub history_buckets: usize,
    #[serde(skip)]
    pub history: Option<HistorySummary>,
    /// 正在修复的前一修订（G9 在上次验证的快照或物化摘要上比较它的历史序列）；修复回归结束后清空
    #[serde(skip)]
    pub prev: Option<Metric>,
}

pub(super) enum Checked {
    Valid(Entry),
    /// 附带给 Agent 看的原因
    Unavailable(Entry, String),
    Missing,
}

enum Breach {
    /// 逐写入撤销：不检查条件，依赖表有写入即撤销
    Write(String),
    Schema(String),
    Join {
        idx: usize,
        path: Option<JoinPath>,
        reason: String,
    },
    Time(String),
    /// 事实行被内连接排除（关联不上维度的比例超过基线）；不在受限修复范围
    Coverage(String),
    /// 事实行无法归入期间（时间关联丢行比例超过基线）。日期维度方式下，受限修复尝试日期键的另一种编码
    TimeCoverage(String),
    Grain(String),
    /// 优化修订新增的前提不成立（日期键不再按月连续）：前一修订的条件仍成立时恢复前一修订，否则失效
    Premise(String),
    /// 过滤或度量读到的列空值占比超过基线：行静默丢失；不在受限修复范围
    NullFrac(String),
    /// 度量的月中位数超出准入范围的倍数：可能换了单位或口径，需业务方确认；不在受限修复范围
    Scale(String),
}

impl Breach {
    fn reason(&self) -> String {
        match self {
            Breach::Write(r)
            | Breach::Schema(r)
            | Breach::Time(r)
            | Breach::Coverage(r)
            | Breach::TimeCoverage(r)
            | Breach::Grain(r)
            | Breach::Premise(r)
            | Breach::NullFrac(r)
            | Breach::Scale(r)
            | Breach::Join { reason: r, .. } => r.clone(),
        }
    }
}

fn blocked(s: &Status) -> Option<String> {
    match s {
        Status::Valid => None,
        Status::Revoked(r) => Some(format!("已撤销：{r}")),
        Status::Candidate(_) => Some("修复待验证或未通过验证，暂不可用".to_string()),
    }
}

/// Invalid execution evidence does not erase the previously learned business
/// meaning. The historical mapping is a repair hint, never an executable grant.
fn unavailable_view(e: &Entry, reason: &str) -> Value {
    let mut value = json!({"key": e.key, "revision": e.revision, "status": reason,
        "execution_allowed": false, "historical_mapping_valid": false});
    if let Some(m) = metric_of(e) {
        value["business_semantics"] = json!({"name": m.name, "aliases": m.aliases,
            "definition": m.definition, "time_role": m.time.as_ref().map(|t| &t.role)});
        value["historical_mapping"] = json!({"fact": m.fact, "measure": m.measure,
            "business_key": m.grain, "time": m.time, "joins": m.joins, "filters": m.filters});
    }
    value["note"] = json!("保留历史业务含义供理解；旧映射和执行证据已经失效，不可声明为有效引用。重新验证当前记录粒度、关联及时间映射后再计算，保持原业务度量与时间归属；证据不足时请求澄清。");
    value
}

/// 结构依赖只看口径引用的列（`used`）：引用列都在且类型不变时，无关列的增删不算结构变化。
/// 没有列信息时按整表结构指纹判断。
fn schema_breach(
    e: &Entry,
    used: &BTreeMap<String, BTreeSet<String>>,
    cur: &HashMap<String, TableVersion>,
    changed: &[String],
) -> Option<Breach> {
    for t in changed {
        let (Some(now), Some(then)) = (cur.get(t), e.deps.get(t)) else { return Some(Breach::Schema(format!("表 {t} 不存在"))) };
        if now.schema == then.schema {
            continue;
        }
        match used.get(t).filter(|_| !then.cols.is_empty()) {
            Some(cols) => {
                if let Some(c) = cols.iter().find(|c| now.col_sig(c) != then.col_sig(c)) {
                    return Some(Breach::Schema(format!("表 {t} 的列 {c} 已删除或改变类型")));
                }
            }
            None => return Some(Breach::Schema(format!("表 {t} 的结构已变化"))),
        }
    }
    None
}

fn squash(s: &str) -> String {
    sqlscan::expression_key(s)
}

/// 已通过的 `known` 蕴含 `c` 通过：同表、同过滤的键唯一性，`known` 的键列是 `c` 的子集。
/// 检查只统计键列全不为空且满足过滤的行；键列变多时这些行只会变少，子集键唯一则超集键也唯一。
fn implies(known: &Check, c: &Check) -> bool {
    let norm = |f: &Option<String>| f.as_deref().map(squash).unwrap_or_default();
    match (known, c) {
        // 去重前已唯一，去重后当然唯一
        (
            Check::KeyUnique { table: t1, cols: c1, filter: f1 },
            Check::KeyUnique { table: t2, cols: c2, filter: f2 } | Check::DistinctKeyUnique { table: t2, cols: c2, filter: f2 },
        ) => t1 == t2 && norm(f1) == norm(f2) && c1.iter().all(|x| c2.contains(x)),
        _ => false,
    }
}

/// 同一条件：键唯一性按表、列集合与过滤 token 比较，保留字符串值，其他检查要求完全相同。
fn same_cond(a: &Check, b: &Check) -> bool {
    let norm = |f: &Option<String>| f.as_deref().map(squash).unwrap_or_default();
    let same = |t1: &String, c1: &[String], f1: &Option<String>, t2: &String, c2: &[String], f2: &Option<String>| {
        t1 == t2 && c1.iter().collect::<BTreeSet<_>>() == c2.iter().collect::<BTreeSet<_>>() && norm(f1) == norm(f2)
    };
    match (a, b) {
        (Check::KeyUnique { table: t1, cols: c1, filter: f1 }, Check::KeyUnique { table: t2, cols: c2, filter: f2 })
        | (Check::DistinctKeyUnique { table: t1, cols: c1, filter: f1 }, Check::DistinctKeyUnique { table: t2, cols: c2, filter: f2 }) => {
            same(t1, c1, f1, t2, c2, f2)
        }
        _ => a == b,
    }
}

pub(super) type Gate = std::result::Result<(), String>;

pub(super) fn record(gates: &mut Vec<Value>, gate: &str, r: Gate) -> Option<(String, String)> {
    match r {
        Ok(()) => {
            gates.push(json!({"gate": gate, "pass": true}));
            None
        }
        Err(e) => {
            gates.push(json!({"gate": gate, "pass": false, "reason": e}));
            Some((gate.to_string(), e))
        }
    }
}

/// 门槛不通过就停止，返回 (门槛, 原因)。
macro_rules! gate {
    ($gates:expr, $name:expr, $r:expr) => {
        if let Some(f) = record($gates, $name, $r) {
            return Ok(Some(f));
        }
    };
}

/// `sub` 中每个过滤都出现在 `sup` 的同表条件里。
fn covers(sup: &BTreeMap<String, String>, sub: &BTreeMap<String, String>) -> bool {
    sub.iter().all(|(t, f)| sup.get(t).is_some_and(|x| sqlscan::contains_filter(x, f)))
}

pub(super) fn metric_of(e: &Entry) -> Option<&Metric> {
    if let Content::Metric(m) = &e.content {
        Some(m)
    } else {
        None
    }
}

pub(super) fn view(e: &Entry) -> Value {
    let Some(m) = metric_of(e) else { return Value::Null };
    let mut v = serde_json::to_value(m).unwrap_or_default();
    // 条件基线只供维护使用，不给智能体看
    if let Some(o) = v.as_object_mut() {
        o.remove("null_base");
        o.remove("scale_base");
    }
    v["key"] = json!(e.key);
    v["revision"] = json!(e.revision);
    v["depends_on"] = json!(e.deps);
    v
}

/// 覆盖条件：每条事实都应能归入某个期间。日期维度方式：事实表按时间键关联时间维度后的行数与事实表行数比较，
/// 读事实表与维度表，任一有写入都要重查；日期列方式：日期列非空的行占比。
fn coverage_check(m: &Metric) -> Option<Check> {
    let t = m.time.as_ref()?;
    if t.is_column() {
        let (table, col) = t.column_of(&m.fact);
        return Some(Check::DateCoverage { table, col });
    }
    if let Some(alias) = &t.key_alias {
        return Some(Check::KeyAliasCoverage {
            fact: m.fact.clone(),
            fact_col: t.fact_col.clone(),
            dim: t.dim.clone(),
            dim_col: t.dim_col.clone(),
            alias: alias.clone(),
        });
    }
    Some(Check::RowConservation {
        left: m.fact.clone(),
        right: t.dim.clone(),
        on: vec![(t.fact_col.clone(), t.dim_col.clone())],
        lf: None,
        rf: None,
    })
}

/// 第 `idx` 个连接（内连接）的完整性条件，按事实行计（两侧都不带过滤；过滤排除的行属于口径本身）。左表是事实表时比较
/// 事实表与关联后的行数；雪花型连接的左表是此前关联到的维表，这时取从事实表沿路径到达左表的事实行中关联不上右表的占比——
/// 只数维表的行会把“一个热门商品失去类别”算成很小的比例，而它可能是大半事实。
fn join_coverage(m: &Metric, idx: usize) -> Check {
    let j = &m.joins[idx];
    let star = || Check::RowConservation { left: j.left.clone(), right: j.right.clone(), on: j.on.clone(), lf: None, rf: None };
    if j.left == m.fact {
        return star();
    }
    let mut path = vec![(j.left.clone(), j.right.clone(), j.on.clone())];
    let mut cur = j.left.clone();
    while cur != m.fact {
        let Some(p) = m.joins[..idx].iter().find(|x| x.right == cur) else { return star() };
        path.push((p.left.clone(), p.right.clone(), p.on.clone()));
        cur = p.left.clone();
    }
    path.reverse();
    Check::PathCoverage { fact: m.fact.clone(), path }
}

/// 关联不上的行占比（空键或孤儿键）。
fn loss_of(o: &Outcome) -> f64 {
    (1.0 - o.metrics["join_ratio"].as_f64().unwrap_or(1.0)).max(0.0)
}

/// 规范 SQL 实际作用于事实表的过滤：口径过滤与各关联上的事实表过滤（`metric::compile` 都放进 WHERE），去重后合取。
/// 裸列按事实表限定（与 `metric::compile` 相同），写法不同的同一过滤（`is_current = 1` 与 `lineitem.is_current = 1`）
/// 得到同一条件，检查结论在定义间复用。
fn fact_filter(m: &Metric) -> Option<String> {
    let own = |f: &String| metric::qualify_owned_filter(&m.fact, f).unwrap_or_else(|_| f.clone());
    let mut fs: Vec<String> = vec![];
    for f in m.filters.get(&m.fact).into_iter().chain(m.joins.iter().filter_map(|j| j.filters.get(&m.fact))).map(own) {
        if !fs.iter().any(|x| squash(x) == squash(&f)) {
            fs.push(f);
        }
    }
    match fs.as_slice() {
        [] => None,
        [f] => Some(f.clone()),
        _ => Some(fs.iter().map(|f| format!("({f})")).collect::<Vec<_>>().join(" and ")),
    }
}

/// 粒度条件。键列排序，使列顺序不同的同一条件得到相同的检查键（在途合并按检查键进行）。
/// 去重修复后的定义读去除完全重复行的事实表，粒度条件是去重后的键唯一性。
pub(super) fn grain_check(m: &Metric) -> Check {
    let mut cols = m.grain.clone();
    cols.sort();
    if m.dedup {
        Check::DistinctKeyUnique { table: m.fact.clone(), cols, filter: fact_filter(m) }
    } else {
        Check::KeyUnique { table: m.fact.clone(), cols, filter: fact_filter(m) }
    }
}

/// 去重修复的前提：事实表上（带口径过滤）确有重复的键，且每个重复键的各行在所有列上都相同。
/// 这时任何过滤都对同一键的各行一视同仁，过滤修复不可能既恢复唯一又不丢键，去重是唯一的受限修复。
fn exact_duplicates(m: &Metric) -> Check {
    match grain_check(m) {
        Check::KeyUnique { table, cols, filter } => Check::DistinctKeyUnique { table, cols, filter },
        c => c,
    }
}

/// 日期键修复后的唯一性条件：维度键与另一种编码合起来仍唯一。
fn alias_unique_check(t: &TimeSpec) -> Option<Check> {
    let alias = t.key_alias.as_ref()?;
    Some(Check::KeyAliasUnique { dim: t.dim.clone(), dim_col: t.dim_col.clone(), alias: alias.clone() })
}

/// 日期键的候选编码：日期维度上每个 DATE 列的 yyyymmdd 整数与自 1970-01-01 起的天数（数据仓库常见的两种日期键）。
/// 事实表日期键须为整数列。
fn date_key_encodings(dim: &catalog::Table, fact_type: &str) -> Vec<String> {
    if !(matches!(fact_type, "integer" | "bigint" | "smallint") || fact_type.starts_with("numeric")) {
        return vec![];
    }
    let mut out = vec![];
    for c in dim.cols.iter().filter(|c| c.dtype == "date") {
        out.push(format!("to_char({}.{}, 'YYYYMMDD')::int", dim.name, c.name));
        out.push(format!("({}.{} - date '1970-01-01')", dim.name, c.name));
    }
    out
}

/// 日期键连续条件：期间谓词按日期键范围过滤的修订所依赖（`TimeStrategy::KeyRange`）。
pub(super) fn time_contiguity_check(t: &TimeSpec) -> Check {
    Check::DateKeysContiguous { dim: t.dim.clone(), key: t.dim_col.clone(), year_col: t.year_col.clone(), month_col: t.month_col.clone() }
}

/// 条件 NotNull 的列：过滤（口径与关联上的，任一表）与度量读到的列。日期列由覆盖条件维护，关联键由连接完整性维护，不重复。
fn predicate_columns(m: &Metric, cat: &catalog::Catalog) -> Vec<(String, String)> {
    let tables = m.tables();
    let mut skip: BTreeSet<(String, String)> = BTreeSet::new();
    if let Some(t) = &m.time {
        skip.insert(if t.is_column() { t.column_of(&m.fact) } else { (m.fact.clone(), t.fact_col.clone()) });
    }
    for j in &m.joins {
        for (l, r) in &j.on {
            skip.insert((j.left.clone(), l.clone()));
            skip.insert((j.right.clone(), r.clone()));
        }
    }
    let mut out = BTreeSet::new();
    let exprs = std::iter::once(&m.measure).chain(m.filters.values()).chain(m.joins.iter().flat_map(|j| j.filters.values()));
    for e in exprs {
        for w in sqlscan::words(e) {
            for t in cat.owners(&w).iter().filter(|t| tables.contains(*t)) {
                let k = (t.clone(), w.clone());
                if !skip.contains(&k) {
                    out.insert(k);
                }
            }
        }
    }
    out.into_iter().collect()
}

/// 条件 MeasureScale 的列：度量读到的事实表数值列（不含粒度键、日期键与关联键）。
fn scale_columns(m: &Metric, cat: &catalog::Catalog) -> Vec<String> {
    let Some(f) = cat.table(&m.fact) else { return vec![] };
    let mut keys: BTreeSet<String> = m.grain.iter().map(|c| c.to_lowercase()).collect();
    if let Some(t) = &m.time {
        keys.insert(t.fact_col.to_lowercase());
    }
    for j in m.joins.iter().filter(|j| j.left == m.fact) {
        keys.extend(j.on.iter().map(|(l, _)| l.to_lowercase()));
    }
    let numeric = |d: &str| ["numeric", "decimal", "integer", "bigint", "smallint", "double", "real"].iter().any(|x| d.starts_with(x));
    let mut out = BTreeSet::new();
    for w in sqlscan::words(&m.measure) {
        if f.col(&w).is_some_and(|c| numeric(&c.dtype)) && !keys.contains(&w) {
            out.insert(w);
        }
    }
    out.into_iter().collect()
}

fn scale_check(m: &Metric, col: &str) -> Option<Check> {
    let (from, month, tables) = metric::month_source(m)?;
    Some(Check::MeasureScale { fact: m.fact.clone(), col: col.to_string(), from, month, tables })
}

/// 度量尺度是否在准入范围内：各月中位数都落在 [下界 / K, 上界 × K]；没有可统计的月份时不作判断。
fn scale_ok(base: (f64, f64), o: &Outcome) -> bool {
    match (o.metrics["lo"].as_f64(), o.metrics["hi"].as_f64()) {
        (Some(lo), Some(hi)) => lo >= base.0 / SCALE_FACTOR && hi <= base.1 * SCALE_FACTOR,
        _ => true,
    }
}

/// 条件的判定：直接看检查结论、按丢行比例与基线比较，或按度量尺度范围比较。
#[derive(Clone, Copy, Debug)]
pub(super) enum Accept {
    Pass,
    LossAtMost(f64),
    Scale(f64, f64),
}

impl Accept {
    pub(super) fn ok(self, o: &Outcome) -> bool {
        match self {
            Accept::Pass => o.pass,
            Accept::LossAtMost(b) => loss_of(o) <= b,
            Accept::Scale(lo, hi) => scale_ok((lo, hi), o),
        }
    }

    /// 几个修订共用一个检查时取最严的判定（每个修订的条件都要成立）。
    fn tighter(self, other: Accept) -> Accept {
        match (self, other) {
            (Accept::LossAtMost(a), Accept::LossAtMost(b)) => Accept::LossAtMost(a.min(b)),
            (Accept::Scale(a, b), Accept::Scale(c, d)) => Accept::Scale(a.max(c), b.min(d)),
            (x, _) => x,
        }
    }
}

/// 绑定快照执行要核对的条件（与 `metric_breach` 维护的条件一致）：各关联一侧的键唯一性、内连接的完整性（附准入基线）、
/// 时间维度键的唯一性（日期维度方式）、覆盖（附准入基线）、粒度；日期键范围修订另加日期键连续。
/// 过滤与度量读到的列的空值条件、度量尺度条件（有准入基线的列）。返回条件与判定。
fn value_conditions(m: &Metric) -> Vec<(Check, Accept)> {
    let mut out = vec![];
    for (k, b) in &m.null_base {
        if let Some((t, c)) = k.split_once('.') {
            out.push((Check::NotNull { table: t.to_string(), col: c.to_string() }, Accept::LossAtMost(b + COVERAGE_TOLERANCE)));
        }
    }
    for (k, (lo, hi)) in &m.scale_base {
        if let Some(c) = k.split_once('.').and_then(|(_, c)| scale_check(m, c)) {
            out.push((c, Accept::Scale(*lo, *hi)));
        }
    }
    out
}

/// 返回条件与判定。
fn bound_conditions(m: &Metric) -> Vec<(Check, Accept)> {
    let mut out = vec![];
    for (i, j) in m.joins.iter().enumerate() {
        let mut cols: Vec<String> = j.on.iter().map(|(_, r)| r.clone()).collect();
        cols.sort();
        out.push((Check::KeyUnique { table: j.right.clone(), cols, filter: j.filters.get(&j.right).cloned() }, Accept::Pass));
        if j.kind == JoinKind::Inner {
            out.push((join_coverage(m, i), Accept::LossAtMost(j.orphan_ratio + COVERAGE_TOLERANCE)));
        }
    }
    if let Some(t) = &m.time {
        if !t.is_column() {
            out.push((Check::KeyUnique { table: t.dim.clone(), cols: vec![t.dim_col.clone()], filter: None }, Accept::Pass));
            if let Some(c) = alias_unique_check(t) {
                out.push((c, Accept::Pass));
            }
        }
        if let Some(c) = coverage_check(m) {
            out.push((c, Accept::LossAtMost(t.loss_ratio + COVERAGE_TOLERANCE)));
        }
        if t.strategy == TimeStrategy::KeyRange {
            out.push((time_contiguity_check(t), Accept::Pass));
        }
    }
    out.extend(value_conditions(m));
    out.push((grain_check(m), Accept::Pass));
    out
}

/// 参数相关的运行期检查：日期维度对请求期间的覆盖，以及按维度切片时动态接入关联的唯一性与覆盖。
fn request_conditions(m: &Metric, ask: &Ask, extra: &[crate::knowledge::JoinRef]) -> Vec<(Check, Accept)> {
    let mut out = vec![];
    if let Some(t) = m.time.as_ref().filter(|t| !t.is_column()) {
        for (p, min_months) in ask.period_requirements() {
            out.push((
                Check::PeriodCovered {
                    dim: t.dim.clone(),
                    key: t.dim_col.clone(),
                    year_col: t.year_col.clone(),
                    month_col: t.month_col.clone(),
                    year: p.year,
                    m1: p.m1,
                    m2: p.m2,
                    min_months,
                },
                Accept::Pass,
            ));
        }
    }
    for j in extra {
        let mut cols: Vec<String> = j.on.iter().map(|(_, r)| r.clone()).collect();
        cols.sort();
        out.push((Check::KeyUnique { table: j.right.clone(), cols, filter: j.filters.get(&j.right).cloned() }, Accept::Pass));
        if j.left == m.fact {
            let base = j.loss_ratio.max(j.orphan_ratio);
            out.push((
                Check::PathCoverage { fact: m.fact.clone(), path: vec![(j.left.clone(), j.right.clone(), j.on.clone())] },
                Accept::LossAtMost(base + COVERAGE_TOLERANCE),
            ));
        }
    }
    out
}

fn parse_fps(r: &crate::db::Rows) -> HashMap<String, (String, String)> {
    r.rows.iter().filter_map(|x| Some((x.first()?.clone()?, (x.get(1)?.clone()?, x.get(2)?.clone().unwrap_or_default())))).collect()
}

fn parse_series(r: &crate::db::Rows) -> HashMap<String, Option<String>> {
    r.rows.iter().filter_map(|x| Some((x.first()?.clone()?, x.get(1).cloned().flatten()))).collect()
}

fn parse_buckets(r: &crate::db::Rows) -> BTreeSet<String> {
    r.rows.iter().filter_map(|x| x.first()?.clone()).collect()
}

fn compare_bucket_series(
    fp_old: &HashMap<String, (String, String)>,
    s_old: &HashMap<String, Option<String>>,
    fp_now: &HashMap<String, (String, String)>,
    s_now: &HashMap<String, Option<String>>,
    empty_zero: bool,
    decimals: u32,
) -> (usize, usize, Option<String>) {
    let mut keys: BTreeSet<&String> = s_old.keys().chain(s_now.keys()).collect();
    if empty_zero {
        keys.extend(fp_old.keys());
    }
    let norm = |m: &HashMap<String, Option<String>>, b: &String| -> Option<(String, Answer)> {
        match m.get(b).cloned().flatten() {
            Some(s) => Some((s.clone(), metric::parse_answer(&s))),
            None if empty_zero => Some(("0".into(), metric::parse_answer("0"))),
            None => None,
        }
    };
    let (mut compared, mut moved, mut example) = (0usize, 0usize, None);
    for b in keys {
        if !fp_old.contains_key(b) || fp_old.get(b) != fp_now.get(b) {
            continue;
        }
        let (old_v, now_v) = (norm(s_old, b), norm(s_now, b));
        if old_v.is_none() && now_v.is_none() {
            continue;
        }
        compared += 1;
        let same = match (&old_v, &now_v) {
            (Some((_, a)), Some((_, c))) => metric::same_value(c, a, decimals),
            _ => false,
        };
        if !same {
            moved += 1;
            let left = old_v.map(|(s, _)| s).unwrap_or_else(|| "NULL".into());
            let right = now_v.map(|(s, _)| s).unwrap_or_else(|| "NULL".into());
            example.get_or_insert_with(|| format!("{b}: {left} → {right}"));
        }
    }
    (compared, moved, example)
}

/// 两个修订除去重外计算相同：事实表、度量、粒度、时间归属（含日期键编码与策略）、关联（两侧、键、方式、过滤）与口径过滤。
/// 名称、示例、基线与关联的统计字段不参与比较。
fn same_computation(a: &Metric, b: &Metric) -> bool {
    let time =
        |m: &Metric| m.time.as_ref().map(|t| (t.fact_col.clone(), t.dim.clone(), t.dim_col.clone(), t.key_alias.clone(), t.strategy));
    let joins =
        |m: &Metric| m.joins.iter().map(|j| (j.left.clone(), j.right.clone(), j.on.clone(), j.kind, j.filters.clone())).collect::<Vec<_>>();
    a.fact == b.fact
        && a.measure == b.measure
        && a.grain == b.grain
        && a.filters == b.filters
        && time(a) == time(b)
        && joins(a) == joins(b)
        && a.entity.is_none()
        && b.entity.is_none()
}

/// 在同一个只读快照里执行两条查询（`schema` 给出时以它为 search_path，即同一库里保存的学习时数据）。
async fn snapshot_pair(db: &crate::db::Db, schema: Option<&str>, a: &str, b: &str) -> Result<(crate::db::Rows, crate::db::Rows)> {
    let snap = db.snapshot().await?;
    if let Some(s) = schema {
        snap.query(QKind::Metric, &format!("set local search_path to \"{s}\"")).await?;
    }
    let x = snap.query(QKind::Metric, a).await?;
    let y = snap.query(QKind::Metric, b).await?;
    snap.commit().await?;
    Ok((x, y))
}

impl TaskLog {
    /// 参与最终答案的查询：used 与 derivation 引用的编号；两者都没有时取全部。
    fn used_calls(&self, traj: &Trajectory) -> Vec<&SqlCall> {
        let mut used: BTreeSet<usize> = traj.used.iter().filter_map(|r| metric::ref_index(r)).collect();
        if let Some(d) = &traj.derivation {
            used.extend(metric::refs_in(d).unwrap_or_default());
        }
        self.calls.iter().filter(|c| used.is_empty() || used.contains(&c.index)).collect()
    }

    /// 按 derivation 重算并与答案核对。
    pub fn verify(&self, traj: &Trajectory) -> std::result::Result<Answer, String> {
        let results: BTreeMap<usize, Value> = self.calls.iter().map(|c| (c.index, c.result.clone())).collect();
        metric::verify_chain(traj, &results)
    }

    /// 计算链涉及表的版本；链条中途版本变化视为快照不一致。
    fn chain_versions(&self, traj: &Trajectory) -> std::result::Result<BTreeMap<String, TableVersion>, String> {
        let mut v = BTreeMap::new();
        for c in self.used_calls(traj) {
            for (t, x) in &c.deps {
                if let Some(prev) = v.insert(t.clone(), x.clone()) {
                    if prev != *x {
                        return Err(format!("表 {t} 在计算链中途发生了变化"));
                    }
                }
            }
        }
        Ok(v)
    }
}

impl Middle {
    pub(super) fn mfk(&self, ctx: &Ctx, key: &str) -> String {
        format!("{}|{}", scope_prefix(self.cfg.metric_scope, ctx), key)
    }

    pub(super) fn metric_event(&self, v: Value) {
        self.metric_events.lock().push(v);
    }

    /// 取出并清空指标经验事件（实验按阶段切分）。
    pub fn take_metric_events(&self) -> Vec<Value> {
        std::mem::take(&mut *self.metric_events.lock())
    }

    fn is_repaired(&self, fk: &str) -> bool {
        self.metric_evidence.lock().get(fk).is_some_and(|x| x.repaired)
    }

    /// 全部指标条目：(完整键, 条目, 验证证据)。
    pub fn metric_entries(&self) -> Vec<(String, Entry, Option<MetricEvidence>)> {
        let entries: Vec<(String, Entry)> =
            self.store.scan("").into_iter().filter(|(_, e)| matches!(e.content, Content::Metric(_))).collect();
        let ev = self.metric_evidence.lock();
        entries
            .into_iter()
            .map(|(k, e)| {
                let x = ev.get(&k).cloned();
                (k, e, x)
            })
            .collect()
    }

    pub fn metric_report(&self) -> Value {
        let entries: Vec<Value> = self
            .metric_entries()
            .into_iter()
            .map(|(fk, e, ev)| {
                json!({"full_key": fk, "key": e.key, "revision": e.revision, "status": e.status, "created_by": e.created_by,
                       "hits": e.hits, "consumers": e.consumers, "depends_on": e.deps, "metric": metric_of(&e), "evidence": ev})
            })
            .collect();
        json!({"entries": entries})
    }

    // ───────────────────────── 提炼与晋升 ─────────────────────────

    /// 提炼器输入：题面、计算链 SQL、被拦下的写法与元数据。不含业务行和结果值。
    pub fn extract_input(&self, ctx: &Ctx, traj: &Trajectory, log: &TaskLog) -> Value {
        let calls = log.used_calls(traj);
        let mut tables = BTreeSet::new();
        for c in &calls {
            tables.extend(sqlscan::tables(&c.sql, &self.cat));
        }
        let meta: Vec<Value> = tables
            .iter()
            .filter_map(|t| self.cat.table(t))
            .map(|t| {
                let cols: Vec<Value> = t.cols.iter().map(|c| json!({"name": c.name, "type": c.dtype, "comment": c.comment})).collect();
                json!({"table": t.name, "comment": t.comment, "columns": cols})
            })
            .collect();
        let list: Vec<&String> = tables.iter().collect();
        let mut joins = vec![];
        for (i, a) in list.iter().enumerate() {
            for b in &list[i + 1..] {
                if let Some(Entry { content: Content::Join { paths, .. }, status: Status::Valid, .. }) =
                    self.store.get(&self.fk(ctx, &join_key(a, b)))
                {
                    for p in paths {
                        joins.push(json!({"left": p.left, "right": p.right, "on": p.on, "filters": p.filters,
                                          "cardinality": p.cardinality(), "loss_ratio": p.loss_ratio}));
                    }
                }
            }
        }
        let grains: Vec<Value> = tables
            .iter()
            .filter_map(|t| match self.store.get(&self.fk(ctx, &format!("grain:{t}"))) {
                Some(Entry { content: Content::Profile(g), status: Status::Valid, .. }) => Some(g),
                _ => None,
            })
            .collect();
        let rejected: Vec<Value> = log.rejections.iter().map(|r| json!({"sql": r["sql"], "reason": r["reason"]})).collect();
        let chain: Vec<Value> = calls.iter().map(|c| json!({"ref": format!("r{}", c.index), "sql": c.sql})).collect();
        json!({
            "question": traj.question,
            "chain": chain,
            "derivation": traj.derivation.clone().or_else(|| traj.used.first().cloned()),
            "rejected": rejected,
            "tables": meta,
            "verified_joins": joins,
            "grain_filters": grains,
        })
    }

    /// 提交一条提炼结果：依次过 G1–G7，全部通过才在授权范围内共享，否则保持候选。
    pub async fn submit_metric(&self, ctx: &Ctx, draft: Draft, traj: &Trajectory, log: &TaskLog) -> Result<Value> {
        let mut m = draft.metric;
        m.basis = traj.basis.clone();
        let sql = draft.example_sql.trim().trim_end_matches(';').trim().to_string();
        let example_ref = sql.clone();
        m.examples = vec![Example { question: traj.question.clone(), sql }];
        let mut gates = vec![];
        let failed = self.promotion_gates(ctx, &mut m, traj, log, &mut gates).await?;
        let task = traj.task.clone();
        let base = format!("metric:{}", m.name.trim());
        let prefix = self.mfk(ctx, &base);
        let existing: Vec<(String, Entry)> =
            self.store.scan(&prefix).into_iter().filter(|(k, _)| *k == prefix || k.starts_with(&format!("{prefix}#"))).collect();
        let same = existing.iter().find(|(_, e)| metric_of(e).is_some_and(|x| metric::same_structure(x, &m))).cloned();
        if let Some((k, e)) = same.as_ref().filter(|(_, e)| e.status == Status::Valid) {
            let v = match &failed {
                None => {
                    if let Some(ev) = self.metric_evidence.lock().get_mut(k) {
                        ev.corroborations += 1;
                    }
                    json!({"event": "corroborated", "key": e.key, "revision": e.revision, "task": task, "gates": gates})
                }
                Some((g, r)) => {
                    json!({"event": "candidate", "key": e.key, "task": task, "failed_gate": g, "reason": r, "gates": gates,
                           "note": "同结构的有效条目已存在，未覆盖"})
                }
            };
            self.metric_event(v.clone());
            return Ok(v);
        }
        let (fk, rev) = match &same {
            Some((k, e)) => (k.clone(), self.next_revision(k, e.revision)),
            None if existing.is_empty() => (prefix.clone(), 0),
            None => (format!("{prefix}#{}", existing.len() + 1), 0),
        };
        let key = fk.split_once('|').map_or_else(|| fk.clone(), |(_, k)| k.to_string());
        let deps = self.deps_for(&m.tables()).await?;
        let guards = vec![grain_check(&m)];
        let history = if failed.is_none() && m.entity.is_none() { self.materialize_history(&m, &traj.ask).await.ok() } else { None };
        let history_buckets = history.as_ref().map_or(0, |h| h.fp.len());
        let mut e = self.new_entry(ctx, &key, Content::Metric(Box::new(m)), deps, guards);
        e.revision = rev;
        e.status = match &failed {
            None => Status::Valid,
            Some((g, r)) => Status::Candidate(format!("{g}：{r}")),
        };
        self.store.put(&fk, e);
        let evidence = MetricEvidence {
            prev: None,
            task: task.clone(),
            ask: traj.ask.clone(),
            decimals: traj.decimals,
            value: log.verify(traj).ok(),
            versions: log.chain_versions(traj).unwrap_or_default(),
            gates: gates.clone(),
            corroborations: 0,
            repaired: false,
            judge: if self.cfg.g8_example { Some(example_ref) } else { traj.judge.clone() },
            optimized: 0,
            history_buckets,
            history,
        };
        self.metric_evidence.lock().insert(fk, evidence);
        let v = json!({
            "event": if failed.is_none() { "promoted" } else { "candidate" },
            "key": key, "revision": rev, "task": task,
            "failed_gate": failed.as_ref().map(|f| f.0.clone()), "reason": failed.as_ref().map(|f| f.1.clone()), "gates": gates,
        });
        self.metric_event(v.clone());
        Ok(v)
    }

    async fn promotion_gates(
        &self,
        ctx: &Ctx,
        m: &mut Metric,
        traj: &Trajectory,
        log: &TaskLog,
        gates: &mut Vec<Value>,
    ) -> Result<Option<(String, String)>> {
        gate!(gates, "G1", if matches!(m.basis, Basis::None) { Err("没有口径依据".into()) } else { Ok(()) });
        let value = match (traj.judged, log.verify(traj)) {
            (false, _) => return Ok(record(gates, "G2", Err("来源任务未被独立判定为成功".into()))),
            (true, Err(e)) => return Ok(record(gates, "G2", Err(format!("计算链：{e}")))),
            (true, Ok(v)) => {
                record(gates, "G2", Ok(()));
                v
            }
        };
        gate!(gates, "G3", self.static_gate(ctx, m, &traj.ask).await?);
        gate!(gates, "G4", self.grain_gate(ctx, m, false).await);
        let example = m.examples.first().map(|x| x.sql.clone()).unwrap_or_default();
        gate!(gates, "G5", self.review_gate(ctx, &example).await?);
        let g6 = match log.chain_versions(traj) {
            Ok(v) => {
                let cur = self.deps_for(&v.keys().cloned().collect::<Vec<_>>()).await?;
                if cur == v {
                    self.value_gate(&example, &value, traj.decimals).await
                } else {
                    Err("数据快照已变化，无法复现".into())
                }
            }
            Err(e) => Err(e),
        };
        gate!(gates, "G6", g6);
        let g7 = match metric::compile(m, &traj.ask) {
            Ok(sql) => self.value_gate(&sql, &value, traj.decimals).await,
            Err(e) => Err(format!("{e:#}")),
        };
        gate!(gates, "G7", g7);
        Ok(None)
    }

    /// 维护评测用：直接提交一条给定口径（不经提炼），走 G3、G4、G5 与字段复现（规范 SQL 对判题查询在当前快照上的结果）。
    /// 各组使用同一批口径与同一判题查询，维护对照不受提炼随机性影响；判题查询同时供修复后的 G8 使用。
    pub async fn seed_metric(&self, ctx: &Ctx, mut m: Metric, ask: Ask, decimals: u32, judge: &str) -> Result<Value> {
        m.basis = Basis::Confirmed { by: "maint-bench".into() };
        let sql = metric::compile(&m, &ask)?;
        m.examples = vec![Example { question: format!("{}（学习参数）", m.name), sql }];
        let mut gates = vec![];
        let (failed, source_value) = self.seed_gates(ctx, &mut m, &ask, decimals, judge, &mut gates).await?;
        let key = format!("metric:{}", m.name.trim());
        let fk = self.mfk(ctx, &key);
        let deps = self.deps_for(&m.tables()).await?;
        let guards = vec![grain_check(&m)];
        let history = if failed.is_none() && m.entity.is_none() { self.materialize_history(&m, &ask).await.ok() } else { None };
        let history_buckets = history.as_ref().map_or(0, |h| h.fp.len());
        let mut e = self.new_entry(ctx, &key, Content::Metric(Box::new(m)), deps.clone(), guards);
        // 重新提交（逐写入撤销组的重新提炼）得到新修订号
        e.revision = self.store.get(&fk).map_or(0, |x| self.next_revision(&fk, x.revision));
        e.status = match &failed {
            None => Status::Valid,
            Some((g, r)) => Status::Candidate(format!("{g}：{r}")),
        };
        self.store.put(&fk, e);
        let evidence = MetricEvidence {
            prev: None,
            task: key.clone(),
            ask,
            decimals,
            value: source_value,
            versions: deps,
            gates: gates.clone(),
            corroborations: 0,
            repaired: false,
            judge: Some(judge.to_string()),
            optimized: 0,
            history_buckets,
            history,
        };
        self.metric_evidence.lock().insert(fk.clone(), evidence);
        let revision = self.store.get(&fk).map_or(0, |x| x.revision);
        Ok(json!({"key": key, "revision": revision, "promoted": failed.is_none(), "failed_gate": failed.as_ref().map(|f| f.0.clone()),
                  "reason": failed.as_ref().map(|f| f.1.clone()), "gates": gates}))
    }

    /// 在源快照的一个只读事务中物化逐桶序列、128 位事实多集指纹与源请求期间桶集合，供无学习快照库时的修复回归使用。
    async fn materialize_history(&self, m: &Metric, ask: &Ask) -> Result<HistorySummary> {
        let cols: Vec<String> = metric::columns(m, &self.cat).get(&m.fact).map(|s| s.iter().cloned().collect()).unwrap_or_default();
        let fp_sql = metric::compile_fact_fingerprint(m, &cols)?;
        let s_sql = metric::compile_series(m)?;
        let ask_sql = metric::compile_ask_buckets(m, ask)?;
        let snap = self.db.snapshot().await?;
        let fp_rows = snap.query(QKind::Metric, &fp_sql).await?;
        let s_rows = snap.query(QKind::Metric, &s_sql).await?;
        let ask_rows = snap.query(QKind::Metric, &ask_sql).await?;
        snap.commit().await?;
        Ok(HistorySummary { cols, fp: parse_fps(&fp_rows), series: parse_series(&s_rows), ask_buckets: parse_buckets(&ask_rows) })
    }

    async fn seed_gates(
        &self,
        ctx: &Ctx,
        m: &mut Metric,
        ask: &Ask,
        decimals: u32,
        judge: &str,
        gates: &mut Vec<Value>,
    ) -> Result<(Option<(String, String)>, Option<Answer>)> {
        if let Some(f) = record(gates, "G3", self.static_gate(ctx, m, ask).await?) {
            return Ok((Some(f), None));
        }
        // 条件级维护下准入也复用同一粒度条件在当前版本上的结论（与修复回归相同）
        if let Some(f) = record(gates, "G4", self.grain_gate(ctx, m, self.cfg.cond_reuse).await) {
            return Ok((Some(f), None));
        }
        let example = m.examples.first().map(|x| x.sql.clone()).unwrap_or_default();
        if let Some(f) = record(gates, "G5", self.review_gate(ctx, &example).await?) {
            return Ok((Some(f), None));
        }
        let mut source_val = None;
        let g7 = match self.vquery(QKind::Metric, judge).await {
            Ok(r) => {
                let expect = metric::parse_answer(r.cell(0, 0).unwrap_or("NULL"));
                let res = self.value_gate(&example, &expect, decimals).await;
                if res.is_ok() {
                    source_val = Some(expect);
                }
                res
            }
            Err(e) => Err(format!("判题查询失败：{e:#}")),
        };
        if let Some(f) = record(gates, "G7", g7) {
            return Ok((Some(f), None));
        }
        Ok((None, source_val))
    }

    /// G3：表列存在；关联属于已验证路径且方向一致、包含路径要求的过滤；聚合表达式与过滤只引用口径内的表；
    /// 非时间连接必须从事实表指向一侧；过滤不含题目参数；必需的粒度过滤都在。
    /// 顺带按已验证路径填写关联的键、基数、丢行比例与修订号。
    pub(super) async fn static_gate(&self, ctx: &Ctx, m: &mut Metric, ask: &Ask) -> Result<Gate> {
        macro_rules! bad {
            ($($t:tt)*) => { return Ok(Err(format!($($t)*))) };
        }
        for t in m.tables() {
            if self.cat.table(&t).is_none() {
                bad!("表 {t} 不存在");
            }
            if !ctx.role.allows(&t) {
                bad!("无权访问表 {t}");
            }
        }
        let Some(fact) = self.cat.table(&m.fact) else { bad!("事实表 {} 不存在", m.fact) };
        if m.grain.is_empty() {
            bad!("缺少粒度键");
        }
        if let Some(c) = m.grain.iter().find(|c| fact.col(c).is_none()) {
            bad!("粒度列 {c} 不在表 {}", m.fact);
        }
        let time = m.time.clone();
        if let Some(t) = &time {
            if !matches!(t.grain.as_str(), "day" | "month" | "year") {
                bad!("时间粒度应为 day / month / year：{}", t.grain);
            }
            if t.role.trim().is_empty() {
                bad!("没有写明时间角色");
            }
            if t.is_column() {
                // 日期列方式：列在事实表或口径关联到的表上，类型是 DATE / TIMESTAMP；准入时日期为空的行占比作为覆盖基线
                let (tb, c) = t.column_of(&m.fact);
                match self.cat.table(&tb).and_then(|x| x.col(&c)) {
                    None => bad!("日期列 {tb}.{c} 不存在"),
                    Some(col) if !(col.dtype.starts_with("date") || col.dtype.starts_with("timestamp")) => {
                        bad!("日期列 {tb}.{c} 的类型是 {}，不是 DATE / TIMESTAMP", col.dtype)
                    }
                    Some(_) => {}
                }
                if tb != m.fact && !m.joins.iter().any(|j| j.right == tb) {
                    bad!("日期列所在的表 {tb} 不在口径的关联中");
                }
                if let Some(c) = coverage_check(m) {
                    let (o, _) = self.cond_outcome(ctx, &c, false).await?;
                    if let Some(tm) = m.time.as_mut() {
                        tm.loss_ratio = loss_of(&o);
                    }
                }
            }
        }
        if let Some(t) = time.as_ref().filter(|t| !t.is_column()) {
            if fact.col(&t.fact_col).is_none() {
                bad!("时间键 {} 不在事实表 {}", t.fact_col, m.fact);
            }
            let Some(dim) = self.cat.table(&t.dim) else { bad!("日期维度 {} 不存在", t.dim) };
            if let Some(c) = [&t.dim_col, &t.year_col, &t.month_col].into_iter().find(|c| dim.col(c).is_none()) {
                bad!("维度列 {}.{c} 不存在", t.dim);
            }
            let on = vec![(t.fact_col.clone(), t.dim_col.clone())];
            match self.definition_verdict(ctx, &m.fact, &t.dim, &on, false).await?.0 {
                Ok(p) => {
                    // 日期键修复后的定义按两种编码关联，覆盖基线取两种编码下的丢行比例
                    let loss = match alias_unique_check(t) {
                        Some(u) => {
                            let (uo, _) = self.cond_outcome(ctx, &u, false).await?;
                            if !uo.pass {
                                bad!("日期键两种编码出现重叠：{}", outcome_text(&u, &uo));
                            }
                            let c = coverage_check(m).expect("日期维度方式有覆盖条件");
                            loss_of(&self.cond_outcome(ctx, &c, false).await?.0)
                        }
                        None => p.loss_ratio,
                    };
                    if let Some(tm) = m.time.as_mut() {
                        tm.loss_ratio = loss;
                    }
                }
                Err(x) => bad!("时间关联 {}={} 未通过验证：{}", t.fact_col, t.dim_col, x.reason),
            }
            // 提炼器有时把时间关联也写进 joins；规范编译会另加时间关联，重复会使 G7 报“表名被指定多次”
            let flip = vec![(t.dim_col.clone(), t.fact_col.clone())];
            let fact = m.fact.clone();
            m.joins.retain(|j| {
                let tables = (j.left == fact && j.right == t.dim) || (j.left == t.dim && j.right == fact);
                !(tables && (j.on == on || j.on == flip))
            });
        }
        if let Err(e) = metric::check_join_orientation(m) {
            bad!("{e}");
        }
        let mut allowed: BTreeSet<String> = [m.fact.clone()].into_iter().collect();
        let coverage: Vec<Check> = (0..m.joins.len()).map(|i| join_coverage(m, i)).collect();
        for (i, j) in m.joins.iter_mut().enumerate() {
            if self.cat.validate_join(&j.left, &j.right, &j.on).is_err() {
                bad!("关联 {}⋈{} 的列不存在或重复", j.left, j.right);
            }
            let p = match self.definition_verdict(ctx, &j.left, &j.right, &j.on, false).await?.0 {
                Ok(p) => p,
                Err(x) => bad!("关联 {}⋈{} 不是已验证路径：{}", j.left, j.right, x.reason),
            };
            if p.left != j.left || p.right != j.right {
                bad!("关联方向与已验证路径不一致：多侧应为 {}，一侧应为 {}", p.left, p.right);
            }
            if !covers(&j.filters, &p.filters) {
                bad!("关联 {}⋈{} 缺少已验证路径要求的过滤 {:?}", j.left, j.right, p.filters);
            }
            for (t, f) in &j.filters {
                if t != &j.left && t != &j.right {
                    bad!("关联过滤所在表 {t} 不在该关联中");
                }
                if let Err(e) = metric::check_filter(&m.fact, t, f, time.as_ref(), ask, &self.cat) {
                    bad!("关联过滤 {t}：{e}");
                }
            }
            let jk = join_key(&j.left, &j.right);
            j.revision = self.store.get(&self.fk(ctx, &jk)).map_or(0, |e| e.revision);
            j.key = jk;
            j.cardinality = p.cardinality().to_string();
            j.loss_ratio = p.loss_ratio;
            // 内连接排除关联不上的行：记下准入时的比例，作为完整性条件的基线
            if j.kind == JoinKind::Inner {
                let (o, _) = self.cond_outcome(ctx, &coverage[i], false).await?;
                j.orphan_ratio = loss_of(&o);
            }
            allowed.insert(j.left.clone());
            allowed.insert(j.right.clone());
        }
        // 提炼器常照抄智能体 SQL 里的表别名，规范 SQL 不起别名：先把别名改写成表名再检查
        m.measure = metric::qualify_aliases(&m.measure, &allowed, &self.cat);
        for (t, f) in m.filters.iter_mut() {
            *f = metric::qualify_aliases(f, &[t.clone()].into_iter().collect(), &self.cat);
        }
        let extra = if m.entity.is_some() { metric::FEATURE_WORDS } else { &[] };
        if let Err(e) = metric::check_expr_with(&m.measure, &allowed, &self.cat, extra) {
            bad!("聚合表达式：{e}");
        }
        for (t, f) in &m.filters {
            if !allowed.contains(t) {
                bad!("过滤所在表 {t} 不在口径中");
            }
            if let Err(e) = metric::check_filter(&m.fact, t, f, time.as_ref(), ask, &self.cat) {
                bad!("过滤 {t}：{e}");
            }
        }
        for t in &allowed {
            if let Some(Entry { content: Content::Profile(g), status: Status::Valid, .. }) =
                self.store.get(&self.fk(ctx, &format!("grain:{t}")))
            {
                let f = g["filter"].as_str().unwrap_or_default().to_string();
                let has = |x: Option<&String>| x.is_some_and(|x| sqlscan::contains_filter(x, &f));
                if !has(m.filters.get(t)) && !m.joins.iter().any(|j| has(j.filters.get(t))) {
                    bad!("表 {t} 需要粒度过滤 {f}");
                }
            }
        }
        self.fill_baselines(ctx, m).await;
        Ok(Ok(()))
    }

    /// 条件 NotNull 与 MeasureScale 的准入基线。只补还没有基线的列：修复后的修订保留原基线，修复新引入的列取当前数据。
    /// 基线查询失败时该列不设条件（不影响准入）。
    async fn fill_baselines(&self, ctx: &Ctx, m: &mut Metric) {
        for (t, c) in predicate_columns(m, &self.cat) {
            let k = format!("{t}.{c}");
            if m.null_base.contains_key(&k) {
                continue;
            }
            if let Ok((o, _)) = self.cond_outcome(ctx, &Check::NotNull { table: t, col: c }, false).await {
                m.null_base.insert(k, loss_of(&o));
            }
        }
        for c in scale_columns(m, &self.cat) {
            let k = format!("{}.{c}", m.fact);
            if m.scale_base.contains_key(&k) {
                continue;
            }
            let Some(chk) = scale_check(m, &c) else { continue };
            if let Ok((o, _)) = self.cond_outcome(ctx, &chk, false).await {
                if let (Some(lo), Some(hi)) = (o.metrics["lo"].as_f64(), o.metrics["hi"].as_f64()) {
                    if lo > 0.0 {
                        m.scale_base.insert(k, (lo, hi));
                    }
                }
            }
        }
    }

    /// G4：事实表在粒度键上唯一（带口径过滤）。`reuse`：同一条件在当前版本上已有结论就复用（条件级维护的修复回归用）；
    /// 晋升时各组都重新执行。
    pub(super) async fn grain_gate(&self, ctx: &Ctx, m: &Metric, reuse: bool) -> Gate {
        let c = grain_check(m);
        let r = if reuse {
            self.cond_check(ctx, &c, QKind::Metric).await.map(|x| x.0)
        } else {
            self.exec_check(ctx, &c, QKind::Metric).await.map(|x| x.0)
        };
        match r {
            Ok(o) if o.pass => Ok(()),
            Ok(o) => Err(format!("{}：{}", c.describe(), outcome_text(&c, &o))),
            Err(e) => Err(format!("执行失败：{e:#}")),
        }
    }

    /// 条件结论复用：读到的表在当前版本上已有同一条件的有效结论（来自其他定义、关联守卫或更早的检查）就复用；
    /// 没有同一条件时，已通过的更弱条件（同表同过滤、键列更少的键唯一性）蕴含本条件通过；都没有才执行（相同检查在途合并）。
    /// 返回结论与来源：reused / implied / executed / merged。
    pub(super) async fn cond_check(&self, ctx: &Ctx, c: &Check, kind: QKind) -> Result<(Outcome, &'static str)> {
        let deps = self.deps_for(&c.tables()).await?;
        let known: Vec<(Check, Outcome)> = self
            .store
            .scan(&self.fk(ctx, "check:"))
            .into_iter()
            .filter(|(_, x)| x.status == Status::Valid && x.deps == deps)
            .filter_map(|(_, x)| match x.content {
                Content::CheckResult { check, outcome } => Some((check, outcome)),
                _ => None,
            })
            .collect();
        if let Some((_, o)) = known.iter().find(|(k, _)| same_cond(k, c)) {
            return Ok((o.clone(), "reused"));
        }
        if let Some((_, o)) = known.iter().find(|(k, o)| o.pass && implies(k, c)) {
            return Ok((o.clone(), "implied"));
        }
        let (o, merged) = self.exec_check(ctx, c, kind).await?;
        Ok((o, if merged { "merged" } else { "executed" }))
    }

    /// G5：示例是单条只读查询，并通过 run_sql 的执行前审查。
    pub(super) async fn review_gate(&self, ctx: &Ctx, sql: &str) -> Result<Gate> {
        let s = sql.trim().trim_end_matches(';').trim();
        let low = s.to_lowercase();
        if !(low.starts_with("select") || low.starts_with("with")) || s.contains(';') {
            return Ok(Err("示例不是单条只读查询".into()));
        }
        let tables: Vec<String> = sqlscan::tables(s, &self.cat).into_iter().collect();
        if let Err(e) = self.allowed(ctx, &tables.iter().map(String::as_str).collect::<Vec<_>>()) {
            return Ok(Err(format!("{e:#}")));
        }
        Ok(match self.review_sql(ctx, s, &tables).await? {
            None => Ok(()),
            Some(rej) => Err(format!("审查拦下：{}", rej["reason"].as_str().unwrap_or_default())),
        })
    }

    /// 执行 SQL，第一行须有一个单元格在答案精度上等于 `expect`（示例 SQL 常把中间量与结果放在同一行；
    /// 规范 SQL 只有一列）；执行失败算不通过。
    /// G8 的学习时快照版本：参照查询与替代修订在同一个只读事务里执行，数据是学习时快照——单独的快照库
    /// （`schema` 为空），或同一库里保存学习时数据的模式（以它为 search_path）。
    pub(super) async fn learned_snapshot_gate(
        &self,
        db: &crate::db::Db,
        schema: Option<&str>,
        reference: &str,
        sql: &str,
        decimals: u32,
    ) -> Gate {
        let run = async {
            let snap = db.snapshot().await?;
            if let Some(schema) = schema {
                snap.query(QKind::Metric, &format!("set local search_path to \"{schema}\"")).await?;
            }
            let r = snap.query(QKind::Metric, reference).await;
            let c = snap.query(QKind::Metric, sql).await;
            snap.commit().await?;
            Ok::<_, anyhow::Error>((r, c))
        };
        match run.await {
            Err(e) => Err(format!("学习时快照不可用：{e:#}")),
            Ok((Err(e), _)) => Err(format!("参照查询在学习时快照上失败：{e:#}")),
            Ok((_, Err(e))) => Err(format!("替代修订在学习时快照上执行失败：{e:#}")),
            Ok((Ok(r), Ok(c))) => {
                let expect = metric::parse_answer(r.cell(0, 0).unwrap_or("NULL"));
                match c.rows.first() {
                    None => Err("学习时快照上结果为空".into()),
                    Some(row) if row.iter().flatten().any(|v| metric::same_value(&metric::parse_answer(v), &expect, decimals)) => Ok(()),
                    Some(_) => Err(format!("学习时快照上结果 {} 与参照 {expect:?} 不一致", c.cell(0, 0).unwrap_or("NULL"))),
                }
            }
        }
    }

    async fn value_gate(&self, sql: &str, expect: &Answer, decimals: u32) -> Gate {
        match self.vquery(QKind::Metric, sql).await {
            Err(e) => Err(format!("执行失败：{e:#}")),
            Ok(r) => match r.rows.first() {
                None => Err("结果为空".into()),
                Some(row) if row.iter().flatten().any(|c| metric::same_value(&metric::parse_answer(c), expect, decimals)) => Ok(()),
                Some(_) => Err(format!("结果 {} 与期望 {expect:?} 不一致", r.cell(0, 0).unwrap_or("NULL"))),
            },
        }
    }

    // ───────────────────────── 查找、守护与执行端检查 ─────────────────────────

    /// Tool `find_metric`: resolves published metric definitions in scope and validates their derived conditions
    /// before serving. When `MAVRA_LOOKUP_URL` (`MiddleConfig::lookup_url`) is configured, delegates candidate
    /// recall and peer-difference cross-encoder scoring (`Hit / Diffs / Refer / Miss`) to `tools/lookup/service.py`;
    /// otherwise uses deterministic name/alias matching.
    pub async fn find_metric(&self, ctx: &Ctx, query: &str, tables: &[String]) -> Result<Value> {
        if self.lookup_exhausted(ctx) {
            self.note_find(ctx, &[]);
            return Ok(json!({"metrics": [], "note": LOOKUP_NOTE}));
        }
        if let Some(url) = &self.cfg.lookup_url {
            return self.find_metric_neural(ctx, url, query, tables).await;
        }
        let q = query.trim().to_lowercase();
        let prefix = format!("{}|metric:", scope_prefix(self.cfg.metric_scope, ctx));
        let (mut hits, mut unavailable, mut found) = (vec![], vec![], vec![]);
        // 本任务里已经完整返回过的条目只给出键与版本，不再重复整段口径
        let shown: Vec<(String, u32)> = self.tasks.lock().get(&task_key(ctx)).map(|l| l.found.clone()).unwrap_or_default();
        for (fk, e) in self.store.scan(&prefix) {
            let Some(m) = metric_of(&e) else { continue };
            // 从未晋升的候选不对外提供，也不暴露
            if matches!(e.status, Status::Candidate(_)) && !self.is_repaired(&fk) {
                continue;
            }
            let names: Vec<String> =
                std::iter::once(&m.name).chain(&m.aliases).map(|n| n.trim().to_lowercase()).filter(|n| !n.is_empty()).collect();
            let name_ok = !q.is_empty() && names.iter().any(|n| n.contains(&q) || q.contains(n.as_str()));
            let table_ok = tables.is_empty() || m.tables().iter().any(|t| tables.contains(t));
            if !name_ok || !table_ok {
                continue;
            }
            if hits.len() + unavailable.len() >= FIND_BUDGET {
                break;
            }
            match self.metric_check(ctx, &fk).await? {
                Checked::Valid(e) => {
                    self.store.update(&fk, |x| {
                        x.hits += 1;
                        x.consumers.insert(ctx.agent.clone());
                    });
                    if shown.contains(&(e.key.clone(), e.revision)) {
                        hits.push(
                            json!({"key": e.key, "revision": e.revision, "name": m.name, "note": "本任务中已返回过这条口径的完整内容"}),
                        );
                    } else {
                        hits.push(view(&e));
                    }
                    found.push((e.key.clone(), e.revision));
                }
                Checked::Unavailable(e, r) => unavailable.push(unavailable_view(&e, &r)),
                Checked::Missing => {}
            }
        }
        self.note_find(ctx, &found);
        let mut v = json!({"metrics": hits, "ambiguous": hits.len() > 1});
        if !unavailable.is_empty() {
            v["unavailable"] = json!(unavailable);
        }
        if hits.is_empty() {
            v["note"] = json!(if unavailable.is_empty() {
                "没有匹配的已验证指标口径；请直接查看表结构与数据计算"
            } else {
                "匹配口径的执行证据已失效；unavailable 保留原业务含义及历史映射。先修复并验证当前映射，再按原口径作答；不能把旧映射当成可执行的有效定义。无法可靠恢复时请求澄清"
            });
        }
        Ok(v)
    }

    async fn find_metric_neural(&self, ctx: &Ctx, url: &str, query: &str, tables: &[String]) -> Result<Value> {
        let prefix = format!("{}|metric:", scope_prefix(self.cfg.metric_scope, ctx));
        let shown: Vec<(String, u32)> = self.tasks.lock().get(&task_key(ctx)).map(|l| l.found.clone()).unwrap_or_default();
        let mut by_key: HashMap<String, (String, Entry)> = HashMap::new();
        let mut defs = vec![];
        for (fk, e) in self.store.scan(&prefix) {
            let Some(m) = metric_of(&e) else { continue };
            if matches!(e.status, Status::Candidate(_)) && !self.is_repaired(&fk) {
                continue;
            }
            if !tables.is_empty() && !m.tables().iter().any(|t| tables.contains(t)) {
                continue;
            }
            defs.push(lookup_descriptor(&e, m));
            by_key.insert(e.key.clone(), (fk, e));
        }
        if defs.is_empty() || query.trim().is_empty() {
            self.note_find(ctx, &[]);
            return Ok(json!({"resolution": "Miss", "metrics": [], "ambiguous": false,
                             "note": "没有匹配的已验证指标口径；请直接查看表结构与数据计算"}));
        }
        let resolved = query_lookup_service(url, query, tables, &defs).await?;
        let decision = resolved["decision"].as_str().unwrap_or("Miss");
        let keys: Vec<String> = resolved["keys"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|x| x.as_str().map(str::to_string))
            .take(if decision == "Hit" { FIND_BUDGET } else { 8 })
            .collect();
        let (mut hits, mut unavailable, mut found) = (vec![], vec![], vec![]);
        for key in &keys {
            let Some((fk, _)) = by_key.get(key) else { continue };
            match self.metric_check(ctx, fk).await? {
                Checked::Valid(e) => {
                    let m_name = metric_of(&e).map(|m| m.name.clone()).unwrap_or_default();
                    if decision == "Hit" || decision == "Diffs" {
                        self.store.update(fk, |x| {
                            x.hits += 1;
                            x.consumers.insert(ctx.agent.clone());
                        });
                        found.push((e.key.clone(), e.revision));
                    }
                    if shown.contains(&(e.key.clone(), e.revision)) {
                        hits.push(
                            json!({"key": e.key, "revision": e.revision, "name": m_name, "note": "本任务中已返回过这条口径的完整内容"}),
                        );
                    } else {
                        hits.push(view(&e));
                    }
                }
                Checked::Unavailable(e, r) => unavailable.push(unavailable_view(&e, &r)),
                Checked::Missing => {}
            }
        }
        self.note_find(ctx, &found);
        Ok(format_neural_resolution(decision, hits, unavailable, &resolved))
    }

    /// 开场投递（MAVRA 的会话起始下发，同 RelBench 的 `mavra-push`）：题面里出现的已发布指标名称或别名（至少 4 个字符；
    /// 一个命中的名称是另一个命中名称的一部分时只留较长者），经与 `find_metric` 相同的守护后以精简卡片交给智能体：
    /// 键、修订、名称、业务口径与定义中已有的表（不含示例 SQL 与证据）。只投递当前有效的条目，不占智能体的查找次数。
    pub async fn deliver_metrics(&self, ctx: &Ctx, question: &str) -> Result<Vec<Value>> {
        let q = question.to_lowercase();
        let prefix = format!("{}|metric:", scope_prefix(self.cfg.metric_scope, ctx));
        let mut hits: Vec<(String, String)> = vec![];
        for (fk, e) in self.store.scan(&prefix) {
            let Some(m) = metric_of(&e) else { continue };
            if matches!(e.status, Status::Candidate(_)) && !self.is_repaired(&fk) {
                continue;
            }
            let best = std::iter::once(&m.name)
                .chain(&m.aliases)
                .map(|n| n.trim().to_lowercase())
                .filter(|n| n.chars().count() >= 4 && q.contains(n.as_str()))
                .max_by_key(|n| n.chars().count());
            if let Some(n) = best {
                hits.push((fk, n));
            }
        }
        let names: Vec<String> = hits.iter().map(|(_, n)| n.clone()).collect();
        hits.retain(|(_, n)| !names.iter().any(|o| o.len() > n.len() && o.contains(n.as_str())));
        let (mut cards, mut found) = (vec![], vec![]);
        for (fk, _) in hits.into_iter().take(FIND_BUDGET) {
            if let Checked::Valid(e) = self.metric_check(ctx, &fk).await? {
                let Some(m) = metric_of(&e) else { continue };
                self.store.update(&fk, |x| {
                    x.hits += 1;
                    x.consumers.insert(ctx.agent.clone());
                });
                cards.push(json!({"key": e.key, "revision": e.revision, "name": m.name, "definition": m.definition,
                                  "tables_in_definition": m.tables()}));
                found.push((e.key.clone(), e.revision));
            }
        }
        if self.cfg.record && !found.is_empty() {
            self.tasks.lock().entry(task_key(ctx)).or_default().found.extend(found);
        }
        Ok(cards)
    }

    /// 查找时的守护。依赖表没有变化直接返回；有变化时按 `metric_maint` 维护一次。
    /// 同一定义、同一依赖版本的维护在途合并：并发的使用者等同一个结论，不重复撤销与修复。
    pub(super) async fn metric_check(&self, ctx: &Ctx, fk: &str) -> Result<Checked> {
        let Some(e) = self.store.get(fk) else { return Ok(Checked::Missing) };
        if metric_of(&e).is_none() || !e.deps.keys().all(|t| ctx.role.allows(t)) {
            return Ok(Checked::Missing);
        }
        if let Some(r) = blocked(&e.status) {
            // 正在维护（已撤销、修复回归中）：加入那次维护，结束后读最新状态（维护刚结束时也重读一次）
            if self.cfg.wait_repair {
                let pending = self.maint_inflight.lock().get(fk).cloned();
                if let Some(key) = pending {
                    self.flight_v.run(self.cfg.singleflight, &key, || async { Ok(Value::Null) }).await?;
                    self.metric_event(json!({"event": "repair_waited", "key": e.key, "revision": e.revision, "agent": ctx.agent}));
                }
                return Ok(match self.store.get(fk) {
                    Some(x) if x.status == Status::Valid => Checked::Valid(x),
                    Some(x) => {
                        let r = blocked(&x.status).unwrap_or_default();
                        Checked::Unavailable(x, r)
                    }
                    None => Checked::Missing,
                });
            }
            return Ok(Checked::Unavailable(e, r));
        }
        if self.cfg.metric_maint == Maint::Off {
            return Ok(Checked::Valid(e));
        }
        let cur = self.versions().await?;
        if e.deps.iter().all(|(t, v)| cur.get(t) == Some(v)) {
            return Ok(Checked::Valid(e));
        }
        let key = format!("maint:{fk}@{}", ver_sig(&e.deps));
        self.maint_inflight.lock().insert(fk.to_string(), key.clone());
        let r = self
            .flight_v
            .run(self.cfg.singleflight, &key, || crate::timing::measure("maintenance", self.maintain(ctx, fk, &e, &cur)))
            .await;
        {
            let mut m = self.maint_inflight.lock();
            if m.get(fk) == Some(&key) {
                m.remove(fk);
            }
        }
        let (_, merged) = r?;
        if merged {
            self.metric_event(json!({"event": "maintenance_merged", "key": e.key, "revision": e.revision, "agent": ctx.agent}));
        }
        // 修复当场回归通过时这里读到的是新修订，本次请求即可使用
        Ok(match self.store.get(fk) {
            Some(x) if x.status == Status::Valid => Checked::Valid(x),
            Some(x) => {
                let r = blocked(&x.status).unwrap_or_default();
                Checked::Unavailable(x, r)
            }
            None => Checked::Missing,
        })
    }

    /// 依赖表有写入后的一次维护。结果分开记录：待验证后通过（refreshed）；条件不成立而正式撤销，随后受限修复
    /// （repaired / revoked）；逐写入撤销（revoked_on_write，只能重新提炼）。每个条件记下处理方式：
    /// skipped（读到的表未变化）、reused（同一版本已有结论）、executed、merged、forced（定义级强制重跑）、checked（交给关联经验判断）。
    async fn maintain(&self, ctx: &Ctx, fk: &str, e: &Entry, cur: &HashMap<String, TableVersion>) -> Result<Value> {
        let Some(m) = metric_of(e).cloned() else { return Ok(Value::Null) };
        // 读到旧条目之后、进入维护之前，别人已经维护完（刷新、撤销或修复）：不再重做，调用方重新读取最新状态
        if !self.store.get(fk).is_some_and(|x| x.revision == e.revision && x.deps == e.deps && x.status == Status::Valid) {
            let v = json!({"event": "maintenance_superseded", "key": e.key, "revision": e.revision, "agent": ctx.agent});
            self.metric_event(v.clone());
            return Ok(v);
        }
        let t0 = Instant::now();
        let before = self.db.meter.snap();
        let policy = self.cfg.metric_maint;
        let changed: Vec<String> = e.deps.iter().filter(|(t, v)| cur.get(*t) != Some(*v)).map(|(t, _)| t.clone()).collect();
        let mut conds = vec![];
        let breach = match policy {
            Maint::Off => None,
            Maint::Revoke => Some(Breach::Write(format!("依赖表 {} 有写入（逐写入撤销）", changed.join("、")))),
            Maint::Schema => schema_breach(e, &metric::columns(&m, &self.cat), cur, &changed),
            Maint::Definition | Maint::Condition => self.metric_breach(ctx, &m, e, cur, &changed, &mut conds).await?,
        };
        let outcome = match breach {
            None => {
                let deps: BTreeMap<String, TableVersion> =
                    e.deps.keys().filter_map(|t| cur.get(t).map(|v| (t.clone(), v.clone()))).collect();
                self.store.update(fk, |x| x.deps = deps);
                "refreshed"
            }
            Some(b) => {
                let reason = b.reason();
                let reextract = matches!(b, Breach::Write(_));
                let premise = matches!(b, Breach::Premise(_));
                self.revoke(fk, e, reason.clone(), !premise);
                self.retire(fk, e.revision, &reason);
                self.metric_event(json!({"event": "revoked", "key": e.key, "revision": e.revision, "reason": reason, "agent": ctx.agent,
                                         "policy": policy.name(), "reextract": reextract}));
                if !premise {
                    // 前一修订与失效的修订共有这条不成立的条件，同样不再可用
                    if let Some(p) = self.opt_prev.lock().remove(fk) {
                        self.retire(fk, p.revision, &reason);
                    }
                }
                if reextract {
                    "revoked_on_write"
                } else if premise {
                    if self.reinstate(ctx, fk, e, &reason).await? {
                        "reinstated"
                    } else {
                        "revoked"
                    }
                } else if m.entity.is_some() {
                    // 特征定义失效即撤下：受限修复的回归以单个答案值为准，特征没有这样的参照
                    "revoked"
                } else if !self.cfg.repair {
                    // 对照组（共享定义、全量重检、失败即失效）：不修复，使用者自行探查
                    "revoked"
                } else {
                    crate::timing::measure("repair", self.restricted_repair(ctx, fk, e, &m, b)).await?;
                    if let Some(now) = self.store.get(fk).filter(|x| x.status == Status::Valid) {
                        self.note_repaired(e, now.revision, &reason);
                        "repaired"
                    } else {
                        "revoked"
                    }
                }
            }
        };
        let d = crate::db::diff(&before, &self.db.meter.snap());
        let v = json!({
            "event": "maintenance", "policy": policy.name(), "key": e.key, "revision": e.revision, "agent": ctx.agent,
            "changed": changed, "conditions": conds, "outcome": outcome, "wall_ms": t0.elapsed().as_secs_f64() * 1000.0,
            // 计量取自全局计数，并发时会混入其他请求；维护评测按变化事件整体计量
            "db": {"queries": d.queries, "ms": d.db_ms, "by_kind": d.by_kind},
        });
        self.metric_event(v.clone());
        Ok(v)
    }

    /// 定义级与条件级重验共用的条件判断，按关联、时间关联、粒度的顺序，遇到第一个不成立的条件即返回。
    /// 定义级（Definition）：全部条件都重跑，关联与时间关联经验的守卫也强制重跑。
    /// 条件级（Condition）：只查读到了变化表的条件；关联与时间关联交给关联经验，由它按守卫涉及的表决定是否重跑；
    /// 关联经验在别处被修订或撤销（修订号变化、路径消失、过滤不再覆盖）时按待验证处理。开启 `cond_reuse` 时，
    /// 粒度条件与关联守卫复用同一版本上已有的结论。
    async fn metric_breach(
        &self,
        ctx: &Ctx,
        m: &Metric,
        e: &Entry,
        cur: &HashMap<String, TableVersion>,
        changed: &[String],
        conds: &mut Vec<Value>,
    ) -> Result<Option<Breach>> {
        if let Some(b) = schema_breach(e, &metric::columns(m, &self.cat), cur, changed) {
            return Ok(Some(b));
        }
        let force = self.cfg.metric_maint == Maint::Definition;
        let action = if force { "forced" } else { "checked" };
        let untouched = |tables: Option<Vec<String>>| tables.filter(|ts| !force && !ts.iter().any(|t| changed.contains(t)));
        for (idx, j) in m.joins.iter().enumerate() {
            let label = format!("关联 {}⋈{}", j.left, j.right);
            if let Some(ts) = untouched(self.join_cond(ctx, &j.left, &j.right, &j.on, Some(j.revision), &j.filters)) {
                conds.push(json!({"cond": label, "tables": ts, "action": "skipped"}));
                continue;
            }
            let (r, src) = self.definition_verdict(ctx, &j.left, &j.right, &j.on, force).await?;
            let breach = match r {
                Ok(p) if p.left == j.left && p.right == j.right => {
                    if covers(&j.filters, &p.filters) {
                        None
                    } else {
                        let reason = format!("关联 {}⋈{} 的已验证路径现在要求过滤 {:?}", j.left, j.right, p.filters);
                        Some(Breach::Join { idx, path: Some(p), reason })
                    }
                }
                Ok(p) => {
                    Some(Breach::Join { idx, path: None, reason: format!("关联 {}⋈{} 的多侧已变为 {}", j.left, j.right, p.left) })
                }
                Err(x) => {
                    Some(Breach::Join { idx, path: None, reason: format!("关联 {}⋈{} 不再成立：{}", j.left, j.right, x.reason) })
                }
            };
            conds.push(json!({"cond": label, "action": action, "source": src, "pass": breach.is_none()}));
            if breach.is_some() {
                return Ok(breach);
            }
        }
        // 内连接的完整性：关联不上右表任何行的左表行会被内连接排除；比例超过准入基线即不成立（不在受限修复范围）
        for (i, j) in m.joins.iter().enumerate().filter(|(_, j)| j.kind == JoinKind::Inner) {
            let c = join_coverage(m, i);
            let label = format!("关联完整 {}⋈{}", j.left, j.right);
            if !force && !c.tables().iter().any(|x| changed.contains(x)) {
                conds.push(json!({"cond": label, "tables": c.tables(), "action": "skipped"}));
                continue;
            }
            let (o, how) = self.cond_outcome(ctx, &c, force).await?;
            let loss = loss_of(&o);
            let pass = loss <= j.orphan_ratio + COVERAGE_TOLERANCE;
            let ms = if how == "executed" { o.ms } else { 0.0 };
            conds.push(json!({"cond": label, "tables": c.tables(), "action": how, "pass": pass,
                              "loss": loss, "baseline": j.orphan_ratio, "ms": ms}));
            if !pass {
                return Ok(Some(Breach::Coverage(format!(
                    "{} 中关联不上 {} 的行占比从 {:.2}% 升至 {:.2}%，这些事实被内连接排除",
                    j.left,
                    j.right,
                    j.orphan_ratio * 100.0,
                    loss * 100.0
                ))));
            }
        }
        if let Some(t) = &m.time {
            let on = vec![(t.fact_col.clone(), t.dim_col.clone())];
            let label = format!("时间关联 {}⋈{}", m.fact, t.dim);
            if t.is_column() {
                // 日期列方式没有时间关联，只维护覆盖
            } else if let Some(ts) = untouched(self.join_cond(ctx, &m.fact, &t.dim, &on, None, &BTreeMap::new())) {
                conds.push(json!({"cond": label, "tables": ts, "action": "skipped"}));
            } else {
                let (r, src) = self.definition_verdict(ctx, &m.fact, &t.dim, &on, force).await?;
                conds.push(json!({"cond": label, "action": action, "source": src, "pass": r.is_ok()}));
                if let Err(x) = r {
                    return Ok(Some(Breach::Time(format!("时间关联不再成立：{}", x.reason))));
                }
            }
            // 覆盖：每条事实都应能归入某个期间。关联不上时间维度的行占比超过准入基线即不成立
            if let Some(c) = coverage_check(m) {
                let label = match &c {
                    Check::DateCoverage { table, col } => format!("覆盖 {table}.{col}"),
                    _ => format!("覆盖 {}⋈{}", m.fact, t.dim),
                };
                if !force && !c.tables().iter().any(|x| changed.contains(x)) {
                    conds.push(json!({"cond": label, "tables": c.tables(), "action": "skipped"}));
                } else {
                    let (o, how) = self.cond_outcome(ctx, &c, force).await?;
                    let loss = loss_of(&o);
                    let pass = loss <= t.loss_ratio + COVERAGE_TOLERANCE;
                    let ms = if how == "executed" { o.ms } else { 0.0 };
                    conds.push(json!({"cond": label, "tables": c.tables(), "action": how, "pass": pass,
                                      "loss": loss, "baseline": t.loss_ratio, "ms": ms}));
                    if !pass {
                        let what = match &c {
                            Check::DateCoverage { table, col } => format!("{table} 中 {col} 为空的行"),
                            _ => format!("{} 中关联不上 {} 的行", m.fact, t.dim),
                        };
                        return Ok(Some(Breach::TimeCoverage(format!(
                            "{what}占比从 {:.2}% 升至 {:.2}%，部分事实无法归入期间",
                            t.loss_ratio * 100.0,
                            loss * 100.0
                        ))));
                    }
                }
            }
            // 日期键修复后的定义：两种编码合起来仍须唯一，否则一个事实键可能对应两个日期
            if let Some(c) = alias_unique_check(t) {
                let label = format!("日期键编码唯一 {}", t.dim);
                if !force && !changed.contains(&t.dim) {
                    conds.push(json!({"cond": label, "tables": [t.dim.clone()], "action": "skipped"}));
                } else {
                    let (o, how) = self.cond_outcome(ctx, &c, force).await?;
                    let ms = if how == "executed" { o.ms } else { 0.0 };
                    conds.push(json!({"cond": label, "tables": [t.dim.clone()], "action": how, "pass": o.pass, "ms": ms}));
                    if !o.pass {
                        return Ok(Some(Breach::Time(format!("日期键两种编码出现重叠：{}", outcome_text(&c, &o)))));
                    }
                }
            }
        }
        // 过滤与度量读到的列不应变空、度量不应换尺度；不成立时不在受限修复范围，定义暂停提供
        for (c, accept) in value_conditions(m) {
            let label = match &c {
                Check::NotNull { table, col } => format!("非空 {table}.{col}"),
                Check::MeasureScale { fact, col, .. } => format!("尺度 {fact}.{col}"),
                _ => c.describe(),
            };
            if !force && !c.tables().iter().any(|x| changed.contains(x)) {
                conds.push(json!({"cond": label, "tables": c.tables(), "action": "skipped"}));
                continue;
            }
            let (o, how) = self.cond_outcome(ctx, &c, force).await?;
            let pass = accept.ok(&o);
            let ms = if how == "executed" { o.ms } else { 0.0 };
            conds.push(json!({"cond": label, "tables": c.tables(), "action": how, "pass": pass, "metrics": o.metrics, "ms": ms}));
            if !pass {
                return Ok(Some(match (&c, accept) {
                    (Check::NotNull { table, col }, Accept::LossAtMost(b)) => Breach::NullFrac(format!(
                        "{table}.{col} 为空的行占比从 {:.2}% 升至 {:.2}%，读到该列的过滤或度量会静默丢行",
                        (b - COVERAGE_TOLERANCE).max(0.0) * 100.0,
                        loss_of(&o) * 100.0
                    )),
                    (Check::MeasureScale { fact, col, .. }, Accept::Scale(lo, hi)) => Breach::Scale(format!(
                        "{fact}.{col} 的月中位数范围从 [{lo}, {hi}] 变为 [{}, {}]，超出 {SCALE_FACTOR} 倍，可能换了单位或口径，需业务方确认",
                        o.metrics["lo"], o.metrics["hi"]
                    )),
                    _ => Breach::NullFrac(c.describe()),
                }));
            }
        }
        let c = grain_check(m);
        let label = format!("粒度 {}", c.describe());
        if !force && !changed.contains(&m.fact) {
            conds.push(json!({"cond": label, "tables": [m.fact], "action": "skipped"}));
        } else {
            let (o, how) = self.cond_outcome(ctx, &c, force).await?;
            let ms = if how == "executed" { o.ms } else { 0.0 };
            conds.push(json!({"cond": label, "tables": [m.fact], "action": how, "pass": o.pass, "ms": ms}));
            if !o.pass {
                return Ok(Some(Breach::Grain(format!("粒度守卫失败：{}，{}", c.describe(), outcome_text(&c, &o)))));
            }
        }
        // 优化修订新增的前提最后检查：只有它不成立时，其余条件（也就是前一修订共有的条件）都已确认成立。
        // 日期键范围修订要求日期键仍按月连续，否则范围谓词不再等价于维度连接
        if let Some(t) = m.time.as_ref().filter(|t| t.strategy == TimeStrategy::KeyRange) {
            let c = time_contiguity_check(t);
            let label = format!("日期键连续 {}", t.dim);
            if !force && !changed.contains(&t.dim) {
                conds.push(json!({"cond": label, "tables": [t.dim.clone()], "action": "skipped"}));
            } else {
                let (o, how) = self.cond_outcome(ctx, &c, force).await?;
                let ms = if how == "executed" { o.ms } else { 0.0 };
                conds.push(json!({"cond": label, "tables": [t.dim.clone()], "action": how, "pass": o.pass, "ms": ms}));
                if !o.pass {
                    return Ok(Some(Breach::Premise(format!("日期键不再按月连续：{}", outcome_text(&c, &o)))));
                }
            }
        }
        Ok(None)
    }

    /// 维护中执行一个条件：条件级复用同一版本上已有的结论；定义级（force）或不复用时重跑，并发的同一检查合并执行。
    pub(super) async fn cond_outcome(&self, ctx: &Ctx, c: &Check, force: bool) -> Result<(Outcome, &'static str)> {
        if self.cfg.cond_reuse && !force {
            self.cond_check(ctx, c, QKind::Metric).await
        } else {
            let (o, merged) = self.exec_check(ctx, c, QKind::Metric).await?;
            Ok((o, if merged { "merged" } else { "executed" }))
        }
    }

    /// 记下不再接受的修订及原因：声明它的查询被拒绝时说明原因，新修订号也不与它重复。
    pub(super) fn retire(&self, fk: &str, rev: u32, reason: &str) {
        self.retired.lock().entry(fk.to_string()).or_default().entry(rev).or_insert_with(|| reason.to_string());
    }

    fn retired_reason(&self, fk: &str, rev: u32) -> Option<String> {
        self.retired.lock().get(fk).and_then(|m| m.get(&rev).cloned())
    }

    /// 新修订号：大于当前修订与所有已失效的修订，恢复前一修订之后也不会重用已失效的修订号。
    pub(super) fn next_revision(&self, fk: &str, cur: u32) -> u32 {
        let retired = self.retired.lock().get(fk).and_then(|m| m.keys().next_back().copied()).unwrap_or(0);
        cur.max(retired) + 1
    }

    /// 被优化修订替代的前一修订是否仍满足它自己的条件：读到的表与其记录版本不同的条件重新检查（同一版本上已有的结论直接复用）。
    /// 成立时刷新它的记录版本并返回 None；不成立时它失效（不再宽限，记入已失效修订）并返回原因。
    async fn prev_breach(&self, ctx: &Ctx, fk: &str) -> Result<Option<String>> {
        let Some(p) = self.opt_prev.lock().get(fk).cloned() else { return Ok(Some("前一修订已不再保留".into())) };
        let Some(m) = metric_of(&p).cloned() else { return Ok(Some("不是指标定义".into())) };
        let cur = self.versions().await?;
        let changed: Vec<String> = p.deps.iter().filter(|(t, v)| cur.get(*t) != Some(*v)).map(|(t, _)| t.clone()).collect();
        if changed.is_empty() {
            return Ok(None);
        }
        let mut conds = vec![];
        let breach = self.metric_breach(ctx, &m, &p, &cur, &changed, &mut conds).await?;
        let pass = breach.is_none();
        let reason = breach.map(|b| b.reason());
        self.metric_event(json!({"event": "predecessor_checked", "key": p.key, "revision": p.revision, "pass": pass,
                                 "reason": reason, "conditions": conds}));
        match reason {
            None => {
                let deps: BTreeMap<String, TableVersion> =
                    p.deps.keys().filter_map(|t| cur.get(t).map(|v| (t.clone(), v.clone()))).collect();
                if let Some(x) = self.opt_prev.lock().get_mut(fk).filter(|x| x.revision == p.revision) {
                    x.deps = deps;
                }
                Ok(None)
            }
            Some(r) => {
                self.opt_prev.lock().remove(fk);
                self.retire(fk, p.revision, &r);
                Ok(Some(r))
            }
        }
    }

    /// 优化修订只因新增的前提不成立而失效时回退：前一修订若在当前数据上仍满足它自己的全部条件，就恢复为当前修订
    /// （修订号不变，使用者与命中数沿用）；没有可恢复的前一修订（例如优化修订之后又被修复替代过）时撤销改写规则，
    /// 把日期键范围改回连接日期维度，作为新修订发布——它的条件正是刚确认成立的那些（去掉前提）。两者都不行时失效。
    /// 返回是否回退成功；使用者收到通知。
    async fn reinstate(&self, ctx: &Ctx, fk: &str, failed: &Entry, reason: &str) -> Result<bool> {
        let restored = match self.prev_breach(ctx, fk).await? {
            None => self.opt_prev.lock().remove(fk).map(|p| (p, "predecessor")),
            Some(_) => None,
        };
        let restored = match restored {
            Some(x) => Some(x),
            None => self.undo_key_range(ctx, fk, failed).await?.map(|e| (e, "undo_rule")),
        };
        let mut n = self.notices.lock();
        let Some((mut p, how)) = restored else {
            for a in &failed.consumers {
                n.entry(a.clone())
                    .or_default()
                    .push(format!("你用过的经验「{}」已撤销（{}）。此前基于它得到的结果建议复核。", failed.key, reason));
                inc(&self.stats.notices);
            }
            return Ok(false);
        };
        let (from, to) = (failed.revision, p.revision);
        for a in &failed.consumers {
            let what = if how == "predecessor" {
                format!("已恢复前一修订 r{to}")
            } else {
                format!("已发布连接日期维度的写法 r{to}")
            };
            n.entry(a.clone())
                .or_default()
                .push(format!("指标经验 {} 的优化修订 r{from} 已失效（{reason}），{what}；请重新调用 find_metric", failed.key));
            inc(&self.stats.notices);
        }
        drop(n);
        p.status = Status::Valid;
        p.consumers = failed.consumers.clone();
        p.hits = failed.hits;
        self.store.put(fk, p);
        self.metric_event(json!({"event": "reinstated", "key": failed.key, "from": from, "revision": to, "how": how, "reason": reason}));
        Ok(true)
    }

    /// 撤销日期键范围规则：同一结构改回连接日期维度（示例 SQL 重新编译），作为新修订。由命题 2，前提成立时两者相等；
    /// 前提不成立时连接写法的条件（除前提外的全部条件）刚在本次维护中确认成立。失效的修订不是日期键范围写法时返回 None。
    async fn undo_key_range(&self, ctx: &Ctx, fk: &str, failed: &Entry) -> Result<Option<Entry>> {
        let Some(mut m) = metric_of(failed).cloned() else { return Ok(None) };
        let Some(t) = m.time.as_mut().filter(|t| t.strategy == TimeStrategy::KeyRange) else { return Ok(None) };
        t.strategy = TimeStrategy::DimJoin;
        m.caveats.retain(|c| !c.contains("日期键范围"));
        let ask = self.metric_evidence.lock().get(fk).map(|x| x.ask.clone());
        if let Some(sql) = ask.and_then(|a| metric::compile(&m, &a).ok()) {
            let question = m.examples.first().map(|x| x.question.clone()).unwrap_or_default();
            m.examples = vec![Example { question, sql }];
        }
        let deps = self.deps_for(&m.tables()).await?;
        let guards = vec![grain_check(&m)];
        let rev = self.next_revision(fk, failed.revision);
        let mut e = self.new_entry(ctx, &failed.key, Content::Metric(Box::new(m)), deps, guards);
        e.revision = rev;
        e.created_by = failed.created_by.clone();
        Ok(Some(e))
    }

    /// 关联条件读到的表：已验证路径的守卫（唯一侧的键唯一性）涉及的表。关联经验不是有效状态、修订号与引用时不同、
    /// 找不到同方向的同一路径，或路径要求的过滤没有被引用覆盖时返回 None，按待验证处理。只读经验库，不访问数据库。
    /// 定义里的关联有方向：从事实表（或已关联的表）指向至多一行的右侧。表对的关联经验按行数先试“大表在左”，
    /// 遇到事实表比维表小（如每月只有几笔的贷款表）或一对一的关联，得到的路径或反例可能方向相反：一对一的路径两个方向
    /// 都成立，直接按定义的方向使用；其余情形按定义的方向重新验证（右侧不唯一时照常尝试粒度修复），结论并入关联经验。
    pub(super) async fn definition_verdict(
        &self,
        ctx: &Ctx,
        left: &str,
        right: &str,
        on: &On,
        force: bool,
    ) -> Result<(std::result::Result<JoinPath, BadPath>, &'static str)> {
        let (r, src) = self.verdict_with(ctx, left, right, on, force).await?;
        match r {
            Ok(p) if p.left == left && p.right == right => Ok((Ok(p), src)),
            Ok(p) if p.left_unique && p.right_unique => {
                let mut q = p.clone();
                q.left = left.into();
                q.right = right.into();
                q.on = crate::checks::flip(&p.on);
                q.loss_ratio = 0.0;
                q.evidence.push(format!("一对一关联，按定义的方向 {left}⋈{right} 使用"));
                Ok((Ok(q), src))
            }
            Err(x) if x.left == left && x.right == right => Ok((Err(x), src)),
            // 反方向的路径或反例（例如一对一关联在补写后变成一对多）不说明定义方向的关联不成立
            _ => {
                let v = self.validate(ctx, left, right, on, BTreeMap::new(), None).await?;
                self.merge_join(ctx, left, right, &v).await?;
                Ok((v, "explored"))
            }
        }
    }

    fn join_cond(
        &self,
        ctx: &Ctx,
        left: &str,
        right: &str,
        on: &On,
        revision: Option<u32>,
        filters: &BTreeMap<String, String>,
    ) -> Option<Vec<String>> {
        let e = self.store.get(&self.fk(ctx, &join_key(left, right)))?;
        if e.status != Status::Valid || revision.is_some_and(|r| r != e.revision) {
            return None;
        }
        let Content::Join { paths, .. } = &e.content else { return None };
        let p = paths.iter().find(|p| same_on(&p.on, on) && p.left == left && p.right == right)?;
        if !covers(filters, &p.filters) {
            return None;
        }
        let tables: BTreeSet<String> = p.guards().iter().flat_map(|g| g.tables()).collect();
        Some(tables.into_iter().collect())
    }

    /// 修复复用：同一张表、同一组键在当前版本上已由粒度修复找到过滤（经验库里的 grain 条目），直接采用。
    pub(super) async fn known_grain_filter(&self, ctx: &Ctx, table: &str, cols: &[String]) -> Result<Option<String>> {
        let Some(e) = self.store.get(&self.fk(ctx, &format!("grain:{table}"))) else { return Ok(None) };
        let Content::Profile(g) = &e.content else { return Ok(None) };
        let key: BTreeSet<String> = serde_json::from_value(g["key"].clone()).unwrap_or_default();
        let deps = self.deps_for(&[table.to_string()]).await?;
        if e.status != Status::Valid || e.deps != deps || key != cols.iter().cloned().collect::<BTreeSet<_>>() {
            return Ok(None);
        }
        Ok(g["filter"].as_str().map(str::to_string))
    }

    /// 写入通知到达后立即维护全部有效的指标条目（逐写入撤销组在此撤销；其他组默认在首次使用时维护）。
    /// 返回每条的完整键、来源任务与维护后的状态。
    pub async fn sweep_metrics(&self, ctx: &Ctx) -> Result<Vec<Value>> {
        let mut out = vec![];
        for (fk, e, ev) in self.metric_entries() {
            if e.status != Status::Valid {
                continue;
            }
            let after = self.check_view(ctx, &fk).await?;
            out.push(json!({"full_key": fk, "key": e.key, "task": ev.map(|x| x.task), "before": e.revision, "after": after}));
        }
        Ok(out)
    }

    /// 按键使用一条指标经验，与执行端引用检查走同一条守护路径（维护评测用）。返回状态、修订号与口径字段。
    pub async fn use_metric(&self, ctx: &Ctx, key: &str) -> Result<Value> {
        self.check_view(ctx, &self.mfk(ctx, key)).await
    }

    /// Execute the published representation rather than asking its consumer to
    /// reconstruct SQL. The regular revision and snapshot checks still apply.
    pub async fn run_metric(&self, ctx: &Ctx, key: &str, revision: u32, ask: &Ask) -> Result<Value> {
        let period_ok = |p: &crate::metric::Period| (1..=9999).contains(&p.year) && (1..=12).contains(&p.m1) && (p.m1..=12).contains(&p.m2);
        let valid = match ask {
            Ask::Single { period } | Ask::RankBy { period, .. } => period_ok(period),
            Ask::Slice { period, value, .. } => period_ok(period) && !value.trim().is_empty(),
            Ask::SliceDiff { period, value, other, .. } => period_ok(period) && !value.trim().is_empty() && !other.trim().is_empty(),
            Ask::Diff { a, b } => period_ok(a) && period_ok(b),
            Ask::RankMonth { year } | Ask::PeakRise { year } | Ask::AboveMean { year } => (1..=9999).contains(year),
        };
        ensure!(valid, "期间或维度参数无效");
        if let Some(attr) = ask.attr() {
            attr?;
        }
        let mut view = Box::pin(self.use_metric(ctx, key)).await?;
        if view["status"] != "valid" {
            view["rejected"] = json!(true);
            return Ok(view);
        }
        if view["revision"].as_u64() != Some(revision as u64) {
            view["status"] = json!("stale");
            view["rejected"] = json!(true);
            view["requested_revision"] = json!(revision);
            view["reason"] = json!("修订已改变，请重新查找口径后执行");
            return Ok(view);
        }
        let metric: Metric = serde_json::from_value(view["metric"].clone())?;
        ensure!(metric.entity.is_none(), "实体特征请使用 compose_features");
        let (extra, slice) = match ask.attr() {
            Some(attr) => {
                let (t, c) = attr?;
                match Box::pin(self.slice_join(ctx, &metric, t, c)).await? {
                    Ok(x) => x,
                    Err(reason) => {
                        return Ok(json!({"status": "rejected", "rejected": true, "reason": reason,
                                         "metric": {"key": key, "revision": revision}}))
                    }
                }
            }
            None => (vec![], Value::Null),
        };
        let sql = metric::compile_with(&metric, ask, &extra)?;
        let req_conds = request_conditions(&metric, ask, &extra);
        let refs = [(key.to_string(), revision)];
        let mut result = Box::pin(self.run_sql_with_conds(ctx, &sql, &refs, &req_conds)).await?;
        result["sql"] = json!(sql);
        result["metric"] = json!({"key":key,"revision":revision});
        if !slice.is_null() {
            result["dimension"] = slice;
        }
        Ok(result)
    }

    /// 维度问法的接入：属性所在的表已在口径中（事实表、口径的关联或日期维度）时不需要新关联；否则从共享的关联经验中取
    /// 事实表到该表的路径（当前版本上验证过的直接复用，没有时探索并验证后存入，所有智能体与定义共用），
    /// 只接受事实表为多侧、维度表键唯一的多对一路径，按维度分组或过滤不会放大事实行。返回内连接与接入记录；
    /// 不能安全接入时返回原因。
    async fn slice_join(
        &self,
        ctx: &Ctx,
        m: &Metric,
        table: &str,
        col: &str,
    ) -> Result<std::result::Result<(Vec<crate::knowledge::JoinRef>, Value), String>> {
        let Some(t) = self.cat.table(table) else { return Ok(Err(format!("表 {table} 不存在"))) };
        if t.col(col).is_none() {
            return Ok(Err(format!("表 {table} 没有列 {col}")));
        }
        if !ctx.role.allows(table) {
            return Ok(Err(format!("权限不足：不能访问表 {table}")));
        }
        let in_metric = table == m.fact
            || m.joins.iter().any(|j| j.right == table)
            || m.time.as_ref().is_some_and(|tm| !tm.is_column() && tm.dim == table);
        if in_metric {
            return Ok(Ok((vec![], json!({"table": table, "join": "in_definition"}))));
        }
        let v = self.join_path(ctx, &m.fact, table).await?;
        let paths: Vec<JoinPath> = serde_json::from_value(v["paths"].clone()).unwrap_or_default();
        let Some(p) = paths.iter().find(|p| p.left == m.fact && p.right == table && p.right_unique) else {
            return Ok(Err(format!(
                "没有从 {} 到 {table} 的已验证多对一关联（{}），按 {table}.{col} 切片可能放大事实行；请自行查看表结构计算",
                m.fact,
                if paths.is_empty() { "没有找到可靠的关联" } else { "已知路径不是事实表指向维度表的多对一" }
            )));
        };
        let mut filters = BTreeMap::new();
        if let Some(f) = p.filters.get(table) {
            filters.insert(table.to_string(), f.clone());
        }
        let j = crate::knowledge::JoinRef {
            key: join_key(&m.fact, table),
            left: m.fact.clone(),
            right: table.to_string(),
            on: p.on.clone(),
            kind: JoinKind::Inner,
            filters,
            cardinality: p.cardinality().to_string(),
            loss_ratio: p.loss_ratio,
            orphan_ratio: 0.0,
            revision: 0,
        };
        let record = json!({"table": table, "join": v["source"], "on": p.on, "cardinality": p.cardinality(),
                            "loss_ratio": p.loss_ratio});
        Ok(Ok((vec![j], record)))
    }

    async fn check_view(&self, ctx: &Ctx, fk: &str) -> Result<Value> {
        Ok(match self.metric_check(ctx, fk).await? {
            Checked::Valid(e) => json!({"status": "valid", "revision": e.revision, "metric": metric_of(&e)}),
            Checked::Unavailable(e, r) => {
                if matches!(e.status, Status::Candidate(_)) && !self.is_repaired(fk) {
                    return Ok(json!({"status": "unavailable", "revision": e.revision, "reason": r}));
                }
                let mut value = unavailable_view(&e, &r);
                value["status"] = json!("unavailable");
                value["reason"] = json!(r);
                value
            }
            Checked::Missing => json!({"status": "missing"}),
        })
    }

    /// 受限修复只处理两种情况：事实表粒度守卫失败且 repair_grain 找到过滤；关联经重验证后只新增了过滤。
    /// 修复结果是新的候选（修订号加一），示例改为由口径字段编译的规范 SQL，当场回归（G3/G4/G5/G8）通过才恢复有效。
    /// 开启条件结论复用时，同一张表、同一组键在当前版本上已有粒度修复结论就直接采用，不再搜索。
    async fn restricted_repair(&self, ctx: &Ctx, fk: &str, old: &Entry, m: &Metric, b: Breach) -> Result<()> {
        let mut m2 = m.clone();
        let change = match b {
            Breach::Grain(_) => {
                let known = if self.cfg.cond_reuse { self.known_grain_filter(ctx, &m.fact, &m.grain).await? } else { None };
                // 重复的键全是完全相同的行：去重（过滤不可能区分相同的行，不必搜索）
                let dup = if known.is_none() && !m.dedup { self.exact_duplicate_repair(ctx, m).await? } else { None };
                let found = match (known, &dup) {
                    (Some(f), _) => {
                        self.metric_event(
                            json!({"event": "repair_reused", "key": old.key, "revision": old.revision, "table": m.fact, "filter": f}),
                        );
                        Some(f)
                    }
                    (None, Some(_)) => None,
                    (None, None) => self.repair_grain(ctx, &m.fact, &m.grain).await?,
                };
                match (found, dup) {
                    (_, Some(evidence)) => {
                        m2.dedup = true;
                        format!("{} 去除完全重复的行（{evidence}）", m.fact)
                    }
                    (Some(f), None) => {
                        // 与定义原有的事实表过滤合取，不能替换它
                        let v = m2.filters.entry(m.fact.clone()).or_default();
                        *v = if v.trim().is_empty() { f.clone() } else { format!("({v}) and {f}") };
                        format!("{} 增加粒度过滤 {f}", m.fact)
                    }
                    (None, None) => {
                        let reason = match self.ambiguous_repair(&m.fact) {
                            Some(c) => format!("多个过滤都能恢复唯一性，结构上分不出哪个对：{}", c.join("；")),
                            None => "没有找到能恢复唯一性的过滤".into(),
                        };
                        self.metric_event(json!({"event": "repair_failed", "key": old.key, "revision": old.revision, "reason": reason}));
                        return Ok(());
                    }
                }
            }
            Breach::Join { idx, path: Some(p), .. } if covers(&p.filters, &m.joins[idx].filters) => {
                let rev = self.store.get(&self.fk(ctx, &join_key(&p.left, &p.right))).map_or(0, |e| e.revision);
                let j = &mut m2.joins[idx];
                j.filters.extend(p.filters.clone());
                j.cardinality = p.cardinality().to_string();
                j.loss_ratio = p.loss_ratio;
                j.revision = rev;
                format!("关联 {}⋈{} 采用重验证路径的过滤 {:?}", j.left, j.right, p.filters)
            }
            Breach::TimeCoverage(r) if m.time.as_ref().is_some_and(|t| !t.is_column() && t.key_alias.is_none()) => {
                match self.repair_date_key(ctx, m).await? {
                    Ok(alias) => {
                        let t = m2.time.as_mut().expect("上面已确认有时间定义");
                        t.key_alias = Some(alias.clone());
                        // 日期键范围改写以维度键连续为前提，另一种编码不满足，回到维度连接
                        t.strategy = TimeStrategy::DimJoin;
                        format!("{} 的日期键另按 {alias} 关联 {}（{r}）", m.fact, t.dim)
                    }
                    Err(reason) => {
                        self.metric_event(json!({"event": "repair_failed", "key": old.key, "revision": old.revision, "reason": reason}));
                        return Ok(());
                    }
                }
            }
            other => {
                self.metric_event(json!({"event": "repair_skipped", "key": old.key, "revision": old.revision,
                                         "reason": format!("不属于受限修复范围：{}", other.reason())}));
                return Ok(());
            }
        };
        let ask = self.metric_evidence.lock().get(fk).map(|x| x.ask.clone());
        if let Some(ask) = ask {
            if let Ok(sql) = metric::compile(&m2, &ask) {
                let question = m2.examples.first().map(|x| x.question.clone()).unwrap_or_default();
                m2.examples = vec![Example { question, sql }];
            }
        }
        let deps = self.deps_for(&m2.tables()).await?;
        let guards = vec![grain_check(&m2)];
        let rev = self.next_revision(fk, old.revision);
        let mut e = self.new_entry(ctx, &old.key, Content::Metric(Box::new(m2)), deps, guards);
        e.revision = rev;
        e.status = Status::Candidate("修复待回归验证".into());
        e.created_by = old.created_by.clone();
        e.consumers = old.consumers.clone();
        self.store.put(fk, e);
        if let Some(ev) = self.metric_evidence.lock().get_mut(fk) {
            ev.repaired = true;
            ev.prev = Some(m.clone());
        }
        self.metric_event(json!({"event": "repair_candidate", "key": old.key, "revision": rev, "change": change}));
        let r = self.regress(ctx, fk).await;
        if let Some(ev) = self.metric_evidence.lock().get_mut(fk) {
            ev.prev = None;
        }
        r
    }

    /// 修复通过回归后，把撤销时发给使用者的通知换成修复通知：旧修订失效的原因与可用的新修订。
    fn note_repaired(&self, old: &Entry, revision: u32, reason: &str) {
        let revoked = format!("你用过的经验「{}」已撤销", old.key);
        let text = format!(
            "你用过的经验「{}」的 r{} 已失效（{reason}），已修复并发布为 r{revision}，条件在当前数据上成立；此前基于 r{} 得到的结果建议复核，现在请用 r{revision}。",
            old.key, old.revision, old.revision
        );
        let mut n = self.notices.lock();
        for a in &old.consumers {
            let list = n.entry(a.clone()).or_default();
            list.retain(|x| !x.starts_with(&revoked));
            list.push(text.clone());
        }
    }

    /// 日期键修复：时间关联丢行超过基线时，在日期维度的 DATE 列上尝试另一种日期键编码（`date_key_encodings`）。
    /// 一个编码通过须同时满足：与维度键合起来仍唯一（取值不重叠），且按两种编码关联后丢行比例回到准入基线以内。
    /// 恰好一个编码通过才采用；多个都通过时结构上分不出哪个对，与粒度修复相同地放弃。返回采用的编码或放弃的原因。
    async fn repair_date_key(&self, ctx: &Ctx, m: &Metric) -> Result<std::result::Result<String, String>> {
        let Some(t) = m.time.as_ref() else { return Ok(Err("没有时间定义".into())) };
        let (Some(dim), Some(fact)) = (self.cat.table(&t.dim), self.cat.table(&m.fact)) else {
            return Ok(Err(format!("目录中没有 {} 或 {}", t.dim, m.fact)));
        };
        let fact_type = fact.col(&t.fact_col).map(|c| c.dtype.clone()).unwrap_or_default();
        let mut found = vec![];
        for alias in date_key_encodings(dim, &fact_type) {
            let uniq = Check::KeyAliasUnique { dim: t.dim.clone(), dim_col: t.dim_col.clone(), alias: alias.clone() };
            if !self.exec_check(ctx, &uniq, QKind::Repair).await?.0.pass {
                continue;
            }
            let cov = Check::KeyAliasCoverage {
                fact: m.fact.clone(),
                fact_col: t.fact_col.clone(),
                dim: t.dim.clone(),
                dim_col: t.dim_col.clone(),
                alias: alias.clone(),
            };
            let loss = loss_of(&self.exec_check(ctx, &cov, QKind::Repair).await?.0);
            if loss <= t.loss_ratio + COVERAGE_TOLERANCE {
                found.push(alias);
            }
        }
        Ok(match found.len() {
            0 => {
                self.log(ctx, format!("日期键修复：{} 没有找到能恢复覆盖的编码", m.fact));
                Err("没有找到能恢复日期覆盖的日期键编码".into())
            }
            1 => {
                inc(&self.stats.repairs);
                self.log(ctx, format!("日期键修复：{} 的日期键另按 {} 关联", m.fact, found[0]));
                Ok(found.remove(0))
            }
            _ => Err(format!("多个日期键编码都能恢复覆盖，结构上分不出哪个对：{}", found.join("；"))),
        })
    }

    /// 去重修复：粒度条件不成立时，若重复的键全是完全相同的行（`exact_duplicates`），返回证据；否则返回 None。
    /// 条件级维护下，同一条件在当前版本上的结论与其他定义共享；检查执行失败（如有不能比较相等的列类型）时不修复。
    async fn exact_duplicate_repair(&self, ctx: &Ctx, m: &Metric) -> Result<Option<String>> {
        let c = exact_duplicates(m);
        let r = if self.cfg.cond_reuse {
            self.cond_check(ctx, &c, QKind::Repair).await
        } else {
            self.exec_check(ctx, &c, QKind::Repair).await.map(|(o, _)| (o, "executed"))
        };
        let o = match r {
            Ok((_, "implied")) => return Ok(None),
            Ok((o, _)) => o,
            Err(e) => {
                self.log(ctx, format!("去重修复：{} 的完全重复检查失败：{e:#}", m.fact));
                return Ok(None);
            }
        };
        let n_keys = o.metrics["n_keys"].as_i64().unwrap_or(0);
        if !o.pass || n_keys == 0 {
            return Ok(None);
        }
        inc(&self.stats.repairs);
        self.log(ctx, format!("去重修复：{} 的 {n_keys} 个重复键各自的行完全相同，去重后每键一行", m.fact));
        Ok(Some(format!("{n_keys} 个重复键的各行完全相同")))
    }

    /// 修复候选的回归：G3、G4、G5 与 G8 全部通过才恢复有效，否则保持候选（不可用）。
    async fn regress(&self, ctx: &Ctx, fk: &str) -> Result<()> {
        let (Some(e), Some(ev)) = (self.store.get(fk), self.metric_evidence.lock().get(fk).cloned()) else { return Ok(()) };
        let Some(mut m) = metric_of(&e).cloned() else { return Ok(()) };
        let mut gates = vec![];
        let failed = self.repair_gates(ctx, &mut m, &ev, &mut gates).await?;
        let deps = self.deps_for(&m.tables()).await?;
        let status = match &failed {
            None => Status::Valid,
            Some((gate, r)) => Status::Candidate(format!("{gate}：{r}")),
        };
        self.store.update(fk, |x| {
            x.status = status;
            x.deps = deps;
            x.content = Content::Metric(Box::new(m));
        });
        if let Some(x) = self.metric_evidence.lock().get_mut(fk) {
            x.gates.extend(gates.clone());
        }
        self.metric_event(json!({
            "event": if failed.is_none() { "repair_promoted" } else { "repair_rejected" },
            "key": e.key, "revision": e.revision,
            "failed_gate": failed.as_ref().map(|f| f.0.clone()), "reason": failed.as_ref().map(|f| f.1.clone()), "gates": gates,
        }));
        Ok(())
    }

    /// 工具 run_sql 的执行端检查：声明的指标引用须仍有效且修订号一致。不能证明 SQL 遵循了口径，原有审查照常执行。
    pub(super) async fn check_metric_refs(&self, ctx: &Ctx, refs: &[(String, u32)]) -> Result<Option<Value>> {
        for (key, rev) in refs {
            let fk = self.mfk(ctx, key);
            let superseded = self.opt_prev.lock().get(&fk).is_some_and(|p| p.revision == *rev);
            let problem = match self.metric_check(ctx, &fk).await? {
                Checked::Valid(e) if e.revision == *rev => None,
                // 被等价且更省的修订替代的旧修订：只要它自己的条件仍成立就可用，附通知；条件不成立则失效
                Checked::Valid(e) if superseded => match self.prev_breach(ctx, &fk).await? {
                    None => {
                        self.notices.lock().entry(ctx.agent.clone()).or_default().push(format!(
                            "指标经验 {key} 已发布等价且更省的修订 r{}（你引用的 r{rev} 仍可用），建议重新调用 find_metric 改用新修订",
                            e.revision
                        ));
                        None
                    }
                    Some(r) => Some(format!("指标经验 {key} 的 r{rev} 已失效（{r}），当前修订为 r{}，请重新调用 find_metric", e.revision)),
                },
                Checked::Valid(e) => match self.retired_reason(&fk, *rev) {
                    Some(r) => Some(format!("指标经验 {key} 的 r{rev} 已失效（{r}），当前修订为 r{}，请重新调用 find_metric", e.revision)),
                    None => Some(format!("指标经验 {key} 已修订为 r{}（你引用的是 r{rev}），请重新调用 find_metric", e.revision)),
                },
                Checked::Unavailable(_, r) => Some(format!("指标经验 {key} 当前不可用：{r}")),
                Checked::Missing => Some(format!("指标经验 {key} 不存在或无权访问")),
            };
            if let Some(reason) = problem {
                self.metric_event(json!({"event": "ref_rejected", "key": key, "revision": rev, "agent": ctx.agent, "reason": reason}));
                return Ok(Some(json!({"rejected": true, "reason": reason, "metric": key})));
            }
        }
        Ok(None)
    }

    /// 绑定快照执行：在一个可重复读的只读事务里，先读事务性版本，逐条核对所引用修订的条件（同一条件在相同版本上
    /// 已有结论就直接用，否则在该快照上执行检查），全部成立后在同一快照上执行业务 SQL。版本由写入事务内的触发器
    /// 维护，所以快照读到的版本恰好对应它能看到的数据：核对与执行之间提交的写入对本次执行不可见。
    /// 任一条件不成立即放弃快照并拒绝，同时让下一次请求重读版本，后续使用按常规维护处理。
    pub(super) async fn run_bound_with(
        &self,
        ctx: &Ctx,
        sql: &str,
        refs: &[(String, u32)],
        req_conds: &[(Check, Accept)],
    ) -> Result<Value> {
        let mut conds: Vec<(Check, Accept)> = vec![];
        let mut push_cond = |c: (Check, Accept)| match conds.iter_mut().find(|(k, _)| same_cond(k, &c.0) || k.key() == c.0.key()) {
            Some((_, b)) => *b = b.tighter(c.1),
            None => conds.push(c),
        };
        for (key, rev) in refs {
            // 声明的是被优化修订替代、仍然可用的前一修订时，核对它自己的条件
            let fk = self.mfk(ctx, key);
            let prev = self.opt_prev.lock().get(&fk).filter(|p| p.revision == *rev).cloned();
            let Some(e) = prev.or_else(|| self.store.get(&fk)) else { continue };
            for c in metric_of(&e).map(bound_conditions).unwrap_or_default() {
                push_cond(c);
            }
        }
        for c in req_conds {
            push_cond(c.clone());
        }
        let snap = self.db.snapshot().await?;
        let vers = if self.version_sources.transactional {
            catalog::tx_versions(&snap.query(QKind::Metric, catalog::TX_VERSIONS_SQL).await?)
        } else {
            HashMap::new()
        };
        let counters: BTreeMap<_, _> = vers.iter().map(|(t, v)| (t, v.counter)).collect();
        let (mut run, mut reused) = (0u32, 0u32);
        for (c, accept) in &conds {
            // 同一条件在相同事务性版本上的结论（来自更早的快照，或前后版本一致的维护检查）直接用
            let vkey = snap_key(c, &vers);
            let known = vkey
                .as_ref()
                .and_then(|(key, stamp)| self.snap_verdicts.lock().get(key).filter(|(s, _)| s == stamp).map(|(_, o)| o.clone()));
            let o = match known {
                Some(o) => {
                    reused += 1;
                    inc(&self.stats.snapshot_checks_reused);
                    o
                }
                None => {
                    // 同版本的快照看到的这些表的数据相同，并发的同一检查只在其中一个快照里执行，结果分给其余请求
                    let (o, merged) = self
                        .flight_c
                        .run(self.cfg.singleflight && vkey.is_some(), &format!("snap:{vkey:?}"), || async {
                            let t = Instant::now();
                            let o = c.eval(&self.check_rows(c, QKind::Metric, Some(&snap)).await?, t.elapsed().as_secs_f64() * 1000.0);
                            if let Some((key, stamp)) = &vkey {
                                self.snap_verdicts.lock().insert(key.clone(), (stamp.clone(), o.clone()));
                            }
                            Ok(o)
                        })
                        .await?;
                    if merged {
                        reused += 1;
                        inc(&self.stats.snapshot_checks_reused);
                    } else {
                        run += 1;
                        inc(&self.stats.snapshot_checks_run);
                    }
                    o
                }
            };
            let pass = accept.ok(&o);
            if !pass {
                drop(snap);
                inc(&self.stats.snapshot_rejections);
                self.invalidate_versions();
                let reason = format!("执行快照上条件不成立：{}（{}）", c.describe(), outcome_text(c, &o));
                self.metric_event(
                    json!({"event": "snapshot_rejected", "refs": refs, "agent": ctx.agent, "reason": reason, "versions": counters}),
                );
                return Ok(json!({"status": "rejected", "rejected": true, "reason": reason, "metric": refs.first().map(|r| r.0.clone())}));
            }
        }
        if self.cfg.exec_pause_ms > 0 {
            tokio::time::sleep(std::time::Duration::from_millis(self.cfg.exec_pause_ms)).await;
        }
        #[cfg(test)]
        if let Some(b) = &self.cfg.experiment_barrier {
            if b.0.load(std::sync::atomic::Ordering::SeqCst) {
                b.1.notify_one();
                b.2.notified().await;
            }
        }
        #[cfg(test)]
        if self.cfg.experiment_detach {
            snap.commit().await?;
            let v = self.db.query(QKind::Exec, sql).await?.to_json(self.cfg.max_rows);
            return Ok(
                json!({"result": v, "source": "snapshot", "snapshot": {"versions": counters, "checks_run": run, "checks_reused": reused}}),
            );
        }
        let v = snap.query(QKind::Exec, sql).await?.to_json(self.cfg.max_rows);
        snap.commit().await?;
        Ok(json!({"result": v, "source": "snapshot", "snapshot": {"versions": counters, "checks_run": run, "checks_reused": reused}}))
    }

    async fn repair_gates(
        &self,
        ctx: &Ctx,
        m: &mut Metric,
        ev: &MetricEvidence,
        gates: &mut Vec<Value>,
    ) -> Result<Option<(String, String)>> {
        gate!(gates, "G3", self.static_gate(ctx, m, &ev.ask).await?);
        gate!(gates, "G4", self.grain_gate(ctx, m, self.cfg.cond_reuse).await);
        let example = m.examples.first().map(|x| x.sql.clone()).unwrap_or_default();
        gate!(gates, "G5", self.review_gate(ctx, &example).await?);
        let sql = match metric::compile(m, &ev.ask) {
            Ok(s) => s,
            Err(e) => {
                gate!(gates, "G8", Err(format!("{e:#}")));
                unreachable!()
            }
        };
        // 优先使用保留的学习时快照（独立快照库或同库模式）核验 SourceEq（G8）与 HistInv（G9）；
        // 未保留完整快照时，必须依托发布阶段持久化的源答案与逐桶历史摘要做碰撞有界核验；证据缺失或源期间已变更时拒绝自动发布。
        match (&self.learn_db, &self.cfg.g8_snapshot) {
            (Some(ldb), _) => {
                let g8 = match &ev.judge {
                    Some(judge) => self.learned_snapshot_gate(ldb, None, judge, &sql, ev.decimals).await,
                    None => Err("缺少学习题判题查询，需业务方确认".into()),
                };
                gate!(gates, "G8", g8);
                if let (true, Some(prev)) = (self.cfg.history_check, &ev.prev) {
                    gate!(gates, "G9", self.history_gate(ctx, m, prev, ldb, None, ev.decimals).await);
                }
            }
            (None, Some(schema)) => {
                let g8 = match &ev.judge {
                    Some(judge) => self.learned_snapshot_gate(&self.db, Some(schema), judge, &sql, ev.decimals).await,
                    None => Err("缺少学习题判题查询，需业务方确认".into()),
                };
                gate!(gates, "G8", g8);
                if let (true, Some(prev)) = (self.cfg.history_check, &ev.prev) {
                    gate!(gates, "G9", self.history_gate(ctx, m, prev, &self.db, Some(schema.as_str()), ev.decimals).await);
                }
            }
            (None, None) if self.cfg.g8_snapshot_db => {
                gate!(gates, "G8", Err("配置了学习时快照库，但没有连接".into()));
            }
            (None, None) => {
                if let Some(failed) = self.summary_repair_gates(ctx, m, &sql, ev, gates).await? {
                    return Ok(Some(failed));
                }
            }
        }
        Ok(None)
    }

    /// 无保留学习快照时的紧凑摘要修复门控：要求源答案与逐桶摘要俱全，且源问题所在期间的事实行多集摘要未发生变动，
    /// 再在同一次只读快照内同时校验 SourceEq（G8）与 HistInv（G9）；缺任一证据即拒绝自动发布。
    async fn summary_repair_gates(
        &self,
        ctx: &Ctx,
        new: &Metric,
        sql: &str,
        ev: &MetricEvidence,
        gates: &mut Vec<Value>,
    ) -> Result<Option<(String, String)>> {
        let (Some(expect), Some(hist)) = (&ev.value, &ev.history) else {
            let reason = "缺少源快照验证摘要，拒绝自动发布修复；需业务方确认".to_string();
            self.metric_event(json!({"event": "history_missing", "agent": ctx.agent, "metric": new.name, "reason": reason}));
            return Ok(record(gates, "G8", Err(reason)));
        };
        let dedup_implied = ev.prev.as_ref().is_some_and(|prev| new.dedup && !prev.dedup && same_computation(new, prev));
        let fp_sql = match metric::compile_fact_fingerprint(new, &hist.cols) {
            Ok(s) => s,
            Err(e) => return Ok(record(gates, "G8", Err(format!("无法编译事实指纹：{e:#}")))),
        };
        let ask_sql = match metric::compile_ask_buckets(new, &ev.ask) {
            Ok(s) => s,
            Err(e) => return Ok(record(gates, "G8", Err(format!("无法编译源期间桶集合：{e:#}")))),
        };
        let need_series = self.cfg.history_check && ev.prev.is_some() && !dedup_implied;
        let new_s_sql = if need_series {
            match metric::compile_series(new) {
                Ok(s) => Some(s),
                Err(e) => return Ok(record(gates, "G9", Err(format!("无法编译历史序列：{e:#}")))),
            }
        } else {
            None
        };
        let t0 = Instant::now();
        let snap = self.db.snapshot().await?;
        let fp_rows = snap.query(QKind::Metric, &fp_sql).await;
        let ask_rows = snap.query(QKind::Metric, &ask_sql).await;
        let ans_rows = snap.query(QKind::Metric, sql).await;
        let s_rows = match &new_s_sql {
            Some(s) => Some(snap.query(QKind::Metric, s).await),
            None => None,
        };
        snap.commit().await?;
        let (fp_rows, ask_rows, ans_rows) = match (fp_rows, ask_rows, ans_rows) {
            (Ok(f), Ok(a), Ok(c)) => (f, a, c),
            (Err(e), _, _) | (_, Err(e), _) | (_, _, Err(e)) => {
                return Ok(record(gates, "G8", Err(format!("源摘要校验查询失败：{e:#}"))));
            }
        };
        let fp_now = parse_fps(&fp_rows);
        let cur_ask = parse_buckets(&ask_rows);
        let ask_untouched = hist.ask_buckets.union(&cur_ask).all(|b| hist.fp.get(b) == fp_now.get(b));
        let g8 = if !ask_untouched {
            Err("源问题所在期间的事实数据已变更且未保留源快照，无法核验 SourceEq；需业务方确认".into())
        } else {
            match ans_rows.rows.first() {
                None => Err("修复候选在源期间上结果为空".into()),
                Some(row) if row.iter().flatten().any(|v| metric::same_value(&metric::parse_answer(v), expect, ev.decimals)) => Ok(()),
                Some(_) => Err(format!("修复候选结果 {} 与源确认答案 {expect:?} 不一致", ans_rows.cell(0, 0).unwrap_or("NULL"))),
            }
        };
        if let Some(f) = record(gates, "G8", g8) {
            return Ok(Some(f));
        }
        if let (true, Some(prev)) = (self.cfg.history_check, &ev.prev) {
            if dedup_implied {
                self.metric_event(json!({"event": "history_implied", "agent": ctx.agent, "metric": prev.name,
                                         "source": "summary", "reason": "只加了整行去重：粒度唯一时未变的桶里没有完全相同的行"}));
                let _ = record(gates, "G9", Ok(()));
            } else {
                let s_rows = match s_rows.expect("need_series") {
                    Ok(r) => r,
                    Err(e) => return Ok(record(gates, "G9", Err(format!("历史序列查询失败：{e:#}")))),
                };
                let s_now = parse_series(&s_rows);
                let empty_zero = new.empty == crate::knowledge::EmptyRule::Zero;
                let (compared, moved, example) = compare_bucket_series(&hist.fp, &hist.series, &fp_now, &s_now, empty_zero, ev.decimals);
                self.metric_event(json!({"event": "history_checked", "agent": ctx.agent, "metric": prev.name, "source": "summary",
                                         "buckets": hist.series.len(), "compared": compared, "moved": moved, "example": example,
                                         "ms": t0.elapsed().as_secs_f64() * 1000.0}));
                let g9 = match moved {
                    0 => Ok(()),
                    _ => Err(format!(
                        "修复会改变 {moved} 个事实行未变的时间桶的历史答案（共比较 {compared} 个，例如 {}），口径需业务方确认",
                        example.unwrap_or_default()
                    )),
                };
                if let Some(f) = record(gates, "G9", g9) {
                    return Ok(Some(f));
                }
            }
        }
        Ok(None)
    }

    /// G9（保留学习时快照模式）：学习时快照库或模式上前一修订的全量序列，与当前快照上替代修订的全量序列，在事实行指纹相同的
    /// 时间桶上逐桶比较（答案精度）。任一桶不同则拒绝自动发布。
    async fn history_gate(
        &self,
        ctx: &Ctx,
        new: &Metric,
        prev: &Metric,
        old_db: &crate::db::Db,
        schema: Option<&str>,
        decimals: u32,
    ) -> Gate {
        if new.dedup && !prev.dedup && same_computation(new, prev) {
            self.metric_event(json!({"event": "history_implied", "agent": ctx.agent, "metric": prev.name,
                                     "source": "snapshot", "reason": "只加了整行去重：粒度唯一时未变的桶里没有完全相同的行"}));
            return Ok(());
        }
        let cols: Vec<String> = metric::columns(prev, &self.cat).get(&prev.fact).map(|s| s.iter().cloned().collect()).unwrap_or_default();
        let sqls = (metric::compile_fact_fingerprint(new, &cols), metric::compile_series(prev), metric::compile_series(new));
        let (Ok(fp), Ok(old_s), Ok(new_s)) = sqls else { return Err("无法编译历史序列".into()) };
        let t0 = Instant::now();
        let (old, now) = match (snapshot_pair(old_db, schema, &fp, &old_s).await, snapshot_pair(&self.db, None, &fp, &new_s).await) {
            (Ok(o), Ok(n)) => (o, n),
            (Err(e), _) | (_, Err(e)) => return Err(format!("历史序列查询失败：{e:#}")),
        };
        let (fp_old, fp_now, s_old, s_now) = (parse_fps(&old.0), parse_fps(&now.0), parse_series(&old.1), parse_series(&now.1));
        let empty_zero = new.empty == crate::knowledge::EmptyRule::Zero;
        let (compared, moved, example) = compare_bucket_series(&fp_old, &s_old, &fp_now, &s_now, empty_zero, decimals);
        self.metric_event(json!({"event": "history_checked", "agent": ctx.agent, "metric": prev.name, "source": "snapshot",
                                 "buckets": s_old.len(), "compared": compared, "moved": moved, "example": example,
                                 "ms": t0.elapsed().as_secs_f64() * 1000.0}));
        match moved {
            0 => Ok(()),
            _ => Err(format!(
                "修复会改变 {moved} 个事实行未变的时间桶的历史答案（共比较 {compared} 个，例如 {}），口径需业务方确认",
                example.unwrap_or_default()
            )),
        }
    }
}

fn lookup_descriptor(e: &Entry, m: &Metric) -> Value {
    let time = m.time.as_ref().map(|t| format!("{} ({})", t.role, t.fact_col)).unwrap_or_default();
    let filters: Vec<String> =
        m.filters.iter().chain(m.joins.iter().flat_map(|j| j.filters.iter())).map(|(tb, f)| format!("{tb}: {f}")).collect();
    json!({
        "id": e.key,
        "revision": e.revision,
        "name": m.name,
        "aliases": m.aliases,
        "text": m.definition,
        "facets": {
            "subject": m.fact,
            "grain": m.grain.join(","),
            "measure": m.measure,
            "time": time,
            "filters": filters.join("; "),
        }
    })
}

async fn query_lookup_service(base: &str, query: &str, tables: &[String], defs: &[Value]) -> Result<Value> {
    let client = reqwest::Client::builder().no_proxy().timeout(std::time::Duration::from_secs(30)).build()?;
    let url = format!("{}/resolve", base.trim_end_matches('/'));
    let resp = client.post(&url).json(&json!({"query": query, "tables": tables, "definitions": defs})).send().await?;
    let status = resp.status();
    let body: Value = resp.json().await?;
    ensure!(status.is_success(), "MAVRA_LOOKUP_URL {url} returned {status}: {body}");
    Ok(body)
}

fn format_neural_resolution(decision: &str, hits: Vec<Value>, unavailable: Vec<Value>, resolved: &Value) -> Value {
    let diffs = resolved["differences"].as_str().filter(|s| !s.is_empty());
    let msg = resolved["message"].as_str().filter(|s| !s.is_empty());
    let mut out = match decision {
        "Hit" => json!({"resolution": "Hit", "metrics": hits, "ambiguous": hits.len() > 1}),
        "Diffs" => json!({"resolution": "Diffs", "metrics": hits, "ambiguous": true}),
        "Refer" => json!({
            "resolution": "Refer",
            "metrics": [],
            "candidates": hits,
            "ambiguous": true,
            "note": msg.unwrap_or("存在相近但未完全确定的指标定义，请核对 candidates 中的口径差异或向用户确认后再执行")
        }),
        _ => json!({
            "resolution": "Miss",
            "metrics": [],
            "ambiguous": false,
            "note": msg.unwrap_or("没有匹配的已验证指标口径；请直接查看表结构与数据计算")
        }),
    };
    if let Some(d) = diffs {
        out["differences"] = json!(d);
    }
    if let (Some(m), None) = (msg, out.get("note")) {
        out["note"] = json!(m);
    }
    if !unavailable.is_empty() {
        out["unavailable"] = json!(unavailable);
        if out["metrics"].as_array().is_some_and(Vec::is_empty) && decision != "Refer" {
            out["note"] = json!(
                "匹配口径的执行证据已失效；unavailable 保留原业务含义及历史映射。先修复并验证当前映射，再按原口径作答；不能把旧映射当成可执行的有效定义。无法可靠恢复时请求澄清"
            );
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_execution_preserves_semantics_without_an_execution_grant() {
        let metric: Metric = serde_json::from_value(json!({"name":"net revenue", "definition":"net paid by sales time",
            "fact":"sales", "measure":"sum(net_paid)", "grain":["ticket"], "time":null,
            "joins":[], "examples":[{"question":"old question", "sql":"select sum(net_paid) from sales"}]}))
        .unwrap();
        let entry = Entry {
            key: "metric:revenue".into(),
            content: Content::Metric(Box::new(metric)),
            deps: BTreeMap::new(),
            guards: vec![],
            status: Status::Revoked("duplicate keys".into()),
            created_by: "A".into(),
            hits: 0,
            consumers: BTreeSet::new(),
            revision: 3,
        };
        let view = unavailable_view(&entry, "duplicate keys");
        assert_eq!(view["business_semantics"]["definition"], "net paid by sales time");
        assert_eq!(view["historical_mapping"]["measure"], "sum(net_paid)");
        assert_eq!(view["execution_allowed"], false);
        assert_eq!(view["historical_mapping_valid"], false);
        assert!(view.get("metric").is_none() && view.get("examples").is_none());
    }

    fn ku(table: &str, cols: &[&str], filter: Option<&str>) -> Check {
        Check::KeyUnique { table: table.into(), cols: cols.iter().map(|c| c.to_string()).collect(), filter: filter.map(str::to_string) }
    }

    #[test]
    fn same_condition_ignores_column_order_and_filter_spacing() {
        assert!(same_cond(&ku("t", &["a", "b"], Some("s = '完成'")), &ku("t", &["b", "a"], Some("S='完成'"))));
        assert!(!same_cond(&ku("t", &["a", "b"], None), &ku("t", &["a"], None)));
        assert!(!same_cond(&ku("t", &["a"], None), &ku("u", &["a"], None)));
        assert!(!same_cond(&ku("t", &["a"], None), &ku("t", &["a"], Some("s = '完成'"))));
        assert!(!same_cond(&ku("t", &["a"], Some("s = 'ABC'")), &ku("t", &["a"], Some("s = 'abc'"))));
        assert!(!same_cond(&ku("t", &["a"], Some("s = 'A B'")), &ku("t", &["a"], Some("s = 'AB'"))));
    }

    #[test]
    fn unique_subset_key_implies_unique_superset_key() {
        assert!(implies(&ku("t", &["a", "b"], None), &ku("t", &["c", "a", "b"], None)));
        assert!(!implies(&ku("t", &["a", "b", "c"], None), &ku("t", &["a", "b"], None)));
        assert!(!implies(&ku("t", &["a"], Some("x = 1")), &ku("t", &["a", "b"], None)));
        assert!(!implies(&ku("t", &["a"], None), &ku("u", &["a", "b"], None)));
        assert!(!implies(&ku("t", &["a"], Some("s = 'ABC'")), &ku("t", &["a", "b"], Some("s = 'abc'"))));
        assert!(!implies(&ku("t", &["a"], Some("s = 'A B'")), &ku("t", &["a", "b"], Some("s = 'AB'"))));
    }

    #[test]
    fn dedup_grain_condition_is_distinct_key_uniqueness() {
        let dk = |cols: &[&str], filter: Option<&str>| Check::DistinctKeyUnique {
            table: "t".into(),
            cols: cols.iter().map(|c| c.to_string()).collect(),
            filter: filter.map(str::to_string),
        };
        // 去重前唯一蕴含去重后唯一，反过来不成立
        assert!(implies(&ku("t", &["a"], Some("x = 1")), &dk(&["a", "b"], Some("x=1"))));
        assert!(!implies(&dk(&["a"], None), &ku("t", &["a"], None)));
        assert!(same_cond(&dk(&["a", "b"], None), &dk(&["b", "a"], None)));
        assert!(!same_cond(&dk(&["a"], None), &ku("t", &["a"], None)));
        let mut m = Metric {
            name: "m".into(),
            aliases: vec![],
            definition: String::new(),
            fact: "t".into(),
            measure: "sum(v)".into(),
            grain: vec!["b".into(), "a".into()],
            time: None,
            joins: vec![],
            filters: BTreeMap::new(),
            empty: Default::default(),
            caveats: vec![],
            examples: vec![],
            basis: Default::default(),
            entity: None,
            dedup: false,
            null_base: Default::default(),
            scale_base: Default::default(),
        };
        assert_eq!(grain_check(&m), ku("t", &["a", "b"], None));
        assert_eq!(exact_duplicates(&m), dk(&["a", "b"], None));
        m.dedup = true;
        assert_eq!(grain_check(&m), dk(&["a", "b"], None));
        // 裸列与带表名的同一过滤得到同一条件
        m.filters.insert("t".into(), "x = 1".into());
        let bare = grain_check(&m);
        m.filters.insert("t".into(), "t.x = 1".into());
        assert_eq!(grain_check(&m), bare);
        assert_eq!(bare, dk(&["a", "b"], Some("t.x = 1")));
    }

    #[test]
    fn schema_dependency_only_covers_referenced_columns() {
        let v = |cols: &str| TableVersion { schema: format!("md5:{cols}"), dml: 0, batch: 1, cols: cols.into() };
        let then = v("sr_item_sk:integer,sr_return_amt:numeric(12,2),sr_status:character varying(8)");
        let e = Entry {
            key: "metric:门店退货金额".into(),
            content: Content::Profile(Value::Null),
            deps: [("store_returns".to_string(), then)].into_iter().collect(),
            guards: vec![],
            status: Status::Valid,
            created_by: "A".into(),
            hits: 0,
            consumers: BTreeSet::new(),
            revision: 0,
        };
        let used: BTreeMap<String, BTreeSet<String>> =
            [("store_returns".to_string(), ["sr_item_sk", "sr_return_amt"].iter().map(|c| c.to_string()).collect())].into_iter().collect();
        let changed = vec!["store_returns".to_string()];
        let cur = |cols: &str| -> HashMap<String, TableVersion> { [("store_returns".to_string(), v(cols))].into_iter().collect() };
        let added = cur("sr_item_sk:integer,sr_return_amt:numeric(12,2),sr_status:character varying(8),sr_reason:character varying(20)");
        assert!(schema_breach(&e, &used, &added, &changed).is_none(), "无关列新增不应使口径失效");
        let unused_dropped = cur("sr_item_sk:integer,sr_return_amt:numeric(12,2)");
        assert!(schema_breach(&e, &used, &unused_dropped, &changed).is_none());
        let retyped = cur("sr_item_sk:integer,sr_return_amt:bigint,sr_status:character varying(8)");
        assert!(schema_breach(&e, &used, &retyped, &changed).is_some(), "引用列改类型必须失效");
        let dropped = cur("sr_item_sk:integer,sr_status:character varying(8)");
        assert!(schema_breach(&e, &used, &dropped, &changed).is_some(), "引用列删除必须失效");
        assert!(schema_breach(&e, &BTreeMap::new(), &added, &changed).is_some(), "没有列信息时按整表判断");
        assert!(schema_breach(&e, &used, &HashMap::new(), &changed).is_some(), "表不存在必须失效");
    }

    #[test]
    fn coverage_loss_reads_join_ratio() {
        let o = |r: f64| Outcome { pass: true, metrics: json!({"join_ratio": r}), ms: 0.0 };
        assert!((loss_of(&o(0.99)) - 0.01).abs() < 1e-12);
        assert_eq!(loss_of(&o(1.2)), 0.0);
    }

    #[tokio::test]
    async fn neural_lookup_service_routes_hit_diffs_refer_and_miss() {
        use axum::{routing::post, Json, Router};
        let app = Router::new().route(
            "/resolve",
            post(|Json(req): Json<Value>| async move {
                let q = req["query"].as_str().unwrap_or_default();
                assert!(req["definitions"].as_array().is_some_and(|d| d.len() == 2));
                Json(match q {
                    "exact_hit" => json!({"decision": "Hit", "keys": ["metric:rev_store"]}),
                    "homonym" => json!({"decision": "Diffs", "keys": ["metric:rev_store", "metric:rev_web"],
                                        "differences": "subject: store_sales vs web_sales"}),
                    "borderline" => json!({"decision": "Refer", "keys": ["metric:rev_store"],
                                           "message": "Confirm store channel scope before execution"}),
                    _ => json!({"decision": "Miss", "keys": []}),
                })
            }),
        );
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        let server = tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
        let base = format!("http://{addr}");

        let make_metric = |name: &str, fact: &str| Metric {
            name: name.into(),
            aliases: vec![],
            definition: format!("sum(net) on {fact}"),
            fact: fact.into(),
            measure: "sum(net)".into(),
            grain: vec!["id".into()],
            time: None,
            joins: vec![],
            filters: BTreeMap::new(),
            empty: Default::default(),
            caveats: vec![],
            examples: vec![],
            basis: Default::default(),
            entity: None,
            dedup: false,
            null_base: Default::default(),
            scale_base: Default::default(),
        };
        let m1 = make_metric("rev_store", "store_sales");
        let m2 = make_metric("rev_web", "web_sales");
        let e1 = Entry {
            key: "metric:rev_store".into(),
            content: Content::Metric(Box::new(m1.clone())),
            deps: Default::default(),
            guards: vec![],
            status: Status::Valid,
            created_by: "A".into(),
            hits: 0,
            consumers: BTreeSet::new(),
            revision: 0,
        };
        let e2 = Entry {
            key: "metric:rev_web".into(),
            content: Content::Metric(Box::new(m2.clone())),
            deps: Default::default(),
            guards: vec![],
            status: Status::Valid,
            created_by: "A".into(),
            hits: 0,
            consumers: BTreeSet::new(),
            revision: 0,
        };
        let defs = vec![lookup_descriptor(&e1, &m1), lookup_descriptor(&e2, &m2)];

        let hit = query_lookup_service(&base, "exact_hit", &[], &defs).await.unwrap();
        let hit_out = format_neural_resolution(hit["decision"].as_str().unwrap(), vec![view(&e1)], vec![], &hit);
        assert_eq!(hit_out["resolution"], "Hit");
        assert_eq!(hit_out["ambiguous"], false);
        assert_eq!(hit_out["metrics"].as_array().unwrap().len(), 1);

        let diffs = query_lookup_service(&base, "homonym", &[], &defs).await.unwrap();
        let diffs_out = format_neural_resolution(diffs["decision"].as_str().unwrap(), vec![view(&e1), view(&e2)], vec![], &diffs);
        assert_eq!(diffs_out["resolution"], "Diffs");
        assert_eq!(diffs_out["ambiguous"], true);
        assert_eq!(diffs_out["differences"], "subject: store_sales vs web_sales");

        let refer = query_lookup_service(&base, "borderline", &[], &defs).await.unwrap();
        let refer_out = format_neural_resolution(refer["decision"].as_str().unwrap(), vec![view(&e1)], vec![], &refer);
        assert_eq!(refer_out["resolution"], "Refer");
        assert!(refer_out["metrics"].as_array().unwrap().is_empty());
        assert_eq!(refer_out["candidates"].as_array().unwrap().len(), 1);

        let miss = query_lookup_service(&base, "absent_metric", &[], &defs).await.unwrap();
        let miss_out = format_neural_resolution(miss["decision"].as_str().unwrap(), vec![], vec![], &miss);
        assert_eq!(miss_out["resolution"], "Miss");
        assert!(miss_out["metrics"].as_array().unwrap().is_empty());
        server.abort();
    }
}
