//! Stateful MAVRA middleware sitting between LLM data agents and PostgreSQL.
//!
//! Coordinates cross-session knowledge sharing, table-version-bound condition guards, replay-evidenced validation
//! ordering, `REPEATABLE READ` snapshot-bound SQL execution, and gate-verified analytical/predictive definition reuse.

mod features;
mod metrics;
mod optimize;
mod profiles;

pub(crate) use profiles::profile;

pub use features::LearnReq;

pub use metrics::MetricEvidence;

use crate::catalog::{self, Catalog, TableVersion};
use crate::checks::{flip, fmt_on, same_on, Check, On, Outcome};
use crate::db::{lit, Db, QKind};
use crate::feedback::{Feedback, Obs, AUDIT_RATE};
use crate::flight::Flight;
use crate::knowledge::{BadPath, Content, Entry, JoinPath, Status, Store};
use crate::{sqlscan, sqlscope};
use anyhow::{anyhow, bail, Result};
use parking_lot::Mutex;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

/// 经验的共享范围。
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
pub enum Scope {
    /// 每个任务从头来（不复用）
    Task,
    /// 会话内复用（上下文里记得）
    Session,
    /// 同一个 Agent 跨会话复用（各家 Agent 自带的记忆）
    Agent,
    /// 中间层全局共享（跨会话、跨 Agent）
    Global,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
pub enum GuardMode {
    /// 不守护：记住了就直接用
    Off,
    /// 依赖变化时重跑守卫
    OnChange,
    /// 每次复用都重跑守卫
    Always,
}

/// 指标经验在依赖表有写入后的维护方式（对照组）。除 Off 外执行端都核对声明的引用；
/// 守卫所用的条件、受限修复与回归在各方式间相同，只有“何时重查、重查哪些条件、结论是否跨定义复用”不同。
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
#[serde(rename_all = "snake_case")]
pub enum Maint {
    /// 不守护：记住了就直接用，执行端也不核对引用
    Off,
    /// 只看表结构：结构指纹不变就刷新依赖版本继续用
    Schema,
    /// 逐写入撤销：依赖表有写入即正式撤销，不重验、不修复，只能重新提炼
    Revoke,
    /// 定义级重验：依赖表有写入即待验证，首次使用时重跑该定义的全部条件
    Definition,
    /// 条件级重验：只重查读到了变化表的条件；同一条件在同一版本上的结论跨定义复用
    Condition,
}

impl Maint {
    pub fn name(self) -> &'static str {
        match self {
            Maint::Off => "off",
            Maint::Schema => "schema",
            Maint::Revoke => "revoke",
            Maint::Definition => "definition",
            Maint::Condition => "condition",
        }
    }
}

#[derive(Clone, Debug, Serialize)]
pub struct MiddleConfig {
    pub name: String,
    pub scope: Scope,
    pub singleflight: bool,
    pub guard: GuardMode,
    pub feedback: bool,
    /// 执行前检查 Agent SQL 里的关联与粒度过滤
    pub validate_sql: bool,
    /// 相同 SQL、依赖未变时复用结果
    pub result_cache: bool,
    pub version_ttl_ms: u64,
    pub max_rows: usize,
    pub verbose: bool,
    /// 实验可固定候选级审计抽样；None 保持逐次随机审计。
    pub audit_seed: Option<u64>,
    /// 指标经验的可见范围，与其他经验的 scope 分开设置
    pub metric_scope: Scope,
    /// 指标经验的维护方式；Off 同时关闭执行端引用检查
    pub metric_maint: Maint,
    /// 条件结论复用：同一条件（键唯一性按表、列集合与过滤）在读到的表的当前版本上已有结论时，守卫、指标条件与修复回归直接复用，
    /// 同表同键的粒度修复复用已找到的过滤。条件级维护的一部分；默认关闭，其他实验的行为不变
    pub cond_reuse: bool,
    /// 按任务记录 run_sql 计算链（指标经验的提炼与评测用）
    pub record: bool,
    /// 通用验证缓存（对照基线）：维护路径上的验证 SQL（检查、守卫、修复、回放与回归）按“规范化 SQL + 读到的表的版本”缓存结果，
    /// 不区分条件类型、不做蕴含
    pub sql_cache: bool,
    /// 绑定快照的执行：声明了指标修订的 run_sql 在一个可重复读快照里先核对该修订的条件（同一事务性版本上已通过的结论直接用，
    /// 否则在该快照里检查），再在同一快照里执行；需要先 `catalog::install_tx_versions`
    pub snapshot_exec: bool,
    /// 实验用：核对之后、执行之前暂停的毫秒数，用来构造“核对与执行之间有写入提交”的交错
    pub exec_pause_ms: u64,
    /// Example-retrieval trajectory baseline: stores successful trajectories and retrieves by question similarity without validity maintenance.
    pub traj_memory: bool,
    /// 粒度修复要求唯一：不止一个过滤都能恢复“每键一行、不丢键”时（例如主数据与备份副本），结构判定分不出
    /// 哪个是业务上对的，不自动修复。关闭时取搜索到的第一个（早期行为）
    pub repair_unique: bool,
    /// 定义正在被别的请求维护（已撤销、修复回归中）时，后到的使用等这次维护结束再读结果，而不是直接返回不可用
    pub wait_repair: bool,
    /// 修复回归（G8）的参照用提炼出的示例 SQL（由 G6 核实能复现智能体自己的答案），而不是基准的判题 SQL：
    /// 部署中真正可得的参照。只影响修复，准入门槛不变
    pub g8_example: bool,
    /// 修复回归（G8）在学习时的快照上比较：参照查询与替代修订都在保存学习时数据的模式里执行。智能体的 SQL 只在
    /// 学习时的快照上被判对过，在当前数据上它本身可能已经过期。部署中对应数仓的 time travel；原型用准入前复制的模式
    pub g8_snapshot: Option<String>,
    /// 修复回归（G8）在单独保存的学习时快照库上比较（库由调用方建好并设到 `Middle::learn_db`）。
    /// 与 `g8_snapshot` 的区别：快照在另一个库里，智能体的连接看不到它
    pub g8_snapshot_db: bool,
    /// 优化修订：对已发布定义尝试保持语义的改写（规则改写、模型提议），在学习时快照与当前快照上验证等价、配对测量执行代价，
    /// 等价且显著更省的候选作为新修订发布；旧修订仍然正确，执行端宽限接受。默认关闭，其他实验的行为不变
    pub optimize: bool,
    /// 优化修订要求的最小平均节省比例（样本期间的执行时间）
    pub optimize_min_saving: f64,
    /// 特征定义（RelBench）：find_features、compose_features 与 find_program 工具，学习接口 /v1/learn_features
    pub feature_memory: bool,
    /// 条件不成立时尝试受限修复；关闭时定义失效即撤下，由使用者自行探查（“共享定义、全量重检、失败即失效”对照组）
    pub repair: bool,
    /// 修复准入的 G9：替代修订不得改变事实行未变的时间桶上的历史答案（需要学习时快照）
    pub history_check: bool,
    /// Optional HTTP endpoint (`MAVRA_LOOKUP_URL`, e.g., `http://127.0.0.1:8090`) for dense `BAAI/bge-m3` recall
    /// and 3-model `XLM-RoBERTa` (`BAAI/bge-reranker-base`) peer-difference scoring (`Hit / Diffs / Refer / Miss`).
    /// Falls back to deterministic local name/alias lookup when `None`.
    pub lookup_url: Option<String>,
    #[cfg(test)]
    #[serde(skip)]
    pub experiment_detach: bool,
    #[cfg(test)]
    #[serde(skip)]
    pub experiment_barrier: Option<Arc<(std::sync::atomic::AtomicBool, tokio::sync::Notify, tokio::sync::Notify)>>,
}

impl Default for MiddleConfig {
    fn default() -> Self {
        MiddleConfig {
            name: "middle".into(),
            scope: Scope::Global,
            singleflight: true,
            guard: GuardMode::OnChange,
            feedback: true,
            validate_sql: true,
            result_cache: true,
            version_ttl_ms: 200,
            max_rows: 50,
            verbose: false,
            audit_seed: None,
            metric_scope: Scope::Global,
            metric_maint: Maint::Condition,
            cond_reuse: false,
            record: false,
            sql_cache: false,
            snapshot_exec: false,
            exec_pause_ms: 0,
            traj_memory: false,
            repair_unique: true,
            wait_repair: true,
            g8_example: false,
            g8_snapshot: None,
            g8_snapshot_db: false,
            optimize: false,
            optimize_min_saving: 0.10,
            feature_memory: false,
            repair: true,
            history_check: true,
            lookup_url: std::env::var("MAVRA_LOOKUP_URL").ok().map(|s| s.trim().to_string()).filter(|s| !s.is_empty()),
            #[cfg(test)]
            experiment_detach: false,
            #[cfg(test)]
            experiment_barrier: None,
        }
    }
}

/// 权限：角色可访问的表（None = 全部）。
#[derive(Clone, Debug)]
pub struct Role {
    pub name: String,
    pub tables: Option<BTreeSet<String>>,
}

impl Role {
    pub fn all() -> Role {
        Role { name: "analyst".into(), tables: None }
    }
    pub fn allows(&self, t: &str) -> bool {
        self.tables.as_ref().is_none_or(|s| s.contains(t))
    }
}

#[derive(Clone, Debug)]
pub struct Ctx {
    pub agent: String,
    pub session: String,
    pub task: String,
    pub role: Role,
}

impl Ctx {
    pub fn new(agent: &str, session: &str, task: &str) -> Ctx {
        Ctx { agent: agent.into(), session: session.into(), task: task.into(), role: Role::all() }
    }
}

#[derive(Default)]
pub struct Stats {
    append_checks: AtomicU64,
    pub hits: AtomicU64,
    pub optimizations: AtomicU64,
    pub misses: AtomicU64,
    pub guard_runs: AtomicU64,
    pub guard_fails: AtomicU64,
    pub revocations: AtomicU64,
    pub repairs: AtomicU64,
    pub rejections: AtomicU64,
    pub notices: AtomicU64,
    pub sql_cache_hits: AtomicU64,
    pub sql_cache_misses: AtomicU64,
    pub snapshot_checks_run: AtomicU64,
    pub snapshot_checks_reused: AtomicU64,
    pub snapshot_rejections: AtomicU64,
}

fn inc(a: &AtomicU64) {
    a.fetch_add(1, Ordering::Relaxed);
}

enum Lookup {
    Hit(Entry),
    Miss,
    /// 守卫失败：经验已撤销，附带失败的守卫
    Violated {
        entry: Entry,
        failed: Check,
    },
}

type Versions = Arc<HashMap<String, TableVersion>>;

/// 见 `Middle::checkpoint`。
#[derive(Clone, Serialize)]
pub struct Checkpoint {
    store: HashMap<String, Entry>,
    evidence: HashMap<String, MetricEvidence>,
}

/// 一个任务里 run_sql 的计算链。
#[derive(Clone, Debug, Default, Serialize)]
pub struct TaskLog {
    pub calls: Vec<SqlCall>,
    /// 被拦下的 SQL：{sql, reason, metrics}
    pub rejections: Vec<Value>,
    pub finds: u32,
    /// find_metric 返回的有效指标 (key, revision)
    pub found: Vec<(String, u32)>,
}

/// 轨迹记忆的一条：学习题的题面、参与答案的 SQL 与算式。
#[derive(Clone, Debug, Serialize)]
pub struct TrajMemo {
    pub task: String,
    pub agent: String,
    pub question: String,
    pub sqls: Vec<String>,
    pub derivation: Option<String>,
    pub answer: String,
}

/// 题面相似度：查询的字符二元组有多少出现在题面里（查询通常比题面短，用包含度而不是 Jaccard）。
fn bigram_containment(query: &str, text: &str) -> f64 {
    let grams = |s: &str| -> BTreeSet<(char, char)> {
        let cs: Vec<char> = s.chars().filter(|c| !c.is_whitespace() && !c.is_ascii_punctuation()).flat_map(char::to_lowercase).collect();
        cs.windows(2).map(|w| (w[0], w[1])).collect()
    };
    let (q, t) = (grams(query), grams(text));
    if q.is_empty() {
        return 0.0;
    }
    q.intersection(&t).count() as f64 / q.len() as f64
}

#[derive(Clone, Debug, Serialize)]
pub struct SqlCall {
    /// 对 Agent 显示为 r{index}
    pub index: usize,
    pub sql: String,
    pub deps: BTreeMap<String, TableVersion>,
    pub result: Value,
    /// 本条 SQL 声明依据的指标经验
    pub metrics: Vec<(String, u32)>,
    pub source: String,
}

/// 每个任务最多查找记忆几次。超过之后查找只返回提示：没有相符的条目时，反复换词查找只会让上下文越来越长
pub(crate) const LOOKUP_LIMIT: u32 = 3;
pub(crate) const LOOKUP_NOTE: &str = "本任务已查找 3 次，没有与题目相符的条目；请直接查看表结构与数据计算，不要再查找";

fn task_key(ctx: &Ctx) -> String {
    format!("{}/{}/{}", ctx.agent, ctx.session, ctx.task)
}

fn scope_prefix(scope: Scope, ctx: &Ctx) -> String {
    match scope {
        Scope::Global => "G".into(),
        Scope::Agent => format!("A:{}", ctx.agent),
        Scope::Session => format!("S:{}/{}", ctx.agent, ctx.session),
        Scope::Task => format!("T:{}/{}/{}", ctx.agent, ctx.session, ctx.task),
    }
}

/// run_sql 的可选参数 metrics：[{key, revision}]。
fn metric_refs(args: &Value) -> Result<Vec<(String, u32)>> {
    let Some(a) = args.get("metrics").filter(|a| !a.is_null()) else { return Ok(vec![]) };
    let bad = || anyhow!("参数 metrics 应为 [{{\"key\": ..., \"revision\": ...}}]");
    a.as_array()
        .ok_or_else(bad)?
        .iter()
        .map(|x| {
            let key = x["key"].as_str().ok_or_else(bad)?;
            let rev = x["revision"]
                .as_u64()
                .or_else(|| x["revision"].as_str().and_then(|s| s.trim().trim_start_matches(['r', 'R']).parse().ok()))
                .ok_or_else(bad)?;
            // Agent 有时省略 find_metric 返回的 metric: 前缀，按同一 key 处理
            let key = key.trim();
            let key = if key.starts_with("metric:") { key.to_string() } else { format!("metric:{key}") };
            Ok((key, u32::try_from(rev)?))
        })
        .collect()
}

pub struct Middle {
    version_sources: catalog::VersionSources,
    append_checks: std::collections::HashSet<String>,
    pub db: Arc<Db>,
    pub cat: Catalog,
    pub cfg: MiddleConfig,
    store: Store,
    flight_v: Flight<Value>,
    flight_c: Flight<Outcome>,
    flight_ver: Flight<Versions>,
    pub fb: Feedback,
    versions: Mutex<Option<(Instant, Versions)>>,
    notices: Mutex<HashMap<String, Vec<String>>>,
    pub stats: Stats,
    tasks: Mutex<HashMap<String, TaskLog>>,
    /// 指标经验的验证证据（按完整键），不随 find_metric 返回
    metric_evidence: Mutex<HashMap<String, MetricEvidence>>,
    metric_events: Mutex<Vec<Value>>,
    /// 通用验证缓存：规范化 SQL + 版本签名 → 结果（`MiddleConfig::sql_cache`）
    vcache: Mutex<HashMap<String, crate::db::Rows>>,
    /// 绑定快照执行的条件结论：条件身份 + 读到的表的事务性版本 → 是否成立
    // One version per condition. Long-running old snapshots may evict a newer verdict,
    // but exact version comparison makes that a cache miss, and microbatches cannot accumulate old keys.
    snap_verdicts: Mutex<HashMap<String, (String, Outcome)>>,
    trajs: Mutex<Vec<TrajMemo>>,
    /// 每个任务调用记忆查找（find_metric / find_trajectory）的次数，超过 `LOOKUP_LIMIT` 后不再返回条目
    lookups: Mutex<HashMap<String, u32>>,
    /// 最近一次粒度修复因候选不唯一而放弃时的候选（表 → 过滤），供修复事件说明原因
    ambiguous: Mutex<HashMap<String, Vec<String>>>,
    /// 进行中的指标维护：完整键 → 在途合并的键（供修复期间到达的使用加入等待）
    maint_inflight: Mutex<HashMap<String, String>>,
    /// 设置后，LLM Agent 循环逐次记录工具调用（工作负载刻画用）
    pub trace: Option<crate::llm::Trace>,
    /// 学习时快照库的只读连接（`MiddleConfig::g8_snapshot_db`）；G8 在其中比较
    pub learn_db: Option<Arc<Db>>,
    /// 被优化修订替代的前一修订（完整键 → 条目）：它自己的条件仍成立时执行端宽限接受并附通知；
    /// 优化修订只因新增的前提失效时恢复为当前修订
    opt_prev: Mutex<HashMap<String, Entry>>,
    /// 已失效、不再接受的修订（完整键 → 修订号 → 原因）
    retired: Mutex<HashMap<String, BTreeMap<u32, String>>>,
}

fn join_key(a: &str, b: &str) -> String {
    if a <= b {
        format!("join:{a}|{b}")
    } else {
        format!("join:{b}|{a}")
    }
}

/// Stable FNV-style hash, sampled by candidate rather than scheduling order.
fn audit_candidate(seed: u64, candidate: &str) -> bool {
    let mut hash = 14695981039346656037u64 ^ seed;
    for byte in candidate.as_bytes() {
        hash = (hash ^ u64::from(*byte)).wrapping_mul(1099511628211);
    }
    hash % 10_000 < (AUDIT_RATE * 10_000.0) as u64
}

/// 绑定快照执行的条件结论键：条件（键唯一性的键列排序后）+ 它读到的表的事务性版本。
fn snap_key(c: &Check, vers: &HashMap<String, catalog::TxVersion>) -> Option<(String, String)> {
    let c = match c {
        Check::KeyUnique { table, cols, filter } => {
            let mut cols = cols.clone();
            cols.sort();
            Check::KeyUnique { table: table.clone(), cols, filter: filter.clone() }
        }
        other => other.clone(),
    };
    let tables = c.tables();
    let sig: Vec<_> = tables
        .iter()
        .map(|t| {
            let v = vers.get(t)?;
            Some((t, v.counter, &v.shape))
        })
        .collect::<Option<_>>()?;
    Some((c.key(), serde_json::to_string(&sig).expect("serializable snapshot identity")))
}

fn ver_sig(deps: &BTreeMap<String, TableVersion>) -> String {
    deps.iter().map(|(t, v)| format!("{t}:{}:{}:{}", v.batch, v.dml, &v.schema[..v.schema.len().min(8)])).collect::<Vec<_>>().join(",")
}

fn metric(o: &Outcome, k: &str) -> f64 {
    o.metrics.get(k).and_then(Value::as_f64).unwrap_or(0.0)
}

fn fanout_of(c: &Check, o: &Outcome) -> f64 {
    match c {
        Check::RowConservation { .. } => metric(o, "join_ratio"),
        _ => metric(o, "avg_mult"),
    }
}

fn outcome_text(c: &Check, o: &Outcome) -> String {
    match c {
        Check::KeyUnique { .. } | Check::KeyAliasUnique { .. } => {
            format!("{} 行只有 {} 个不同键（平均每键 {:.2} 行）", o.metrics["n_rows"], o.metrics["n_keys"], metric(o, "avg_mult"))
        }
        Check::DistinctKeyUnique { .. } => {
            format!("{} 个重复键去除完全相同的行后仍有 {} 行", o.metrics["n_keys"], o.metrics["n_rows"])
        }
        Check::DateKeysContiguous { .. } => {
            format!("{} 个月份中 {} 个月的日期键不连续", o.metrics["n_months"], o.metrics["n_bad"])
        }
        Check::SampleFanout { .. } => format!(
            "抽样 {} 行中 {} 行匹配多行（最多 {}，平均 {:.2}）",
            o.metrics["n_sample"],
            o.metrics["n_fanned"],
            o.metrics["max_mult"],
            metric(o, "avg_mult")
        ),
        Check::RowConservation { .. } => {
            format!("左表 {} 行，关联后 {} 行（{:.1} 倍）", o.metrics["n_left"], o.metrics["n_join"], metric(o, "join_ratio"))
        }
        Check::DateCoverage { .. } => {
            format!("{} 行中 {} 行有日期（{:.2}%）", o.metrics["n_rows"], o.metrics["n_dated"], metric(o, "join_ratio") * 100.0)
        }
        Check::NotNull { .. } => {
            format!("{} 行中 {} 行非空（{:.2}%）", o.metrics["n_rows"], o.metrics["n_nonnull"], metric(o, "join_ratio") * 100.0)
        }
        Check::MeasureScale { .. } => {
            format!("{} 个月的 |值| 中位数在 [{}, {}]", o.metrics["n_months"], o.metrics["lo"], o.metrics["hi"])
        }
        Check::PeriodCovered { .. } => {
            format!(
                "请求期间需覆盖 {} 个月，实际存在 {} 个月（{} 个日期键）",
                o.metrics["need_months"], o.metrics["n_months"], o.metrics["n_keys"]
            )
        }
        Check::PathCoverage { .. } | Check::KeyAliasCoverage { .. } => {
            format!(
                "到达的 {} 个事实行中 {} 行关联得上（{:.2}%）",
                o.metrics["n_left"],
                o.metrics["n_join"],
                metric(o, "join_ratio") * 100.0
            )
        }
    }
}

impl Middle {
    pub async fn new(db: Arc<Db>, cfg: MiddleConfig) -> Result<Middle> {
        let cat = Catalog::load(&db).await?;
        let version_sources = catalog::VersionSources::load(&db).await?;
        let append_checks = crate::delta::installed(&db).await?;
        Ok(Middle {
            version_sources,
            append_checks,
            db,
            cat,
            cfg,
            store: Store::default(),
            flight_v: Flight::default(),
            flight_c: Flight::default(),
            flight_ver: Flight::default(),
            fb: Feedback::default(),
            versions: Mutex::new(None),
            notices: Mutex::new(HashMap::new()),
            stats: Stats::default(),
            tasks: Mutex::new(HashMap::new()),
            metric_evidence: Mutex::new(HashMap::new()),
            metric_events: Mutex::new(Vec::new()),
            vcache: Mutex::new(HashMap::new()),
            snap_verdicts: Mutex::new(HashMap::new()),
            trajs: Mutex::new(vec![]),
            lookups: Mutex::new(HashMap::new()),
            ambiguous: Mutex::new(HashMap::new()),
            maint_inflight: Mutex::new(HashMap::new()),
            trace: None,
            learn_db: None,
            opt_prev: Mutex::new(HashMap::new()),
            retired: Mutex::new(HashMap::new()),
        })
    }

    fn log(&self, ctx: &Ctx, msg: impl AsRef<str>) {
        if self.cfg.verbose {
            eprintln!("    · [{}] {}", ctx.agent, msg.as_ref());
        }
    }

    /// 取出并清空该任务的计算链记录。
    pub fn take_task_log(&self, ctx: &Ctx) -> TaskLog {
        self.lookups.lock().remove(&task_key(ctx));
        self.tasks.lock().remove(&task_key(ctx)).unwrap_or_default()
    }

    /// 记录一次成功的 run_sql，返回给 Agent 的编号 r{n}。
    fn note_call(
        &self,
        ctx: &Ctx,
        sql: &str,
        refs: &[(String, u32)],
        result: &Value,
        source: &str,
        deps: BTreeMap<String, TableVersion>,
    ) -> Option<String> {
        if !self.cfg.record {
            return None;
        }
        let mut tasks = self.tasks.lock();
        let log = tasks.entry(task_key(ctx)).or_default();
        let index = log.calls.len() + 1;
        log.calls.push(SqlCall {
            index,
            sql: sql.to_string(),
            deps,
            result: result.clone(),
            metrics: refs.to_vec(),
            source: source.to_string(),
        });
        Some(format!("r{index}"))
    }

    fn note_rejection(&self, ctx: &Ctx, sql: &str, refs: &[(String, u32)], rej: &Value) {
        if self.cfg.record {
            self.tasks
                .lock()
                .entry(task_key(ctx))
                .or_default()
                .rejections
                .push(json!({"sql": sql, "reason": rej["reason"], "metrics": refs}));
        }
    }

    /// 记下一次记忆查找；本任务的查找次数超过上限时返回 true，调用方不再返回条目，让智能体直接探索
    fn lookup_exhausted(&self, ctx: &Ctx) -> bool {
        let mut m = self.lookups.lock();
        let n = m.entry(task_key(ctx)).or_default();
        *n += 1;
        *n > LOOKUP_LIMIT
    }

    fn note_find(&self, ctx: &Ctx, found: &[(String, u32)]) {
        if self.cfg.record {
            let mut tasks = self.tasks.lock();
            let log = tasks.entry(task_key(ctx)).or_default();
            log.finds += 1;
            log.found.extend_from_slice(found);
        }
    }

    fn scope_key(&self, ctx: &Ctx) -> String {
        scope_prefix(self.cfg.scope, ctx)
    }

    fn fk(&self, ctx: &Ctx, key: &str) -> String {
        format!("{}|{}", self.scope_key(ctx), key)
    }

    fn rows(&self) -> impl Fn(&str) -> f64 + '_ {
        move |t| self.cat.rows(t)
    }

    pub fn merged(&self) -> u64 {
        self.flight_v.merged.load(Ordering::Relaxed) + self.flight_c.merged.load(Ordering::Relaxed)
    }

    pub fn stats_json(&self) -> Value {
        let s = &self.stats;
        let g = |a: &AtomicU64| a.load(Ordering::Relaxed);
        json!({
            "append_checks": g(&s.append_checks), "knowledge_hits": g(&s.hits), "knowledge_misses": g(&s.misses), "inflight_merged": self.merged(),
            "guard_runs": g(&s.guard_runs), "guard_fails": g(&s.guard_fails), "revocations": g(&s.revocations),
            "repairs": g(&s.repairs), "optimizations": g(&s.optimizations), "sql_rejections": g(&s.rejections), "notices": g(&s.notices),
            "entries": self.store.len(), "feedback": self.fb.report(), "db": self.db.meter.snap(),
            "sql_cache": {"hits": g(&s.sql_cache_hits), "misses": g(&s.sql_cache_misses)},
            "snapshot_exec": {"checks_run": g(&s.snapshot_checks_run), "checks_reused": g(&s.snapshot_checks_reused),
                              "rejections": g(&s.snapshot_rejections)},
        })
    }

    pub fn knowledge(&self) -> Vec<Entry> {
        self.store.dump()
    }

    // ───────────────────────── 版本与依赖 ─────────────────────────

    async fn versions(&self) -> Result<Versions> {
        if let Some((t, v)) = &*self.versions.lock() {
            if t.elapsed() < Duration::from_millis(self.cfg.version_ttl_ms) {
                return Ok(v.clone());
            }
        }
        let (v, _) = self
            .flight_ver
            .run(true, "versions", || async { Ok(Arc::new(catalog::versions_with_tracking(&self.db, &self.version_sources).await?)) })
            .await?;
        *self.versions.lock() = Some((Instant::now(), v.clone()));
        Ok(v)
    }

    /// 轨迹记忆：保存一条成功轨迹（调用方负责判定成功）。
    pub fn remember_trajectory(&self, memo: TrajMemo) {
        self.trajs.lock().push(memo);
    }

    pub fn trajectories(&self) -> Vec<TrajMemo> {
        self.trajs.lock().clone()
    }

    /// 工具 find_trajectory：按题面相似度返回最多 3 条以往的成功轨迹。不检查数据是否已经变化。
    pub fn find_trajectory(&self, ctx: &Ctx, query: &str) -> Value {
        if self.lookup_exhausted(ctx) {
            if self.cfg.record {
                self.tasks.lock().entry(task_key(ctx)).or_default().finds += 1;
            }
            return json!({"trajectories": [], "note": LOOKUP_NOTE});
        }
        let mut scored: Vec<(f64, TrajMemo)> =
            self.trajs.lock().iter().map(|t| (bigram_containment(query, &t.question), t.clone())).filter(|(s, _)| *s >= 0.3).collect();
        scored.sort_by(|a, b| b.0.total_cmp(&a.0));
        scored.truncate(3);
        if self.cfg.record {
            self.tasks.lock().entry(task_key(ctx)).or_default().finds += 1;
        }
        json!({"trajectories": scored.iter().map(|(s, t)| json!({
            "similarity": (s * 100.0).round() / 100.0, "question": t.question, "sql": t.sqls, "derivation": t.derivation,
        })).collect::<Vec<_>>()})
    }

    /// 开场投递的示例检索对照（`traj-push`）：在会话开始时交给智能体、不占查找次数。相似度取两个方向的较大者：题面的二元组
    /// 出现在已存题目中的比例（`find_trajectory` 的检索），以及已存题目的题干（“口径”之前）的二元组出现在题面中的比例——
    /// 后者让题面提到同一指标、但另加维度条件的题也能取到学习会话，与 MAVRA 按指标名投递对等。不低于 0.3，
    /// 只留与最高者相差不超过 0.05 的，至多 3 条。
    pub fn deliver_trajectories(&self, query: &str) -> Vec<Value> {
        let score = |t: &TrajMemo| {
            let stem = t.question.split("口径").next().unwrap_or_default();
            bigram_containment(query, &t.question).max(bigram_containment(stem, query))
        };
        let mut scored: Vec<(f64, TrajMemo)> = self.trajs.lock().iter().map(|t| (score(t), t.clone())).filter(|(s, _)| *s >= 0.3).collect();
        scored.sort_by(|a, b| b.0.total_cmp(&a.0));
        let best = scored.first().map_or(0.0, |x| x.0);
        scored.retain(|x| x.0 >= best - 0.05);
        scored.truncate(3);
        scored
            .iter()
            .map(|(s, t)| {
                json!({"similarity": (s * 100.0).round() / 100.0, "question": t.question, "sql": t.sqls, "derivation": t.derivation})
            })
            .collect()
    }

    /// Currently committed transactional versions (when `mavra_version_state` tracking is active).
    async fn tx_now(&self, tables: &[String]) -> Result<HashMap<String, catalog::TxVersion>> {
        if !self.version_sources.transactional {
            return Ok(HashMap::new());
        }
        let list: Vec<String> = tables.iter().map(|t| lit(t)).collect();
        let sql = format!("{} and table_name in ({})", catalog::TX_VERSIONS_SQL, list.join(", "));
        Ok(catalog::tx_versions(&self.db.query(QKind::Meta, &sql).await?))
    }

    /// 让下一次请求重新读取版本（ETL 通知钩子；实验里也用来消除轮询间隔的影响）。
    pub fn invalidate_versions(&self) {
        *self.versions.lock() = None;
    }

    /// 经验库与指标验证证据的快照（评测用）。检查排序的反馈统计与计数器不在快照内，继续累计。
    pub fn checkpoint(&self) -> Checkpoint {
        Checkpoint { store: self.store.snapshot(), evidence: self.metric_evidence.lock().clone() }
    }

    /// 恢复快照，并把条目与证据记录的依赖版本改写为当前版本。只在数据内容已回到快照时的状态、
    /// 且调用方已逐表核对之后使用：此时快照里的结论在当前数据上依然成立，只是版本计数前进了。
    pub async fn restore(&self, cp: &Checkpoint) -> Result<()> {
        self.invalidate_versions();
        let cur = self.versions().await?;
        let rebase = |deps: &mut BTreeMap<String, TableVersion>| {
            for (t, v) in deps.iter_mut() {
                if let Some(c) = cur.get(t) {
                    *v = c.clone();
                }
            }
        };
        let mut map = cp.store.clone();
        for e in map.values_mut() {
            rebase(&mut e.deps);
        }
        self.store.replace(map);
        let mut ev = cp.evidence.clone();
        for x in ev.values_mut() {
            rebase(&mut x.versions);
        }
        *self.metric_evidence.lock() = ev;
        self.notices.lock().clear();
        self.metric_events.lock().clear();
        Ok(())
    }

    /// 维护路径上的验证查询。开启 `sql_cache` 时按“规范化 SQL + 读到的表的当前版本”复用结果，这是不理解条件语义的通用缓存。
    pub(crate) async fn vquery(&self, kind: QKind, sql: &str) -> Result<crate::db::Rows> {
        if !self.cfg.sql_cache {
            return self.db.query(kind, sql).await;
        }
        let tables: Vec<String> = sqlscan::tables(sql, &self.cat).into_iter().collect();
        let deps = self.deps_for(&tables).await?;
        let key = format!("{}@{}", sql.split_whitespace().collect::<Vec<_>>().join(" "), ver_sig(&deps));
        if let Some(r) = self.vcache.lock().get(&key).cloned() {
            inc(&self.stats.sql_cache_hits);
            return Ok(r);
        }
        inc(&self.stats.sql_cache_misses);
        let r = self.db.query(kind, sql).await?;
        self.vcache.lock().insert(key, r.clone());
        Ok(r)
    }

    async fn deps_for(&self, tables: &[String]) -> Result<BTreeMap<String, TableVersion>> {
        let v = self.versions().await?;
        Ok(tables.iter().filter_map(|t| v.get(t).map(|x| (t.clone(), x.clone()))).collect())
    }

    fn allowed(&self, ctx: &Ctx, tables: &[&str]) -> Result<()> {
        for t in tables {
            if self.cat.table(t).is_none() {
                bail!("表不存在：{t}");
            }
            if !ctx.role.allows(t) {
                bail!("权限不足：角色 {} 不能访问表 {t}", ctx.role.name);
            }
        }
        Ok(())
    }

    // ───────────────────────── 经验库：查、守卫、撤销 ─────────────────────────

    async fn lookup(&self, ctx: &Ctx, key: &str) -> Result<Lookup> {
        self.lookup_with(ctx, key, false).await
    }

    /// `force`：不论哪张依赖表变化都重跑全部守卫（指标经验的定义级重验用）。
    async fn lookup_with(&self, ctx: &Ctx, key: &str, force: bool) -> Result<Lookup> {
        let fk = self.fk(ctx, key);
        let Some(e) = self.store.get(&fk) else {
            inc(&self.stats.misses);
            return Ok(Lookup::Miss);
        };
        if e.status != Status::Valid || !e.deps.keys().all(|t| ctx.role.allows(t)) {
            inc(&self.stats.misses);
            return Ok(Lookup::Miss);
        }
        if self.cfg.guard == GuardMode::Off {
            return Ok(self.hit(ctx, &fk, e));
        }
        let cur = self.versions().await?;
        let changed: Vec<String> = e.deps.iter().filter(|(t, v)| cur.get(*t) != Some(*v)).map(|(t, _)| t.clone()).collect();
        let always = force || self.cfg.guard == GuardMode::Always;
        if changed.is_empty() && !always {
            return Ok(self.hit(ctx, &fk, e));
        }
        if e.guards.is_empty() {
            if changed.is_empty() {
                return Ok(self.hit(ctx, &fk, e));
            }
            // 没有可重验的不变量（如表画像、查询结果）：依赖一变就作废，下次重新探查
            self.revoke(&fk, &e, format!("依赖的表 {} 已变化", changed.join("、")), false);
            inc(&self.stats.misses);
            return Ok(Lookup::Miss);
        }
        let to_run: Vec<Check> = e.guards.iter().filter(|g| always || g.tables().iter().any(|t| changed.contains(t))).cloned().collect();
        for g in &to_run {
            inc(&self.stats.guard_runs);
            let o = if self.cfg.cond_reuse {
                self.cond_check(ctx, g, QKind::Guard).await?.0
            } else {
                self.exec_check(ctx, g, QKind::Guard).await?.0
            };
            self.log(ctx, format!("守卫「{}」→ {}", g.describe(), if o.pass { "通过" } else { "失败" }));
            if !o.pass {
                inc(&self.stats.guard_fails);
                self.revoke(&fk, &e, format!("守卫失败：{}，{}", g.describe(), outcome_text(g, &o)), true);
                return Ok(Lookup::Violated { entry: e, failed: g.clone() });
            }
        }
        let new_deps: BTreeMap<String, TableVersion> = e.deps.keys().filter_map(|t| cur.get(t).map(|v| (t.clone(), v.clone()))).collect();
        self.store.update(&fk, |x| x.deps = new_deps);
        Ok(self.hit(ctx, &fk, e))
    }

    fn hit(&self, ctx: &Ctx, fk: &str, e: Entry) -> Lookup {
        inc(&self.stats.hits);
        self.store.update(fk, |x| {
            x.hits += 1;
            x.consumers.insert(ctx.agent.clone());
        });
        Lookup::Hit(e)
    }

    fn revoke(&self, fk: &str, e: &Entry, reason: String, notify: bool) {
        inc(&self.stats.revocations);
        self.store.update(fk, |x| x.status = Status::Revoked(reason.clone()));
        if notify {
            let mut n = self.notices.lock();
            for a in &e.consumers {
                n.entry(a.clone())
                    .or_default()
                    .push(format!("你用过的经验「{}」已撤销（{}）。此前基于它得到的结果建议复核。", e.key, reason));
                inc(&self.stats.notices);
            }
        }
    }

    pub fn take_notices(&self, agent: &str) -> Vec<String> {
        self.notices.lock().remove(agent).unwrap_or_default()
    }

    fn new_entry(&self, ctx: &Ctx, key: &str, content: Content, deps: BTreeMap<String, TableVersion>, guards: Vec<Check>) -> Entry {
        Entry {
            key: key.to_string(),
            content,
            deps,
            guards,
            status: Status::Valid,
            created_by: ctx.agent.clone(),
            hits: 0,
            consumers: [ctx.agent.clone()].into_iter().collect(),
            revision: 0,
        }
    }

    // ───────────────────────── 检查 ─────────────────────────

    /// A missing or invalid summary falls through to the existing exact check. For bound
    /// requests both the summary and the fallback read from the caller's MVCC snapshot.
    async fn check_rows(&self, c: &Check, kind: QKind, snap: Option<&crate::db::Snapshot<'_>>) -> Result<crate::db::Rows> {
        let key = c.key();
        if self.append_checks.contains(&key) {
            let sql = format!("select * from mavra_delta.read_check({})", lit(&key));
            let rows = match snap {
                Some(s) => s.query(kind, &sql).await?,
                None => self.db.query(kind, &sql).await?,
            };
            if !rows.rows.is_empty() {
                inc(&self.stats.append_checks);
                return Ok(rows);
            }
        }
        match snap {
            Some(s) => s.query(kind, &c.sql()).await,
            None => self.vquery(kind, &c.sql()).await,
        }
    }

    /// 执行一个检查（不看经验库），在途合并，并把结果写进经验库。
    async fn exec_check(&self, ctx: &Ctx, c: &Check, kind: QKind) -> Result<(Outcome, bool)> {
        let deps = self.deps_for(&c.tables()).await?;
        let fkey = self.fk(ctx, &format!("{}@{}", c.key(), ver_sig(&deps)));
        let (o, merged) = self
            .flight_c
            .run(self.cfg.singleflight, &fkey, || async {
                // 绑定快照执行时，检查前后各读一次事务性版本：两次相同说明其间没有写入提交，检查所在快照恰好对应
                // 这组版本，结论可供之后同版本的快照直接使用（结果缓存可能返回旧数据，开着时不记录）
                let before = if self.cfg.snapshot_exec && !self.cfg.sql_cache { Some(self.tx_now(&c.tables()).await?) } else { None };
                let t = Instant::now();
                let rows = self.check_rows(c, kind, None).await?;
                let o = c.eval(&rows, t.elapsed().as_secs_f64() * 1000.0);
                if let Some(v) = before {
                    if self.tx_now(&c.tables()).await? == v {
                        if let Some((key, stamp)) = snap_key(c, &v) {
                            self.snap_verdicts.lock().insert(key, (stamp, o.clone()));
                        }
                    }
                }
                if kind == QKind::Check {
                    self.fb.record(c, &o, &self.rows());
                }
                Ok(o)
            })
            .await?;
        let key = format!("check:{}", c.key());
        let content = Content::CheckResult { check: c.clone(), outcome: o.clone() };
        self.store.put(&self.fk(ctx, &key), self.new_entry(ctx, &key, content, deps, vec![]));
        Ok((o, merged))
    }

    /// 经验库里是否已有该检查的有效结果。只读探测，不跑守卫；排序时把它视为零代价，真正使用仍经过 `lookup`。
    fn cached(&self, ctx: &Ctx, c: &Check) -> bool {
        self.store.get(&self.fk(ctx, &format!("check:{}", c.key()))).is_some_and(|e| e.status == Status::Valid)
    }

    /// 先查经验库里的检查结果，没有再执行。返回结果，以及本次是否实际访问了数据库（复用与合并都不算）。
    async fn run_check(&self, ctx: &Ctx, c: &Check) -> Result<(Outcome, bool)> {
        if let Lookup::Hit(e) = self.lookup(ctx, &format!("check:{}", c.key())).await? {
            if let Content::CheckResult { outcome, .. } = e.content {
                self.fb.record_reuse(c);
                self.log(ctx, format!("复用检查「{}」", c.describe()));
                return Ok((outcome, false));
            }
        }
        let (o, merged) = self.exec_check(ctx, c, QKind::Check).await?;
        if merged {
            self.fb.record_reuse(c);
        }
        self.log(
            ctx,
            format!(
                "{}检查「{}」→ {}（{:.0} ms）",
                if merged { "合并" } else { "执行" },
                c.describe(),
                if o.pass { "通过" } else { "失败" },
                o.ms
            ),
        );
        Ok((o, !merged))
    }

    // ───────────────────────── 工具：表 ─────────────────────────

    pub fn list_tables(&self, ctx: &Ctx) -> Value {
        let t: Vec<Value> = self
            .cat
            .tables
            .values()
            .filter(|t| ctx.role.allows(&t.name))
            .map(|t| json!({"table": t.name, "rows_est": t.rows_est as i64, "columns": t.cols.len(), "comment": t.comment}))
            .collect();
        json!({ "tables": t })
    }

    pub async fn describe_table(&self, ctx: &Ctx, table: &str) -> Result<Value> {
        self.allowed(ctx, &[table])?;
        let key = format!("profile:{table}");
        if let Lookup::Hit(e) = self.lookup(ctx, &key).await? {
            if let Content::Profile(v) = e.content {
                self.log(ctx, format!("复用表画像 {table}"));
                return Ok(json!({"profile": v, "source": "reused"}));
            }
        }
        let deps = self.deps_for(&[table.to_string()]).await?;
        let (v, merged) = self
            .flight_v
            .run(self.cfg.singleflight, &self.fk(ctx, &format!("profile:{table}@{}", ver_sig(&deps))), || self.probe_table(table))
            .await?;
        self.log(ctx, format!("{}探查表 {table}", if merged { "合并" } else { "执行" }));
        self.store.put(&self.fk(ctx, &key), self.new_entry(ctx, &key, Content::Profile(v.clone()), deps, vec![]));
        Ok(json!({"profile": v, "source": if merged { "merged" } else { "explored" }}))
    }

    async fn probe_table(&self, table: &str) -> Result<Value> {
        let t = self.cat.table(table).ok_or_else(|| anyhow!("表不存在：{table}"))?;
        let cnts: Vec<String> = t.cols.iter().map(|c| format!("count({})", c.name)).collect();
        let r = self.db.query(QKind::Probe, &format!("select count(*), {} from {table}", cnts.join(", "))).await?;
        let n = r.i64(0, 0).unwrap_or(0);
        let sample = self.db.query(QKind::Probe, &format!("select * from {table} limit 3")).await?;
        let st = self
            .db
            .query(
                QKind::Meta,
                &format!(
                    "select attname, n_distinct, most_common_vals::text from pg_stats \
                     where schemaname = 'public' and tablename = {}",
                    lit(table)
                ),
            )
            .await?;
        let mut stats: HashMap<String, (f64, Option<String>)> = HashMap::new();
        for i in 0..st.rows.len() {
            if let Some(c) = st.cell(i, 0) {
                stats.insert(c.to_string(), (st.f64(i, 1).unwrap_or(0.0), st.cell(i, 2).map(str::to_string)));
            }
        }
        let cols: Vec<Value> = t
            .cols
            .iter()
            .enumerate()
            .map(|(i, c)| {
                let nn = r.i64(0, i + 1).unwrap_or(0);
                let (nd, mcv) = stats.get(&c.name).cloned().unwrap_or((0.0, None));
                let nd_abs = if nd < 0.0 { -nd * n as f64 } else { nd };
                let mut v = json!({
                    "name": c.name, "type": c.dtype,
                    "null_ratio": if n > 0 { 1.0 - nn as f64 / n as f64 } else { 0.0 },
                    "distinct_est": nd_abs.round() as i64,
                });
                if let Some(cm) = &c.comment {
                    v["comment"] = json!(cm);
                }
                if (1.0..=20.0).contains(&nd_abs) {
                    v["common_values"] = json!(mcv);
                }
                v
            })
            .collect();
        Ok(json!({"table": table, "comment": t.comment, "row_count": n, "columns": cols, "sample_rows": sample.to_json(3)}))
    }

    // ───────────────────────── 工具：关联 ─────────────────────────

    /// 读取（必要时重验）某表对的关联经验。
    async fn join_entry(&self, ctx: &Ctx, a: &str, b: &str) -> Result<(Vec<JoinPath>, Vec<BadPath>, &'static str)> {
        self.join_entry_with(ctx, a, b, false).await
    }

    async fn join_entry_with(&self, ctx: &Ctx, a: &str, b: &str, force: bool) -> Result<(Vec<JoinPath>, Vec<BadPath>, &'static str)> {
        let key = join_key(a, b);
        match self.lookup_with(ctx, &key, force).await? {
            Lookup::Hit(e) => match e.content {
                Content::Join { paths, bad } => Ok((paths, bad, "reused")),
                _ => Ok((vec![], vec![], "none")),
            },
            Lookup::Miss => Ok((vec![], vec![], "none")),
            Lookup::Violated { entry, failed } => {
                let Content::Join { paths, bad } = entry.content else { return Ok((vec![], vec![], "none")) };
                let hint = match &failed {
                    Check::KeyUnique { table, cols, .. } => Some((table.clone(), cols.clone())),
                    _ => None,
                };
                self.log(ctx, format!("关联经验 {key} 失效，重新验证并尝试修复粒度"));
                let mut new_paths = vec![];
                let mut new_bad = bad;
                for p in paths {
                    let mut filters = p.filters.clone();
                    if let Some((t, _)) = &hint {
                        filters.remove(t);
                    }
                    match self.validate(ctx, &p.left, &p.right, &p.on, filters, hint.clone()).await? {
                        Ok(np) => new_paths.push(np),
                        Err(x) => new_bad.push(x),
                    }
                }
                self.save_join(ctx, a, b, new_paths.clone(), new_bad.clone(), entry.revision + 1).await?;
                Ok((new_paths, new_bad, "revalidated"))
            }
        }
    }

    async fn save_join(&self, ctx: &Ctx, a: &str, b: &str, paths: Vec<JoinPath>, bad: Vec<BadPath>, rev: u32) -> Result<()> {
        let key = join_key(a, b);
        let deps = self.deps_for(&[a.to_string(), b.to_string()]).await?;
        let guards: Vec<Check> = paths.iter().flat_map(|p| p.guards()).collect();
        let mut e = self.new_entry(ctx, &key, Content::Join { paths, bad }, deps, guards);
        e.revision = rev;
        self.store.put(&self.fk(ctx, &key), e);
        Ok(())
    }

    /// 把一次验证结论并入表对的关联经验。
    async fn merge_join(&self, ctx: &Ctx, a: &str, b: &str, verdict: &std::result::Result<JoinPath, BadPath>) -> Result<()> {
        let fk = self.fk(ctx, &join_key(a, b));
        let (mut paths, mut bad, rev) = match self.store.get(&fk) {
            Some(Entry { content: Content::Join { paths, bad }, status: Status::Valid, revision, .. }) => (paths, bad, revision),
            _ => (vec![], vec![], 0),
        };
        match verdict {
            Ok(p) if !paths.iter().any(|x| same_on(&x.on, &p.on) && x.left == p.left) => paths.push(p.clone()),
            Err(x) if !bad.iter().any(|y| same_on(&y.on, &x.on)) => bad.push(x.clone()),
            _ => {}
        }
        self.save_join(ctx, a, b, paths, bad, rev).await
    }

    /// 验证一个具体写法：left 为“多”侧，right 为“一”侧。
    /// 返回 Ok(路径) 或 Err(反例)。遇到“几乎唯一”的键会尝试修复粒度（找一个能恢复唯一性的行过滤）。
    async fn validate(
        &self,
        ctx: &Ctx,
        left: &str,
        right: &str,
        on: &On,
        mut filters: BTreeMap<String, String>,
        hint: Option<(String, Vec<String>)>,
    ) -> Result<std::result::Result<JoinPath, BadPath>> {
        let mut tried_repair: BTreeSet<String> = BTreeSet::new();
        if let Some((t, cols)) = hint {
            tried_repair.insert(t.clone());
            if let Some(f) = self.repair_grain(ctx, &t, &cols).await? {
                filters.insert(t, f);
            }
        }
        let lcols: Vec<String> = on.iter().map(|(l, _)| l.clone()).collect();
        let rcols: Vec<String> = on.iter().map(|(_, r)| r.clone()).collect();
        'retry: loop {
            let lf = filters.get(left).cloned();
            let rf = filters.get(right).cloned();
            let key_check = Check::KeyUnique { table: right.into(), cols: rcols.clone(), filter: rf.clone() };
            let checks = vec![
                key_check.clone(),
                Check::RowConservation { left: left.into(), right: right.into(), on: on.clone(), lf: lf.clone(), rf: rf.clone() },
                Check::SampleFanout { left: left.into(), right: right.into(), on: on.clone(), lf: lf.clone(), rf: rf.clone(), n: 1000 },
            ];
            let rows = self.rows();
            let ordered = self.fb.order(self.cfg.feedback, checks, &rows, &|c: &Check| self.cached(ctx, c));
            let mut seen: Vec<Obs> = vec![];
            let mut key_outcome: Option<Outcome> = None;
            let mut rc: Option<Outcome> = None;
            let mut failed: Option<(Check, Outcome)> = None;
            let mut audited = false;
            for (idx, c) in ordered.iter().enumerate() {
                let (o, executed) = self.run_check(ctx, c).await?;
                seen.push(Obs::new(c, &o, executed, &rows));
                if *c == key_check {
                    key_outcome = Some(o.clone());
                }
                if o.pass {
                    if matches!(c, Check::RowConservation { .. }) {
                        rc = Some(o);
                    }
                    continue;
                }
                // 补充观测缓解提前停止的选择偏差；不是无偏因果估计。
                // 剩余检查走相同的有效缓存路径，避免把本可复用的结果算成强制执行成本。
                // 审计开销照常计入整体数据库成本。
                let audit = match self.cfg.audit_seed {
                    Some(seed) => audit_candidate(seed, &serde_json::to_string(&(left, right, on, &filters))?),
                    None => rand::random::<f64>() < AUDIT_RATE,
                };
                if self.cfg.feedback && audit {
                    audited = true;
                    for rest in &ordered[idx + 1..] {
                        let (ro, executed) = self.run_check(ctx, rest).await?;
                        seen.push(Obs::new(rest, &ro, executed, &rows));
                        if *rest == key_check {
                            key_outcome = Some(ro);
                        }
                    }
                }
                failed = Some((c.clone(), o));
                break;
            }
            if let Some((c, o)) = failed {
                // 重排不改变结论：抽样扇出、行数守恒失败都蕴含右侧键不唯一，但是否修复粒度要看键唯一性的平均倍数。
                // 其他检查先失败时补查键唯一性（常可复用），因此修复与判定和默认顺序一致。
                let probe_key = !tried_repair.contains(right);
                let probed = key_outcome.is_none() && probe_key;
                if probed {
                    key_outcome = Some(self.run_check(ctx, &key_check).await?.0);
                }
                self.fb.episode(seen, audited, probe_key);
                if let Some(ko) = key_outcome.as_ref().filter(|ko| !ko.pass) {
                    let avg = metric(ko, "avg_mult");
                    if avg > 1.0 && avg < 1.5 && tried_repair.insert(right.to_string()) {
                        if let Some(f) = self.repair_grain(ctx, right, &rcols).await? {
                            filters.insert(right.to_string(), f);
                            continue 'retry;
                        }
                    }
                }
                // 反例说明优先取键唯一性的结果，不同顺序给出同样的诊断
                let (c, o) = match key_outcome {
                    Some(ko) if !ko.pass => (key_check, ko),
                    _ => (c, o),
                };
                return Ok(Err(BadPath {
                    left: left.into(),
                    right: right.into(),
                    on: on.clone(),
                    reason: format!("{}：{}", c.describe(), outcome_text(&c, &o)),
                    fanout: fanout_of(&c, &o),
                }));
            }
            self.fb.episode(seen, audited, false);
            let rc = rc.ok_or_else(|| anyhow!("缺少行数守恒检查"))?;
            let (n_left, n_right, n_join) = (metric(&rc, "n_left") as i64, metric(&rc, "n_right") as i64, metric(&rc, "n_join") as i64);
            // 基数：若关联行数不超过右表行数，左侧也可能唯一（1:1），需要确认——它会成为守卫
            let mut left_unique = false;
            if n_join <= n_right {
                let c = Check::KeyUnique { table: left.into(), cols: lcols.clone(), filter: lf.clone() };
                let (o, _) = self.run_check(ctx, &c).await?;
                left_unique = o.pass;
                let avg = metric(&o, "avg_mult");
                if !o.pass && avg > 1.0 && avg < 1.5 && tried_repair.insert(left.to_string()) {
                    if let Some(f) = self.repair_grain(ctx, left, &lcols).await? {
                        filters.insert(left.to_string(), f);
                        continue 'retry;
                    }
                }
            }
            let loss = if n_left > 0 { 1.0 - n_join as f64 / n_left as f64 } else { 0.0 };
            let mut evidence = vec![format!("{left} {n_left} 行中 {n_join} 行关联得上（{:.1}% 关联不上）", loss.max(0.0) * 100.0)];
            for (t, f) in &filters {
                evidence.push(format!("{t} 需过滤 {f} 才能保持每键一行"));
            }
            let p = JoinPath {
                left: left.into(),
                right: right.into(),
                on: on.clone(),
                filters: filters.clone(),
                left_unique,
                right_unique: true,
                n_left,
                n_join,
                loss_ratio: loss.max(0.0),
                evidence,
            };
            self.log(ctx, format!("验证通过 {left}⋈{right} {} 基数 {}", fmt_on(on), p.cardinality()));
            return Ok(Ok(p));
        }
    }

    /// 两个方向都试（小表先作“一”侧）。
    async fn validate_pair(&self, ctx: &Ctx, a: &str, b: &str, on: &On) -> Result<std::result::Result<JoinPath, BadPath>> {
        let orients = if self.cat.rows(a) >= self.cat.rows(b) {
            [(a, b, on.clone()), (b, a, flip(on))]
        } else {
            [(b, a, flip(on)), (a, b, on.clone())]
        };
        let mut worst: Option<BadPath> = None;
        for (l, r, o) in orients {
            match self.validate(ctx, l, r, &o, BTreeMap::new(), None).await? {
                Ok(p) => return Ok(Ok(p)),
                Err(x) => {
                    if worst.as_ref().is_none_or(|w| x.fanout > w.fanout) {
                        worst = Some(x);
                    }
                }
            }
        }
        let mut w = worst.ok_or_else(|| anyhow!("无验证结果"))?;
        w.reason = format!("两侧键都不唯一（多对多，会膨胀）。{}", w.reason);
        Ok(Err(w))
    }

    /// 粒度修复：`table` 在 `cols` 上几乎唯一时，找一个低基数列上的取值，
    /// 使过滤后键唯一且不丢任何键（例如状态流水表只取“完成”状态）。
    async fn repair_grain(&self, ctx: &Ctx, table: &str, cols: &[String]) -> Result<Option<String>> {
        if self.cfg.cond_reuse {
            if let Some(f) = self.known_grain_filter(ctx, table, cols).await? {
                self.log(ctx, format!("粒度修复：复用 {table} 在当前版本上已找到的过滤 {f}"));
                return Ok(Some(f));
            }
            // 同一张表、同一组键在当前版本上已搜索过且没有唯一可用的过滤：搜索结论与检查结论一样按版本共享
            if let Some(cands) = self.known_grain_failure(ctx, table, cols).await? {
                self.log(ctx, format!("粒度修复：复用 {table} 在当前版本上的搜索结论（没有唯一可用的过滤）"));
                let mut amb = self.ambiguous.lock();
                amb.remove(table);
                if cands.len() > 1 {
                    amb.insert(table.to_string(), cands);
                }
                return Ok(None);
            }
        }
        let st = self
            .db
            .query(
                QKind::Meta,
                &format!(
                    "select s.attname, case when s.n_distinct < 0 then -s.n_distinct * c.reltuples else s.n_distinct end \
                     from pg_stats s join pg_namespace n on n.nspname = s.schemaname \
                     join pg_class c on c.relnamespace = n.oid and c.relname = s.tablename \
                     where s.schemaname = 'public' and s.tablename = {}",
                    lit(table)
                ),
            )
            .await?;
        let mut cands: Vec<(f64, String)> = (0..st.rows.len())
            .filter_map(|i| Some((st.f64(i, 1)?, st.cell(i, 0)?.to_string())))
            .filter(|(nd, c)| (1.0..=20.0).contains(nd) && !cols.contains(c))
            .collect();
        cands.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap_or(std::cmp::Ordering::Equal));
        let keys = cols.join(", ");
        let nn = cols.iter().map(|c| format!("{c} is not null")).collect::<Vec<_>>().join(" and ");
        // 不同键的个数（按键分组，可用哈希聚合）
        let total = self
            .vquery(QKind::Repair, &format!("select count(*) from (select 1 from {table} where {nn} group by {keys}) g"))
            .await?
            .i64(0, 0)
            .unwrap_or(0);
        // 过滤 c = v 可用，当且仅当取 v 的行恰好 total 行且覆盖全部 total 个键（每键一行、不丢键）。
        // 先按取值计行数（便宜），行数不等于 total 的取值不可能可用；只对剩下的取值数键
        let mut found: Vec<String> = vec![];
        'search: for (_, c) in cands {
            let r = self.vquery(QKind::Repair, &format!("select {c}::text, count(*) from {table} where {nn} group by 1")).await?;
            for i in 0..r.rows.len() {
                let (Some(v), Some(n)) = (r.cell(i, 0), r.i64(i, 1)) else { continue };
                if n != total {
                    continue;
                }
                let f = format!("{table}.{c} = {}", lit(v));
                let u = self
                    .vquery(
                        QKind::Repair,
                        &format!(
                            "select coalesce(sum(n), 0)::bigint, count(*) from \
                             (select count(*) as n from {table} where {nn} and {f} group by {keys}) g"
                        ),
                    )
                    .await?;
                if u.i64(0, 0) == Some(total) && u.i64(0, 1) == Some(total) {
                    found.push(f);
                    if !self.cfg.repair_unique {
                        break 'search;
                    }
                }
            }
        }
        self.ambiguous.lock().remove(table);
        if found.len() != 1 {
            self.save_grain_failure(ctx, table, cols, &found).await?;
        }
        match found.as_slice() {
            [] => {
                self.log(ctx, format!("粒度修复：{table} 没找到能恢复唯一性的过滤"));
                Ok(None)
            }
            [f] => {
                inc(&self.stats.repairs);
                self.log(ctx, format!("粒度修复：{table} 取 {f} 后每个键恰好一行"));
                self.save_grain(ctx, table, cols, f).await?;
                Ok(Some(f.clone()))
            }
            _ => {
                self.log(
                    ctx,
                    format!("粒度修复：{table} 有多个过滤都能恢复唯一性（{}），结构上分不出哪个对，不自动修复", found.join("；")),
                );
                self.ambiguous.lock().insert(table.to_string(), found);
                Ok(None)
            }
        }
    }

    /// 最近一次粒度修复因候选不唯一而放弃时的候选。
    pub(crate) fn ambiguous_repair(&self, table: &str) -> Option<Vec<String>> {
        self.ambiguous.lock().get(table).cloned()
    }

    async fn save_grain(&self, ctx: &Ctx, table: &str, cols: &[String], filter: &str) -> Result<()> {
        let key = format!("grain:{table}");
        let deps = self.deps_for(&[table.to_string()]).await?;
        let guard = Check::KeyUnique { table: table.into(), cols: cols.to_vec(), filter: Some(filter.into()) };
        let content = Content::Profile(json!({"table": table, "key": cols, "filter": filter}));
        self.store.put(&self.fk(ctx, &key), self.new_entry(ctx, &key, content, deps, vec![guard]));
        Ok(())
    }

    fn grain_failure_key(table: &str, cols: &[String]) -> String {
        let mut c = cols.to_vec();
        c.sort();
        format!("grain-search:{table}:{}", c.join(","))
    }

    /// 记录一次没有唯一可用过滤的粒度修复搜索（没找到，或多个候选分不出对错），绑定表的当前版本。
    async fn save_grain_failure(&self, ctx: &Ctx, table: &str, cols: &[String], cands: &[String]) -> Result<()> {
        let key = Self::grain_failure_key(table, cols);
        let deps = self.deps_for(&[table.to_string()]).await?;
        let content = Content::Profile(json!({"table": table, "key": cols, "candidates": cands}));
        self.store.put(&self.fk(ctx, &key), self.new_entry(ctx, &key, content, deps, vec![]));
        Ok(())
    }

    /// 当前版本上已有的失败搜索结论：返回当时的候选（空表示没找到）；表有写入后失效。
    pub(crate) async fn known_grain_failure(&self, ctx: &Ctx, table: &str, cols: &[String]) -> Result<Option<Vec<String>>> {
        let Some(e) = self.store.get(&self.fk(ctx, &Self::grain_failure_key(table, cols))) else { return Ok(None) };
        let Content::Profile(g) = &e.content else { return Ok(None) };
        let deps = self.deps_for(&[table.to_string()]).await?;
        if e.status != Status::Valid || e.deps != deps {
            return Ok(None);
        }
        Ok(Some(serde_json::from_value(g["candidates"].clone()).unwrap_or_default()))
    }

    /// 工具 join_path：两表怎么关联？已知就复用，未知就探索（先单列、再补第二列）。
    pub async fn join_path(&self, ctx: &Ctx, a: &str, b: &str) -> Result<Value> {
        self.allowed(ctx, &[a, b])?;
        let (paths, bad, src) = self.join_entry(ctx, a, b).await?;
        if !paths.is_empty() {
            self.log(ctx, format!("复用关联经验 {a}⋈{b}（{src}）"));
            return Ok(json!({"paths": paths, "known_bad": bad, "source": src}));
        }
        let fkey = format!("explore:{}@{}", join_key(a, b), self.scope_key(ctx));
        let (v, merged) = self.flight_v.run(self.cfg.singleflight, &fkey, || self.explore_join(ctx, a, b, bad.clone())).await?;
        let paths: Vec<JoinPath> = serde_json::from_value(v["paths"].clone()).unwrap_or_default();
        let bad: Vec<BadPath> = serde_json::from_value(v["bad"].clone()).unwrap_or_default();
        self.save_join(ctx, a, b, paths.clone(), bad.clone(), 0).await?;
        let note = if paths.is_empty() { Some("没有找到可靠的关联路径") } else { None };
        Ok(json!({"paths": paths, "known_bad": bad, "source": if merged { "merged" } else { "explored" }, "note": note}))
    }

    async fn explore_join(&self, ctx: &Ctx, a: &str, b: &str, mut bad: Vec<BadPath>) -> Result<Value> {
        let mut pairs = self.cat.match_pairs(a, b);
        if pairs.is_empty() {
            return Ok(json!({"paths": [], "bad": bad}));
        }
        let (ta, tb) = (self.cat.table(a).unwrap(), self.cat.table(b).unwrap());
        let dist = |p: &(String, String, bool)| ta.distinct_est(&p.0).min(tb.distinct_est(&p.1));
        pairs.sort_by(|x, y| y.2.cmp(&x.2).then(dist(y).partial_cmp(&dist(x)).unwrap_or(std::cmp::Ordering::Equal)));
        let top = pairs[0].clone();
        let mut cands: Vec<On> = vec![vec![(top.0.clone(), top.1.clone())]];
        for p in self.complement_rank(a, b, &top, &pairs[1..]).await?.into_iter().take(2) {
            cands.push(vec![(top.0.clone(), top.1.clone()), (p.0, p.1)]);
        }
        let mut paths = vec![];
        for on in cands {
            if bad.iter().any(|x| same_on(&x.on, &on)) {
                self.log(ctx, format!("跳过已证伪的写法 {}", fmt_on(&on)));
                continue;
            }
            match self.validate_pair(ctx, a, b, &on).await? {
                Ok(p) => {
                    paths.push(p);
                    break;
                }
                Err(x) => {
                    self.log(ctx, format!("写法 {} 被证伪：{}", fmt_on(&on), x.reason));
                    bad.push(x);
                }
            }
        }
        Ok(json!({"paths": paths, "bad": bad}))
    }

    /// 复合键探索：在大表上抽样若干个首列取值，看哪一列能把首列“补全”成唯一键。
    async fn complement_rank(
        &self,
        a: &str,
        b: &str,
        top: &(String, String, bool),
        rest: &[(String, String, bool)],
    ) -> Result<Vec<(String, String, bool)>> {
        if rest.is_empty() {
            return Ok(vec![]);
        }
        let a_big = self.cat.rows(a) >= self.cat.rows(b);
        let (big, base) = if a_big { (a, &top.0) } else { (b, &top.1) };
        let side = |p: &(String, String, bool)| if a_big { p.0.clone() } else { p.1.clone() };
        let cnts: Vec<String> = rest.iter().map(|p| format!("count(distinct ({base}, {}))", side(p))).collect();
        let r = self
            .db
            .query(
                QKind::Probe,
                &format!(
                    "with k as (select distinct {base} from {big} where {base} is not null limit 200) \
                     select count(*), {} from {big} t join k using ({base})",
                    cnts.join(", ")
                ),
            )
            .await?;
        let mut ranked: Vec<(i64, (String, String, bool))> =
            rest.iter().enumerate().map(|(i, p)| (r.i64(0, i + 1).unwrap_or(0), p.clone())).collect();
        ranked.sort_by_key(|x| std::cmp::Reverse(x.0));
        Ok(ranked.into_iter().map(|(_, p)| p).collect())
    }

    /// 某个具体写法是否成立（先查经验，未知才验证）。
    async fn verdict(&self, ctx: &Ctx, a: &str, b: &str, on: &On) -> Result<(std::result::Result<JoinPath, BadPath>, &'static str)> {
        self.verdict_with(ctx, a, b, on, false).await
    }

    /// `force`：关联经验的全部守卫都重跑，见 `lookup_with`。
    async fn verdict_with(
        &self,
        ctx: &Ctx,
        a: &str,
        b: &str,
        on: &On,
        force: bool,
    ) -> Result<(std::result::Result<JoinPath, BadPath>, &'static str)> {
        let (paths, bad, src) = self.join_entry_with(ctx, a, b, force).await?;
        // 同一组关联列可能以两个方向各存一条路径（定义按自己的方向验证过），优先取调用方的方向
        if let Some(p) = paths.iter().find(|p| same_on(&p.on, on) && p.left == a).or_else(|| paths.iter().find(|p| same_on(&p.on, on))) {
            return Ok((Ok(p.clone()), src));
        }
        if let Some(x) = bad.iter().find(|x| same_on(&x.on, on)) {
            return Ok((Err(x.clone()), src));
        }
        let fkey = format!("verdict:{}:{}@{}", join_key(a, b), fmt_on(on), self.scope_key(ctx));
        let (v, merged) = self
            .flight_v
            .run(self.cfg.singleflight, &fkey, || async {
                let r = self.validate_pair(ctx, a, b, on).await?;
                Ok(match r {
                    Ok(p) => json!({"ok": p}),
                    Err(x) => json!({"bad": x}),
                })
            })
            .await?;
        let r = match v.get("ok") {
            Some(p) => Ok(serde_json::from_value::<JoinPath>(p.clone())?),
            None => Err(serde_json::from_value::<BadPath>(v["bad"].clone())?),
        };
        self.merge_join(ctx, a, b, &r).await?;
        Ok((r, if merged { "merged" } else { "explored" }))
    }

    /// 工具 check_join：验证 Agent 给出的关联写法。
    pub async fn check_join(&self, ctx: &Ctx, a: &str, b: &str, on: &On) -> Result<Value> {
        self.allowed(ctx, &[a, b])?;
        self.cat.validate_join(a, b, on)?;
        let (r, src) = self.verdict(ctx, a, b, on).await?;
        Ok(match r {
            Ok(p) => json!({"valid": true, "path": p, "source": src}),
            Err(x) => json!({"valid": false, "bad": x, "source": src}),
        })
    }

    // ───────────────────────── 工具：执行 ─────────────────────────

    /// `refs`：本条 SQL 声明依据的指标经验 (key, revision)，执行前核对仍然有效。
    pub async fn run_sql_with(&self, ctx: &Ctx, sql: &str, refs: &[(String, u32)]) -> Result<Value> {
        self.run_sql_with_conds(ctx, sql, refs, &[]).await
    }

    async fn run_sql_with_conds(
        &self,
        ctx: &Ctx,
        sql: &str,
        refs: &[(String, u32)],
        req_conds: &[(Check, metrics::Accept)],
    ) -> Result<Value> {
        let s = sql.trim().trim_end_matches(';').trim();
        let low = s.to_lowercase();
        if !(low.starts_with("select") || low.starts_with("with")) || s.contains(';') {
            bail!("只允许单条只读查询（SELECT / WITH）");
        }
        let tables: Vec<String> = sqlscan::tables(s, &self.cat).into_iter().collect();
        self.allowed(ctx, &tables.iter().map(String::as_str).collect::<Vec<_>>())?;
        if !refs.is_empty() && self.cfg.metric_maint != Maint::Off {
            if let Some(rej) = self.check_metric_refs(ctx, refs).await? {
                self.log(ctx, format!("拦下 SQL：{}", rej["reason"].as_str().unwrap_or("")));
                self.note_rejection(ctx, s, refs, &rej);
                return Ok(rej);
            }
        }
        if self.cfg.validate_sql {
            if let Some(rej) = self.review_sql(ctx, s, &tables).await? {
                inc(&self.stats.rejections);
                self.log(ctx, format!("拦下 SQL：{}", rej["reason"].as_str().unwrap_or("")));
                self.note_rejection(ctx, s, refs, &rej);
                return Ok(rej);
            }
        }
        if self.cfg.snapshot_exec && !refs.is_empty() && self.cfg.metric_maint != Maint::Off {
            let deps = self.deps_for(&tables).await?;
            let mut out = self.run_bound_with(ctx, s, refs, req_conds).await?;
            if out.get("rejected").is_some() {
                self.log(ctx, format!("拦下 SQL：{}", out["reason"].as_str().unwrap_or("")));
                self.note_rejection(ctx, s, refs, &out);
            } else if let Some(r) = self.note_call(ctx, s, refs, &out["result"], "snapshot", deps) {
                out["ref"] = json!(r);
            }
            return Ok(out);
        }
        if !req_conds.is_empty() && matches!(self.cfg.metric_maint, Maint::Condition | Maint::Definition) {
            for (c, accept) in req_conds {
                let (o, _) = self.cond_outcome(ctx, c, false).await?;
                if !accept.ok(&o) {
                    let reason = format!("请求范围或接入条件不成立：{}（{}）", c.describe(), outcome_text(c, &o));
                    let rej =
                        json!({"status": "rejected", "rejected": true, "reason": reason, "metric": refs.first().map(|r| r.0.clone())});
                    self.log(ctx, format!("拦下 SQL：{reason}"));
                    self.note_rejection(ctx, s, refs, &rej);
                    return Ok(rej);
                }
            }
        }
        if self.cfg.exec_pause_ms > 0 && !refs.is_empty() {
            tokio::time::sleep(Duration::from_millis(self.cfg.exec_pause_ms)).await;
        }
        let norm = sqlscan::normalize(s);
        let key = format!("result:{norm}");
        let mut reused = None;
        if self.cfg.result_cache {
            if let Lookup::Hit(e) = self.lookup(ctx, &key).await? {
                if let Content::Result(v) = e.content {
                    self.log(ctx, "复用相同查询的结果");
                    reused = Some((v, e.deps));
                }
            }
        }
        let (v, source, deps) = match reused {
            Some((v, deps)) => (v, "reused", deps),
            None => {
                let deps = self.deps_for(&tables).await?;
                let max_rows = self.cfg.max_rows;
                let (v, merged) = self
                    .flight_v
                    .run(self.cfg.singleflight, &self.fk(ctx, &format!("sql:{norm}@{}", ver_sig(&deps))), || async {
                        Ok(self.db.query(QKind::Exec, s).await?.to_json(max_rows))
                    })
                    .await?;
                if self.cfg.result_cache {
                    self.store.put(&self.fk(ctx, &key), self.new_entry(ctx, &key, Content::Result(v.clone()), deps.clone(), vec![]));
                }
                (v, if merged { "merged" } else { "executed" }, deps)
            }
        };
        let mut out = json!({"result": v, "source": source});
        if let Some(r) = self.note_call(ctx, s, refs, &v, source, deps) {
            out["ref"] = json!(r);
        }
        Ok(out)
    }

    /// 执行前审查：关联写法是否已被证伪 / 验证不通过；用到的表是否需要粒度过滤。
    async fn review_sql(&self, ctx: &Ctx, sql: &str, tables: &[String]) -> Result<Option<Value>> {
        let mut scoped = None;
        for j in sqlscan::joins(sql, &self.cat) {
            let (r, _) = self.verdict(ctx, &j.left, &j.right, &j.on).await?;
            if let Err(bad) = r {
                // A base-table key counterexample is not a counterexample for an
                // already filtered/aggregated query input. Prove that exact input
                // without changing the stored base-table verdict.
                if bad.reason.contains("唯一") {
                    if scoped.is_none() {
                        // The query may use a column added after this Middle was
                        // initialized (for example a new source-system marker).
                        let current = Catalog::load(&self.db).await?;
                        scoped = Some(sqlscope::Analysis::new(sql, &current));
                    }
                    if self.scoped_join_is_unique(ctx, scoped.as_ref().unwrap(), &j).await? {
                        continue;
                    }
                }
                let sugg = self.join_path(ctx, &j.left, &j.right).await?;
                return Ok(Some(json!({
                    "rejected": true,
                    "reason": format!("关联 {}⋈{} 按 {} 不可靠：{}", j.left, j.right, fmt_on(&j.on), bad.reason),
                    "fanout": bad.fanout,
                    "suggestion": sugg["paths"],
                })));
            }
        }
        for t in tables {
            let key = format!("grain:{t}");
            if self.store.get(&self.fk(ctx, &key)).is_none() {
                continue;
            }
            if let Lookup::Hit(e) = self.lookup(ctx, &key).await? {
                if let Content::Profile(g) = e.content {
                    let f = g["filter"].as_str().unwrap_or_default();
                    let key: Vec<String> = serde_json::from_value(g["key"].clone()).unwrap_or_default();
                    if !sqlscan::contains_filter(sql, f) && !sqlscan::per_key(sql, &key) {
                        return Ok(Some(json!({
                            "rejected": true,
                            "reason": format!("表 {t} 现在每个键有多行（状态流水）；统计前需要加过滤 {f}，否则会重复计算"),
                            "required_filter": {"table": t, "filter": f},
                        })));
                    }
                }
            }
        }
        Ok(None)
    }

    async fn scoped_join_is_unique(&self, ctx: &Ctx, scoped: &sqlscope::Analysis, join: &sqlscan::JoinUse) -> Result<bool> {
        let Some(probes) = scoped.probes_for(join) else { return Ok(false) };
        for sql in &probes {
            let result = match self.vquery(QKind::Check, sql).await {
                Ok(result) => result,
                Err(error) => {
                    self.log(ctx, format!("查询内粒度证明未通过：{error:#}"));
                    return Ok(false);
                }
            };
            match (result.i64(0, 0), result.i64(0, 1)) {
                (Some(rows), Some(keys)) if rows == keys => (),
                _ => return Ok(false),
            }
        }
        self.log(ctx, format!("查询内关联证明通过：{}⋈{}（{} 次唯一性检查；不修改原表关联证据）", join.left, join.right, probes.len()));
        Ok(true)
    }

    // ───────────────────────── 工具调度（HTTP 与 LLM 共用） ─────────────────────────

    pub async fn call_tool(&self, ctx: &Ctx, name: &str, args: &Value) -> Result<Value> {
        let s = |k: &str| args.get(k).and_then(Value::as_str).ok_or_else(|| anyhow!("缺少参数 {k}"));
        let mut v = match name {
            "list_tables" => self.list_tables(ctx),
            "describe_table" => self.describe_table(ctx, s("table")?).await?,
            "join_path" => self.join_path(ctx, s("table_a")?, s("table_b")?).await?,
            "check_join" => {
                let on: On = serde_json::from_value(args.get("on").cloned().unwrap_or_default())
                    .map_err(|_| anyhow!("参数 on 应为 [[左列, 右列], ...]"))?;
                self.check_join(ctx, s("left")?, s("right")?, &on).await?
            }
            "run_sql" => self.run_sql_with(ctx, s("sql")?, &metric_refs(args)?).await?,
            "run_metric" => {
                let refs = metric_refs(&json!({"metrics":[{"key":s("key")?,"revision":args["revision"]}]}))?;
                // 维度问法按整年提问时常给 year 而不给 period：按全年期间处理
                let mut ask_v = args["ask"].clone();
                if matches!(ask_v["kind"].as_str(), Some("slice" | "slice_diff" | "rank_by")) && ask_v.get("period").is_none() {
                    if let Some(y) = ask_v.get("year").and_then(Value::as_i64) {
                        ask_v["period"] = json!({"year": y, "m1": 1, "m2": 12});
                    }
                }
                let ask: crate::metric::Ask = serde_json::from_value(ask_v)?;
                Box::pin(self.run_metric(ctx, &refs[0].0, refs[0].1, &ask)).await?
            }
            "find_trajectory" if self.cfg.traj_memory => self.find_trajectory(ctx, s("query")?),
            "find_metric" => {
                let tables: Vec<String> = args
                    .get("tables")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
                    .unwrap_or_default();
                self.find_metric(ctx, s("query")?, &tables).await?
            }
            "find_features" if self.cfg.feature_memory => {
                let query = args.get("query").and_then(Value::as_str).unwrap_or_default();
                self.find_features(ctx, s("entity")?, query, args.get("seed_key").and_then(Value::as_str)).await?
            }
            "compose_features" if self.cfg.feature_memory => {
                let keys: Vec<String> = args
                    .get("keys")
                    .and_then(Value::as_array)
                    .map(|a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
                    .unwrap_or_default();
                self.compose_feature_sql(ctx, &keys, s("seed_key")?).await?
            }
            "find_program" if self.cfg.feature_memory => self.find_program(ctx, s("task")?).await?,
            _ => bail!("未知工具：{name}"),
        };
        let notes = self.take_notices(&ctx.agent);
        if !notes.is_empty() {
            v["notices"] = json!(notes);
        }
        Ok(v)
    }
}

/// 轨迹记忆基线的检索工具。
pub fn trajectory_tool_spec() -> ToolSpec {
    ToolSpec {
        name: "find_trajectory",
        description: "检索以往相似问题的成功解题过程：题面、参与答案的 SQL 与算式。按题面或指标名称的相似度返回最多 3 条。",
        schema: json!({"type": "object", "properties": {
            "query": {"type": "string", "description": "题面或指标名称，如“门店营业额”"}
        }, "required": ["query"]}),
    }
}

/// 工具说明（JSON Schema），供 LLM 与 HTTP 客户端使用。
#[derive(Clone, Debug, Serialize)]
pub struct ToolSpec {
    pub name: &'static str,
    pub description: &'static str,
    pub schema: Value,
}

/// 本实例能分派的全部工具，供 HTTP 工具清单使用：基础工具、关联工具、find_metric 与带 metrics 声明的 run_sql；
/// 开了轨迹记忆时再加 find_trajectory。
pub fn served_tool_specs(cfg: &MiddleConfig) -> Vec<ToolSpec> {
    let mut v = tool_specs_with(true, true);
    if cfg.traj_memory {
        v.push(trajectory_tool_spec());
    }
    if cfg.feature_memory {
        v.extend(features::feature_tool_specs());
    }
    v
}

/// `metric_tools`：加上 find_metric，并让 run_sql 接受 metrics 引用。
pub fn tool_specs_with(middle_tools: bool, metric_tools: bool) -> Vec<ToolSpec> {
    let mut v = vec![
        ToolSpec {
            name: "list_tables",
            description: "列出可访问的表（估计行数、列数、注释）。",
            schema: json!({"type": "object", "properties": {}}),
        },
        ToolSpec {
            name: "describe_table",
            description: "查看一张表：列名、类型、注释、空值比例、不同值个数估计、低基数列的常见取值、3 行样例。",
            schema: json!({"type": "object", "properties": {"table": {"type": "string"}}, "required": ["table"]}),
        },
        ToolSpec {
            name: "run_sql",
            description: "执行一条只读 SQL（PostgreSQL 方言），返回最多 50 行。",
            schema: json!({"type": "object", "properties": {"sql": {"type": "string"}}, "required": ["sql"]}),
        },
    ];
    if middle_tools {
        v.push(ToolSpec {
            name: "join_path",
            description: "询问两张表应该怎样关联：返回验证过的关联列、基数（1:1 / N:1）、需要的行过滤、关联不上的比例，以及已被证伪的写法。",
            schema: json!({"type": "object", "properties": {"table_a": {"type": "string"}, "table_b": {"type": "string"}}, "required": ["table_a", "table_b"]}),
        });
        v.push(ToolSpec {
            name: "check_join",
            description: "验证一个具体的关联写法（left 为多侧、right 为一侧），on 形如 [[\"left_col\", \"right_col\"], ...]。",
            schema: json!({"type": "object", "properties": {
                "left": {"type": "string"}, "right": {"type": "string"},
                "on": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}}
            }, "required": ["left", "right", "on"]}),
        });
    }
    if metric_tools {
        if let Some(run) = v.iter_mut().find(|t| t.name == "run_sql") {
            run.schema["properties"]["metrics"] = json!({
                "type": "array",
                "description": "本条 SQL 依据的指标经验（find_metric 返回的 key 与 revision），执行前会核对是否仍然有效",
                "items": {"type": "object", "properties": {"key": {"type": "string"}, "revision": {"type": "integer"}}, "required": ["key", "revision"]}
            });
        }
        v.push(ToolSpec {
            name: "find_metric",
            description: "查询中间层已验证的业务指标口径：定义、事实表、聚合表达式、时间角色、必需的关联与过滤、注意事项和示例 SQL。按指标名称或别名匹配，可用 tables 限定涉及的表。",
            schema: json!({"type": "object", "properties": {
                "query": {"type": "string", "description": "指标名称，如“门店营业额”"},
                "tables": {"type": "array", "items": {"type": "string"}}
            }, "required": ["query"]}),
        });
        let period = json!({"type":"object","properties":{
            "year":{"type":"integer","minimum":1,"maximum":9999},
            "m1":{"type":"integer","minimum":1,"maximum":12},
            "m2":{"type":"integer","minimum":1,"maximum":12}},"required":["year","m1","m2"]});
        v.push(ToolSpec {
            name:"run_metric",
            description:"执行 find_metric 返回的可用口径。服务端按结构化定义生成 SQL，保留业务粒度、度量、口径过滤与时间归属，并核对修订和当前数据条件。返回 ref，可直接用于 final_answer。ask: single 使用 period；diff 使用 a 和 b（前者减后者）；rank_month、peak_rise、above_mean 使用 year；\
                         按维度属性提问时：slice 使用 period、attr（维度属性，写成 表.列）与 value，只算该属性等于 value 的部分；slice_diff 另加 other，返回 value 的结果减 other 的结果；rank_by 使用 period 与 attr，返回取值最高的属性值（不计属性为空的行，并列取最小者）。\
                         属性所在的表不在口径中时，服务端从事实表沿已验证的多对一关联接入（不放大事实行），找不到这样的关联时拒绝并说明原因。",
            schema:json!({"type":"object","properties":{
                "key":{"type":"string"},"revision":{"type":"integer","minimum":0},
                "ask":{"type":"object","properties":{
                    "kind":{"type":"string","enum":["single","diff","rank_month","peak_rise","above_mean","slice","slice_diff","rank_by"]},
                    "period":period.clone(),"a":period.clone(),"b":period,"year":{"type":"integer","minimum":1,"maximum":9999},
                    "attr":{"type":"string","description":"维度属性，写成 表.列，如 item.i_category"},
                    "value":{"type":"string"},"other":{"type":"string"}},
                    "required":["kind"]}},"required":["key","revision","ask"]}),
        });
    }
    v
}

#[cfg(test)]
mod traj_tests {
    use super::bigram_containment;

    #[test]
    fn containment_prefers_same_metric_questions() {
        let q = "门店营业额";
        let a = "2001 年 3 月的门店营业额是多少？保留两位小数。";
        let b = "2001 年 3 月的目录渠道营业额是多少？保留两位小数。";
        assert!(bigram_containment(q, a) > bigram_containment(q, b));
        assert_eq!(bigram_containment(q, a), 1.0);
        assert_eq!(bigram_containment("", a), 0.0);
    }
}
