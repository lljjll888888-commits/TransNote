//! AI 分析（P6-b 章节 / P6-c 术语表 / P6-d 摘要）。
//!
//! 设计原则
//! --------
//! 1. **只走 OpenAI 兼容的 `/chat/completions`**。
//!    DeepSeek、OpenRouter、Moonshot、本地 vLLM/Ollama 全都兼容这个形状，
//!    所以换供应商只需要改「base url + 模型名」两项设置，不用改代码。
//! 2. **只做转写稿的"二次加工"**：转写本身永远本地。
//!    没配 key / 开关没开时，这里直接返回可读的错误，不影响任何本地功能。
//! 3. **强制 JSON 输出并做容错解析**：模型偶尔会包一层 ```json 代码块，
//!    或者在前后加解释文字。解析失败必须给出可诊断的信息，而不是静默返回空。
//! 4. **每条结论都要能回到原文**：章节带 start_ms，术语带时间点，
//!    这样界面上才能点击跳转（防幻觉的关键 —— 用户能自己核对）。
//!
//! 关于幻觉：模型可能编出课上没说的内容。所以这里的产物**全部是可回溯的位置信息**，
//! 界面必须允许点回原句。这也是提示词里反复强调"只能用给定内容"的原因。

use serde::{Deserialize, Serialize};

use crate::settings::AiConfig;

/// 一次分析的产物类型
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnalysisKind {
    Chapters,
    Glossary,
    Summary,
    /// 精讲：步骤/流程 + 对照表 + 重点框（用户 2026-09 要求补的两种呈现）
    Structure,
    /// 答疑：只针对用户自己标记的段落（输入不是整篇稿子，见 QaResult）
    Qa,
    /// 知识点清单（独立视图；也可由前端从已有分析汇总，不必调 API）
    Concepts,
}

impl AnalysisKind {
    pub fn as_str(self) -> &'static str {
        match self {
            AnalysisKind::Chapters => "chapters",
            AnalysisKind::Glossary => "glossary",
            AnalysisKind::Summary => "summary",
            AnalysisKind::Structure => "structure",
            AnalysisKind::Qa => "qa",
            AnalysisKind::Concepts => "concepts",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "chapters" => Some(AnalysisKind::Chapters),
            "glossary" => Some(AnalysisKind::Glossary),
            "summary" => Some(AnalysisKind::Summary),
            "structure" => Some(AnalysisKind::Structure),
            "qa" => Some(AnalysisKind::Qa),
            "concepts" => Some(AnalysisKind::Concepts),
            _ => None,
        }
    }

    /// 这一类的输入是**用户标记的段落**而不是整篇稿子吗？
    ///
    /// 答疑必须靠它：没有标记就没得可讲，也不能把整篇稿子发出去（那是白花钱）。
    pub fn uses_marks(self) -> bool {
        matches!(self, AnalysisKind::Qa)
    }
}

/// 转写稿里的一段（喂给模型的输入单位）
#[derive(Debug, Clone)]
pub struct Cue {
    pub index: usize,
    pub start_ms: u64,
    pub end_ms: u64,
    pub text: String,
}

/// 章节
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Chapter {
    /// 毫秒
    pub start_ms: u64,
    pub title: String,
    /// 可选的一句话说明
    #[serde(default)]
    pub note: Option<String>,
}

/// 术语条目
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Term {
    /// 意大利语（或英语）原词
    pub term: String,
    /// 中文
    pub zh: String,
    /// 首次出现的时间点（毫秒）
    #[serde(default)]
    pub start_ms: Option<u64>,
    /// 可选：课上给的解释
    #[serde(default)]
    pub note: Option<String>,
}

/// 摘要要点
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SummaryPoint {
    pub text: String,
    /// 支撑这条要点的原文时间点
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

// ---------------------------------------------------------------------------
// 精讲（步骤/流程 + 对照表 + 重点框）—— 用户 2026-09 要求补的两种呈现
//
// 为什么单独一个产物：摘要那种"段落式要点"表达不了两类课堂内容 ——
//   1. **流程/推导**：先做什么、再做什么（实验步骤、算法、推导链）
//   2. **对照**：两个概念/两种态度/两个方案的差别（表格最省事）
// 这两种在界面里是"步骤序列"和"对照表"，
// 也是本项目 P6 模板里唯一还没落地的两项。
// ---------------------------------------------------------------------------

/// 一步（流程里的一个环节）
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Step {
    pub text: String,
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 一组流程/步骤（一节课可能有多条：实验流程、推导流程……）
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct StepFlow {
    pub title: String,
    #[serde(default)]
    pub steps: Vec<Step>,
}

/// 对照表里的一行：某个维度下，左边是什么、右边是什么
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CompareRow {
    /// 对比的维度（没有就空）
    #[serde(default)]
    pub aspect: String,
    pub left: String,
    pub right: String,
}

/// 一张对照表
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Comparison {
    pub title: String,
    /// 左右两栏的表头（例如「初始反应」/「后来的态度」）
    pub left_title: String,
    pub right_title: String,
    #[serde(default)]
    pub rows: Vec<CompareRow>,
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

// ---------------------------------------------------------------------------
// 精讲 v2：一份「讲义」（用户 2026-10-15）
//
// 用户原话："这个精讲基本就没有讲，全是步骤……你看看人家做的精讲：标题、介绍、讲解、区分概念、
// 时间节点，最后才是一整节课的步骤和介绍。……不同科目逻辑不一样，但主体差不多，
// 要让 AI 自己分析然后决定和设计该如何讲。"
//
// 所以 v2 不再是固定的"流程 + 对照 + 重点"三格，而是：
//   标题 / 副标题 / 导读 → 若干节（每节 = 小标题 + 由 AI 按学科挑选的内容块）
//   → 核心概念卡 → 思考题 → 回顾要点。
// 内容块是一个小词汇表（讲解段落 / 提示框 / 带解释的步骤 / 表格 / 时间线 / 概念卡 / 列表 / 公式），
// 历史课多用时间线和对照，理工课多用步骤和公式 —— 由模型按这节课的讲法自己决定。
//
// 旧版（flows / comparisons / highlights）的字段保留：库里已有的旧精讲照常能读、能导出；
// 新生成的只写 v2 字段（空的字段不落库，两种形状互不干扰）。
// ---------------------------------------------------------------------------

/// 内容块里的一条（不同块用到的字段不同，见 `LessonBlock`）
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct BlockItem {
    /// 时间线：时间节点（「1054 年」「11 世纪」，只写稿子里有的）
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub time: String,
    /// 步骤 / 时间线：小标题；概念卡：术语
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub title: String,
    /// 步骤 / 时间线：解释；概念卡：定义；列表：这一条
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub text: String,
    /// 概念卡：例子
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub example: String,
}

/// 一节里的一个内容块。`kind`（JSON 里叫 type）取值：
/// para 讲解段落 / callout 提示框 / steps 带解释的步骤 / table 表格 / timeline 时间线 /
/// concepts 概念卡 / list 列表 / formula 公式或函数
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct LessonBlock {
    #[serde(rename = "type")]
    pub kind: String,
    /// 提示框的语气：key 核心结论 / warn 易错注意 / tip 方法提示 / example 类比例子
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub tone: String,
    /// 提示框标题 / 表格标题 / 公式名称
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub label: String,
    /// 段落正文 / 提示框正文 / 公式本身
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub text: String,
    /// 公式的说明 / 表格下的注
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub note: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub items: Vec<BlockItem>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub headers: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub rows: Vec<Vec<String>>,
}

/// 讲义的一节
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct LessonSection {
    pub heading: String,
    #[serde(default)]
    pub blocks: Vec<LessonBlock>,
    /// 这一节内容在稿子里的出处（防编造的锚；界面不显示，见前端 SHOW_REFS）
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 核心概念卡
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ConceptCard {
    pub term: String,
    #[serde(default)]
    pub def: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub example: String,
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 思考题：问题 + 思路提示 + 参考答案（界面默认折叠，点开才看）
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct ThinkQuestion {
    pub q: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub hint: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub answer: String,
}

/// 回顾要点：短标题 + 一两句说明
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct RecapPoint {
    pub title: String,
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 精讲结果（v2 讲义；v1 字段只为读旧数据保留）
#[derive(Debug, Clone, Default, Serialize, Deserialize)]
pub struct StructureResult {
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub title: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub subtitle: String,
    /// 导读：这节课解决什么问题、按什么顺序读
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub intro: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub sections: Vec<LessonSection>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub key_concepts: Vec<ConceptCard>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub questions: Vec<ThinkQuestion>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub recap: Vec<RecapPoint>,

    // ---- v1（2026-09 的"流程 + 对照 + 重点"）：只为读旧数据 ----
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub flows: Vec<StepFlow>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub comparisons: Vec<Comparison>,
    /// 重点框：关键结论/易错点（不是"老师强调"，那个在摘要里）
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub highlights: Vec<SummaryPoint>,
}

impl StructureResult {
    /// 这类内容里什么都没整理出来（不是失败，见 parse_structure）
    pub fn is_empty(&self) -> bool {
        self.sections.is_empty()
            && self.key_concepts.is_empty()
            && self.recap.is_empty()
            && self.flows.is_empty()
            && self.comparisons.is_empty()
            && self.highlights.is_empty()
    }
}

/// 摘要结果
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SummaryResult {
    /// 总体概述
    #[serde(default)]
    pub overview: String,
    #[serde(default)]
    pub points: Vec<SummaryPoint>,
    /// 老师强调 / 可能考到的
    #[serde(default)]
    pub emphasis: Vec<SummaryPoint>,
}

// ---------------------------------------------------------------------------
// 答疑：针对用户自己标记的段落逐条解释（用户 2026-09 要求）
//
// 与其它四类产物最大的不同：**输入是用户挑出来的**，不是整篇稿子。
// 所以它只发"标记段 + 前后各一段上下文"，比整篇分析便宜得多，
// 而且缓存键里必须带**标记指纹**（标记变了就要重算，见 analysis_flow.rs）。
// ---------------------------------------------------------------------------

/// 一条答疑：用户标的那句 + 解释
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct QaItem {
    /// 用户标记的那句（原文，用于对齐显示）
    pub point: String,
    /// 讲解：这句话是什么意思、涉及什么概念
    pub explain: String,
    /// 关联时间点（可点回原文）
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 答疑结果
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct QaResult {
    #[serde(default)]
    pub items: Vec<QaItem>,
    /// 复习建议（这些标记集中暴露了什么薄弱环节、先补什么）
    #[serde(default)]
    pub advice: String,
}

// ---------------------------------------------------------------------------
// 知识点清单：把一节课的"要掌握的点"单独列出来（用户 2026-09 要求独立视图）
//
// 两种来源：① 从已有四类分析**汇总**（前端做，零 API 花费）；
//          ② 这一份 AI 生成的版本（更全、带等级分类）。
// ---------------------------------------------------------------------------

/// 一个知识点
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Concept {
    /// 知识点名称（尽量用课堂里的原词）
    pub name: String,
    /// 一句话说明（为什么重要 / 怎么用）
    #[serde(default)]
    pub note: String,
    /// 等级：基础 / 重点 / 易错（模型给，给不出就空）
    #[serde(default)]
    pub level: String,
    #[serde(default)]
    pub refs_ms: Vec<u64>,
}

/// 知识点清单结果
#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ConceptsResult {
    #[serde(default)]
    pub items: Vec<Concept>,
}

// ---------------------------------------------------------------------------
// 转写稿 → 文本
// ---------------------------------------------------------------------------

fn fmt_ms(ms: u64) -> String {
    let total = ms / 1000;
    let h = total / 3600;
    let m = (total % 3600) / 60;
    let s = total % 60;
    if h > 0 {
        format!("{h}:{m:02}:{s:02}")
    } else {
        format!("{m:02}:{s:02}")
    }
}

/// 把转写稿渲染成带时间戳的纯文本（模型的唯一事实来源）
pub fn render_cues(cues: &[Cue]) -> String {
    let mut out = String::new();
    for c in cues {
        out.push_str(&format!("[{}] {}\n", fmt_ms(c.start_ms), c.text.trim()));
    }
    out
}

/// 长文本分块（按累计字符数切，尽量在段边界切）
///
/// 为什么要分块：一节 2 小时的课大约 3–5 万 token，硬塞进模型会触发
/// "中间遗忘"（lost in the middle），摘要质量会崩。
pub fn chunk_cues(cues: &[Cue], max_chars: usize) -> Vec<Vec<Cue>> {
    let mut out: Vec<Vec<Cue>> = Vec::new();
    let mut cur: Vec<Cue> = Vec::new();
    let mut cur_len = 0usize;
    for c in cues {
        let len = c.text.chars().count() + 12; // 时间戳前缀的余量
        if cur_len + len > max_chars && !cur.is_empty() {
            out.push(std::mem::take(&mut cur));
            cur_len = 0;
        }
        cur.push(c.clone());
        cur_len += len;
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

// ---------------------------------------------------------------------------
// HTTP
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// 思考档位与输出上限（用户 2026-09：档位做成设置项，让用户自己选）
// ---------------------------------------------------------------------------

/// 一次调用的输出侧参数。
///
/// 为什么把 `kind` 带进来：思考档位的 `auto` 是**按分类**路由的
/// （见 `resolve_effort`），所以"这次调用属于哪一类"必须传到发请求的地方。
#[derive(Debug, Clone, Copy)]
pub struct ChatOpts {
    pub kind: AnalysisKind,
    /// 关掉思考（不管设置里是哪一档）。只给**纯改写 / 翻译**类调用用（原文版改写）。
    pub no_think: bool,
}

impl ChatOpts {
    pub fn new(kind: AnalysisKind) -> Self {
        Self { kind, no_think: false }
    }

    /// 原文版改写：把目标语言版逐条改写成原文 —— 纯翻译活，用不着思考。
    ///
    /// 用户 2026-10-15 真机日志：思考档位 low 时，把 10 个章节标题改写成意大利语也输出了 5000+ token，
    /// 摘要原文版 5700+ token —— 几乎全是思考过程，结果本身只有几百字。输出单价远高于命中缓存的输入，
    /// 这类"白想"是一次生成里最大的浪费之一。
    pub fn rewrite(kind: AnalysisKind) -> Self {
        Self { kind, no_think: true }
    }
}

// ---------------------------------------------------------------------------
// 关于 max_tokens：**曾经加过，2026-09 已经撤掉**（留下这段记录，避免有人再犯）
//
// 当时的想法：按分类给 4000/8000 作为"失控兜底"。结果真机上出现
// 「模型没有返回可解析的 JSON」，而原始输出是**中途断掉的 JSON** ——
// 与"输出被截断"的特征一致，且出问题的正好是输出最长的两类（术语表/精讲）。
//
// 撤掉的原因不是"这个参数不好"，而是**官方文档没有说明思考模式下它是否把
// 思维链也算进去**（输出上限写的是 384K，思维链本身就可能几万 token）。
// 语义不明时给一个 8000，等于拿用户的成功率去赌。
//
// 所以：输出侧的成本控制**只交给思考档位**（语义明确、且由用户在设置页自己选），
// 输出上限不再由我们设置。若将来要恢复，请先确认语义并给一个足够大的值，
// 同时保留 `finish_reason=length` 的显式报错（见 `chat`）。
// ---------------------------------------------------------------------------


/// 思考档位的解析结果：**发哪些思考参数**。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct EffortPlan {
    /// `reasoning_effort` 的值（low / high / max）；None = 不发这个参数
    pub reasoning_effort: Option<&'static str>,
    /// 是否显式关闭思考（发 `thinking:{type:disabled}`）
    pub disable_thinking: bool,
}

impl EffortPlan {
    /// 用什么字符串进日志 / 进缓存键（必须是"解析后"的值，
    /// 否则把设置从 auto 改成 low 会导致明明结果一样却被判定成输入变了）
    pub fn tag(&self) -> String {
        match (self.reasoning_effort, self.disable_thinking) {
            (_, true) => "off".to_string(),
            (Some(e), _) => e.to_string(),
            (None, _) => "server-default".to_string(),
        }
    }
}

/// 把「设置里的档位 + 本次调用属于哪一类」解析成"发什么参数"。
///
/// `auto` 的路由依据（全部来自本文件那张实测表，不是我拍脑袋）：
///   * 章节：实测 low 与 high **完全同级**（都是 12 条、时间戳覆盖 00:03→17:15 ✓），
///     而关闭思考会退化成 9 条且全挤在前 3 分钟 —— 所以 low 安全、off 不安全；
///   * 术语：实测 low 39 条 vs high 40 条 —— 差 1 条，属于噪声；
///   * 摘要 / 精讲：**没有实测数据**，所以 auto 下不降级（保持标准档）。
///     等缓存命中率与成本日志跑起来之后，用户可以自己切到 `low` 观察质量。
///   * 对话：同上，保持标准档。
///
/// 思考档位的**实测依据**（改默认值之前必须重跑这张表）。
///
/// 2026-09 用户在同一份意大利语长课（总长 19:37）上跑的对照实验：
///
/// | 配置      | 章节  | 时间戳覆盖     | 术语  |
/// |-----------|-------|----------------|-------|
/// | 关闭思考  | 9 条  | 00:03→03:10 ✗ | 14 条 |
/// | 思考·low  | 12 条 | 00:03→17:15 ✓ | 39 条 |
/// | 思考·high | 12 条 | 00:03→17:39 ✓ | 40 条 |
///
/// 结论：**关闭思考会让"可跳转目录"变成错目录**（章节全挤在前 3 分钟），
/// 所以 `off` 只能是用户主动选的档位、绝不能当默认；而 `low` 与 `high`
/// 同级，说明"降档省钱"在章节/术语这两类上是安全的。
/// `reasoning_effort` 的合法值官方文档写的是 low / high / max（默认 high）；
/// 这里不做 "medium→high" 之类的映射，用户选什么就发什么。
///
/// **2026-10-15 第二张实测表**（deepseek-flash，用户库里 4 节课，思考 low 的已有结果 vs 关闭思考新跑）：
///
/// | 课（时长）      | 章节 low → off                         | 术语 low → off | 知识点 low → off |
/// |-----------------|----------------------------------------|----------------|------------------|
/// | 19.6 分钟       | 12 条 → **1 条** ✗                     | 40 → 40        | — → 20           |
/// | 54.5 分钟       | 10 条（到 50.5 分）→ 12 条（到 43.1 分）| 27 → 24（24 条全在 low 里）| 28 → 21 |
/// | 47.2 分钟       | 7 条（到 44.7 分）→ 10 条（**只到 25.5 分**）✗ | 40 → 40 | 30 → 28  |
/// | 63.5 分钟       | 12 条 → 11 条                           | 40 → 42        | — → 30           |
///
/// 结论与用户决定（2026-10-15）：**术语表 / 知识点固定关闭思考**（数量与内容基本不变，
/// 每次输出从几千 token 降到一千左右、几秒出结果）；**章节仍然要思考**（关了又一次出现"只有 1 条""后半节没有章节"）。
pub fn resolve_effort(setting: &str, kind: AnalysisKind) -> EffortPlan {
    // 术语表 / 知识点：不管设置里选哪一档都不思考（见上面第二张表）
    if matches!(kind, AnalysisKind::Glossary | AnalysisKind::Concepts) {
        return EffortPlan { reasoning_effort: None, disable_thinking: true };
    }
    match setting {
        "off" => EffortPlan { reasoning_effort: None, disable_thinking: true },
        "low" => EffortPlan { reasoning_effort: Some("low"), disable_thinking: false },
        "high" => EffortPlan { reasoning_effort: Some("high"), disable_thinking: false },
        "max" => EffortPlan { reasoning_effort: Some("max"), disable_thinking: false },
        // auto（以及任何越界值，与设置层"回落默认"的策略保持一致）
        _ => match kind {
            AnalysisKind::Chapters => {
                EffortPlan { reasoning_effort: Some("low"), disable_thinking: false }
            }
            _ => EffortPlan { reasoning_effort: Some("high"), disable_thinking: false },
        },
    }
}

/// 这个服务商认不认思考参数（`reasoning_effort` / `thinking`）。
///
/// 为什么要判：这两个参数不是所有 OpenAI 兼容网关都实现 —— 有的直接把
/// 未知字段当 400 拒掉。用户随时可能在设置里换成自建网关，所以只对确定
/// 支持的服务商发；判不出来就**一个都不发**（退回"服务商默认行为"），
/// 宁可少省钱，也不能让用户换个地址就整个功能 400。
pub fn supports_thinking_params(cfg: &AiConfig) -> bool {
    let base = cfg.base_url.to_lowercase();
    let model = cfg.model.to_lowercase();
    base.contains("deepseek") || model.starts_with("deepseek")
}

#[derive(Debug, Deserialize)]
struct ChatChoice {
    message: ChatMessageResp,
    /// `stop` / `length`…（`length` = 被 max_tokens 截断，要报警，见 `warn_if_truncated`）
    #[serde(default)]
    finish_reason: Option<String>,
}

#[derive(Debug, Deserialize)]
struct ChatMessageResp {
    #[serde(default)]
    content: String,
}

#[derive(Debug, Default, Deserialize)]
struct Usage {
    #[serde(default)]
    prompt_tokens: u64,
    #[serde(default)]
    completion_tokens: u64,
    /// ★ DeepSeek 前缀缓存的**唯一**观测口径（官方 KV Cache 文档）。
    /// 没有这两个字段，就只能靠账单倒推"到底命中没有"。
    #[serde(default)]
    prompt_cache_hit_tokens: u64,
    #[serde(default)]
    prompt_cache_miss_tokens: u64,
}

impl Usage {
    /// 交给 `ai::note_usage`：把这一跳的用量交给全局统计（含缓存命中率）
    fn to_record(&self) -> crate::ai::UsageRec {
        crate::ai::UsageRec {
            prompt_tokens: self.prompt_tokens,
            completion_tokens: self.completion_tokens,
            cache_hit_tokens: self.prompt_cache_hit_tokens,
            cache_miss_tokens: self.prompt_cache_miss_tokens,
        }
    }
}

#[derive(Debug, Deserialize)]
struct ChatResponse {
    #[serde(default)]
    choices: Vec<ChatChoice>,
    #[serde(default)]
    error: Option<serde_json::Value>,
    #[serde(default)]
    usage: Option<Usage>,
}

/// 组装请求体。`chat()` 与 `chat_messages()` 共用，避免两处各写一份
/// （曾经就是这样：一处有 max_tokens、一处没有，成本口径永远对不上）。
fn build_body(
    cfg: &AiConfig,
    messages: &serde_json::Value,
    opts: ChatOpts,
    json_mode: bool,
) -> serde_json::Value {
    let plan = if opts.no_think {
        EffortPlan { reasoning_effort: None, disable_thinking: true }
    } else {
        resolve_effort(&cfg.thinking, opts.kind)
    };
    let mut body = serde_json::json!({
        "model": cfg.model,
        "messages": messages,
    });
    if json_mode {
        body["response_format"] = serde_json::json!({ "type": "json_object" });
    }
    // 只对认这两个参数的服务商发（自建网关可能把未知字段当 400 拒掉）
    if supports_thinking_params(cfg) {
        if plan.disable_thinking {
            body["thinking"] = serde_json::json!({ "type": "disabled" });
        } else if let Some(e) = plan.reasoning_effort {
            body["reasoning_effort"] = serde_json::json!(e);
        }
    }
    // 说明：**不再发 temperature**。官方文档写明思考模式下 temperature 无效
    // （不报错、也不生效），留着只会让人误以为它在起作用。
    eprintln!(
        "[analysis] 模型 {}｜思考档位 {} → {}（未设置输出上限）",
        cfg.model,
        cfg.thinking,
        plan.tag()
    );
    body
}

/// 把响应里的 usage 交给全局统计（含缓存命中率）。
///
/// 为什么两个调用路径都要走它：以前只有 `chat()` 记 token，
/// "录音 AI 对话"（`chat_messages`）完全不记账 —— 对话贵不贵一直是盲区。
/// 现在两条路都过这里，`ai::cost_line` 才能给出真实成本。
fn record_usage(v: &serde_json::Value) {
    let Some(u) = v.get("usage") else { return };
    let g = |k: &str| u.get(k).and_then(|x| x.as_u64()).unwrap_or(0);
    crate::ai::note_usage(crate::ai::UsageRec {
        prompt_tokens: g("prompt_tokens"),
        completion_tokens: g("completion_tokens"),
        cache_hit_tokens: g("prompt_cache_hit_tokens"),
        cache_miss_tokens: g("prompt_cache_miss_tokens"),
    });
}

/// `finish_reason=length` 说明输出被服务商的上限截断了。
///
/// ⚠️ 这里**只写日志是不够的**：调用方拿到被截断的文本会当成正常输出去解析，
/// 于是错误信息变成"没有可解析的 JSON"——把"被截断"这个真因完全掩盖掉
/// （2026-09 就是这么查了半天）。所以分析路径改成了**直接报错**（见 `chat`），
/// 这个函数只留给对话路径（它不解析 JSON，截断只影响完整性）。
fn warn_if_truncated(finish: Option<&str>, what: &str) {
    if finish == Some("length") {
        eprintln!(
            "[analysis][warn] {what} 的输出被截断（finish_reason=length）：结果可能不完整。"
        );
    }
}

/// 「录音 AI 对话」的调用参数。
///
/// 为什么借用 `Summary` 这个 kind：`kind` 在这里唯一的用途是喂给
/// `resolve_effort` 做 `auto` 档路由，而对话和摘要一样属于"没实测过、
/// 不敢降级"的那一类 —— 借它就等于"保持标准档"，语义正好对上。
/// （另起一个 Chat 变体会牵动 db / 界面 / kind 解析一大圈，不值得。）
pub fn dialog_opts() -> ChatOpts {
    ChatOpts::new(AnalysisKind::Summary)
}

/// 多轮 / 自由文本对话（「录音 AI 对话」用）。
///
/// 为什么不复用下面的 `chat()`：那个函数写死了"单轮 + JSON 模式"，而且被 4 类分析
/// 依赖着 —— 动它风险大（§只做本功能，不改动现有逻辑）。所以这里单独实现：
///   * 消息是**完整历史**，可含图片消息（`content: [{type:text},{type:image_url}]`）；
///   * **不开 JSON 模式**：对话要自然语言，要求 JSON 会让回答被塞进 JSON 里且易被截断。
///
/// 2026-09 起它和 `chat()` 共用 `build_body`：**同一份思考档位**，
/// 并且一样把 usage（含缓存命中）记进全局统计 —— 对话以前是成本盲区。
pub fn chat_messages(
    cfg: &AiConfig,
    messages: &[serde_json::Value],
    timeout_secs: u64,
    json_mode: bool,
    opts: ChatOpts,
) -> Result<String, String> {
    let message = chat_turn(cfg, messages, None, timeout_secs, json_mode, opts)?;
    let content = message.get("content").and_then(|c| c.as_str()).unwrap_or("");
    if content.trim().is_empty() {
        return Err(format!(
            "模型返回了空回答（原始响应片段：{}）",
            truncate(&message.to_string(), 300)
        ));
    }
    Ok(content.to_string())
}

/// 发一次 chat/completions，返回 `choices[0].message` **整个对象**（可能带 `tool_calls` / `reasoning_content`）。
///
/// 2026-10-28（对话联网）从 `chat_messages` 拆出来：工具调用要拿到整条 assistant 消息原样塞回历史
/// （DeepSeek 思考模式下，同一轮里的 `reasoning_content` 也要跟着传回去），只取 content 不够。
/// `tools` = `Some((工具定义, tool_choice))` 时带上 `tools` / `tool_choice`；`None` 时请求体与原来逐字一致。
pub fn chat_turn(
    cfg: &AiConfig,
    messages: &[serde_json::Value],
    tools: Option<(&serde_json::Value, &str)>,
    timeout_secs: u64,
    json_mode: bool,
    opts: ChatOpts,
) -> Result<serde_json::Value, String> {
    let url = format!("{}/chat/completions", cfg.base_url);
    let mut body = build_body(cfg, &serde_json::json!(messages), opts, json_mode);
    if let Some((specs, choice)) = tools {
        body["tools"] = specs.clone();
        body["tool_choice"] = serde_json::json!(choice);
    }

    let resp = ureq::post(&url)
        .set("Content-Type", "application/json")
        .set("Authorization", &format!("Bearer {}", cfg.api_key))
        .timeout(std::time::Duration::from_secs(timeout_secs))
        .send_json(body);

    let text = match resp {
        Ok(r) => r.into_string().map_err(|e| format!("读取响应失败：{e}"))?,
        Err(ureq::Error::Status(code, r)) => {
            let detail = r.into_string().unwrap_or_default();
            let brief = extract_api_error(&detail);
            return Err(format!(
                "API 返回 {code}：{brief}\n（检查设置页的 API Key / 模型名 / base url；\
                 刚上传过图片的话，也可能是该模型不支持图片输入。原始响应片段：{}）",
                truncate(&detail, 300)
            ));
        }
        Err(e) => return Err(format!("请求失败：{e}")),
    };

    let v: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("响应不是合法 JSON：{e}"))?;
    if let Some(err) = v.get("error") {
        if !err.is_null() {
            return Err(format!("API 报错：{}", truncate(&err.to_string(), 300)));
        }
    }
    record_usage(&v);
    let choice = v
        .get("choices")
        .and_then(|c| c.as_array())
        .and_then(|a| a.first());
    warn_if_truncated(choice.and_then(|c| c.get("finish_reason")).and_then(|f| f.as_str()), "对话");
    choice
        .and_then(|c| c.get("message"))
        .cloned()
        .ok_or_else(|| format!("模型没有返回消息（原始响应片段：{}）", truncate(&text, 300)))
}

/// 调一次 chat/completions，返回模型输出的文本。
///
/// `opts` 决定**输出侧**的思考档位（按 `opts.kind` 路由）。
/// 提示词侧（system / user）仍然由调用方给 —— 顺序由调用方决定，
/// 而"顺序"正是前缀缓存能不能命中的关键（见 `build_*_with` 的注释）。
pub fn chat(
    cfg: &AiConfig,
    system: &str,
    user: &str,
    timeout_secs: u64,
    opts: ChatOpts,
) -> Result<String, String> {
    let url = format!("{}/chat/completions", cfg.base_url);
    let messages = serde_json::json!([
        { "role": "system", "content": system },
        { "role": "user", "content": user },
    ]);
    let body = build_body(cfg, &messages, opts, true);

    let resp = ureq::post(&url)
        .set("Content-Type", "application/json")
        .set("Authorization", &format!("Bearer {}", cfg.api_key))
        .timeout(std::time::Duration::from_secs(timeout_secs))
        .send_json(body);

    let text = match resp {
        Ok(r) => r.into_string().map_err(|e| format!("读取响应失败：{e}"))?,
        Err(ureq::Error::Status(code, r)) => {
            let detail = r.into_string().unwrap_or_default();
            let brief = extract_api_error(&detail);
            return Err(format!(
                "API 返回 {code}：{brief}\n（检查设置页的 API Key / 模型名 / base url。原始响应片段：{}）",
                truncate(&detail, 300)
            ));
        }
        Err(e) => {
            return Err(format!(
                "无法连接 API（{e}）。检查网络，或确认 base url 是否正确：{url}"
            ))
        }
    };

    let parsed: ChatResponse = serde_json::from_str(&text)
        .map_err(|e| format!("解析 API 响应失败：{e}\n原始片段：{}", truncate(&text, 300)))?;

    if let Some(err) = parsed.error {
        return Err(format!("API 报错：{}", truncate(&err.to_string(), 300)));
    }
    // 把 token 用量写进日志：用户看得见"这一下花了多少"，也方便发现异常
    // （例如忘了关思考模式时输出 token 会大得离谱）。
    //
    // 打印本身在 `ai::note_usage` 里（两条调用路径共用一处，见那里的注释）——
    // 这里只负责把 usage 交出去。
    if let Some(u) = &parsed.usage {
        crate::ai::note_usage(u.to_record());
    }
    // ⚠️ 被截断必须**直接报错**，不能让调用方拿着半截文本去解析 ——
    // 那样错误信息会变成"没有可解析的 JSON"，把真因（被截断）完全盖住。
    // 2026-09 的故障排查就是被这一点拖住的。
    if parsed
        .choices
        .first()
        .and_then(|c| c.finish_reason.as_deref())
        == Some("length")
    {
        return Err(
            "模型输出被截断（finish_reason=length），这一次的结果不完整、已丢弃。\
             可以：① 把「设置 → AI 分析 → 思考档位」调到更省的一档；\
             ② 缩短单次分析的内容（例如先分块）；③ 换一个输出上限更宽的服务商/模型。"
                .to_string(),
        );
    }
    let content = parsed
        .choices
        .first()
        .map(|c| c.message.content.clone())
        .unwrap_or_default();
    if content.trim().is_empty() {
        return Err(format!(
            "API 返回了空内容。原始片段：{}",
            truncate(&text, 300)
        ));
    }
    Ok(content)
}

/// 拉取服务商的模型列表（`GET {base}/models`，OpenAI 兼容）。
///
/// 为什么要它：内置的"预设清单"一定会过时（模型名几个月就换一批）。
/// 与其让用户猜模型名，不如直接问服务商要真实可用的型号。
/// 任何 OpenAI 兼容网关、Ollama、one-api 都实现了这个端点。
pub fn list_models(cfg: &AiConfig, timeout_secs: u64) -> Result<Vec<String>, String> {
    let url = format!("{}/models", cfg.base_url);
    let resp = ureq::get(&url)
        .set("Authorization", &format!("Bearer {}", cfg.api_key))
        .timeout(std::time::Duration::from_secs(timeout_secs))
        .call();

    let text = match resp {
        Ok(r) => r.into_string().map_err(|e| format!("读取响应失败：{e}"))?,
        Err(ureq::Error::Status(code, r)) => {
            let detail = r.into_string().unwrap_or_default();
            return Err(format!(
                "服务商返回 {code}：{}\n（有的服务商不提供 /models 端点，可手动填模型名）",
                extract_api_error(&detail)
            ));
        }
        Err(e) => return Err(format!("无法连接 {url}（{e}）")),
    };

    let v: serde_json::Value =
        serde_json::from_str(&text).map_err(|e| format!("解析响应失败：{e}"))?;
    let mut ids: Vec<String> = v
        .get("data")
        .and_then(|d| d.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|m| m.get("id").and_then(|i| i.as_str()).map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();
    ids.sort();
    ids.dedup();
    if ids.is_empty() {
        return Err(format!("服务商没有返回任何模型（响应片段：{}）", truncate(&text, 200)));
    }
    Ok(ids)
}

fn extract_api_error(body: &str) -> String {
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(body) {
        if let Some(m) = v
            .get("error")
            .and_then(|e| e.get("message"))
            .and_then(|m| m.as_str())
        {
            return m.to_string();
        }
    }
    truncate(body, 200)
}

fn truncate(s: &str, n: usize) -> String {
    let t: String = s.chars().take(n).collect();
    if s.chars().count() > n {
        format!("{t}…")
    } else {
        t
    }
}

// ---------------------------------------------------------------------------
// JSON 提取（模型经常包 ```json 代码块或加解释）
// ---------------------------------------------------------------------------

/// 从模型输出里抠出 JSON 值。
///
/// ⚠️ 2026-09 事故修正：这里以前是**自己实现的一套**（直接解析 → 去围栏 → 取首尾括号），
/// **没有"修补被截断输出"这一步**。而 `ai::parse_json_tolerant` 早就实现了修补
/// （去掉尾随逗号、补齐未闭合的括号/引号），却只有它自己的单测在调用 ——
/// 也就是说，项目早就写好了正确的工具，分析路径却一直在用弱的那个。
/// 症状就是这次用户遇到的：模型输出是**中途断掉的 JSON**，四个解析策略全部失败，
/// 报"没有返回可解析的 JSON"，而实际上补两个 `]` `}` 就能救回大半内容。
///
/// 现在统一走 `ai::parse_json_tolerant`；解析不了时把**模型原文落盘**再报错，
/// 这样下一次出问题不用再靠用户截图猜（原文里能直接看出是断在中间、
/// 还是带了别的东西）。
pub fn extract_json(raw: &str) -> Result<serde_json::Value, String> {
    match crate::ai::parse_json_tolerant(raw) {
        Ok(v) => Ok(v),
        Err(e) => Err(format!(
            "{e}\n原始输出共 {} 字：开头 {}｜结尾 {}｜完整原文已存到 {}",
            raw.chars().count(),
            truncate(raw.trim(), 160),
            tail_chars(raw.trim(), 160),
            dump_raw_output(raw)
        )),
    }
}

/// 取字符串结尾若干字符（诊断用：能一眼看出是断在中间还是末尾带了别的话）
fn tail_chars(s: &str, n: usize) -> String {
    let count = s.chars().count();
    if count <= n {
        return s.to_string();
    }
    let skip = count - n;
    format!("…{}", s.chars().skip(skip).collect::<String>())
}

/// 把模型原文写到 `<工作目录>\ai_raw\` 下，返回路径（拿不到路径时返回一句说明）。
///
/// 为什么值得专门做：这类失败最耗时间的不是修，而是**判断到底是哪种**——
/// 输出被截断？模型加了前言后语？编码问题？只看前 400 字永远判断不了。
/// 落盘之后，原文是"证据"而不是"猜测"。
fn dump_raw_output(raw: &str) -> String {
    let Some(paths) = crate::try_app_paths() else {
        return "（未初始化数据目录，未落盘）".to_string();
    };
    let dir = paths.work.join("ai_raw");
    if std::fs::create_dir_all(&dir).is_err() {
        return format!("（无法创建 {}）", dir.display());
    }
    let stamp = crate::record::chrono_like_now()
        .replace([':', ' '], "-")
        .replace('-', "");
    let file = dir.join(format!("parse-fail-{stamp}.txt"));
    // 同一分钟内多次失败（一键生成是并发的）：加序号，避免互相覆盖
    let mut file = file;
    let mut n = 2;
    while file.exists() {
        file = dir.join(format!("parse-fail-{stamp}-{n}.txt"));
        n += 1;
    }
    match std::fs::write(&file, raw) {
        Ok(()) => file.to_string_lossy().to_string(),
        Err(e) => format!("（写 {} 失败：{e}）", file.display()),
    }
}

// ---------------------------------------------------------------------------
// 提示词
// ---------------------------------------------------------------------------

const SYSTEM_BASE: &str = r#"你是一个课程笔记助手。用户会给你一段带时间戳的课堂转写稿（可能夹杂意大利语、英语和老师的口误）。
铁律：
1. 只使用转写稿里**确实出现过**的内容。绝对不要补充转写稿之外的背景知识，也不要推测。
2. 如果某项信息在稿子里找不到，就不要输出该项，宁可少输出也不要编造。
3. 时间戳必须来自稿子里出现的那些时间戳，不要自己发明。
4. 只输出 JSON，不要解释、不要 Markdown 代码块。
5. 转写稿是**机器听写**的，会有同音/近音错词、专有名词错拼、外语单词听错（例如
   "forza di gravita" 少了重音、"pitagora" 大小写不对、"bit" 被听成 "bite"）。
   你输出的内容要用**正确的词**：结合上下文、本学科术语、词表来纠正这些听写错误 ——
   这是被要求的，不算"编造"。但**只改词，不改意思**：不要改写句子结构、不要换说法、
   不要把数字/结论改成别的值。
6. 只有上下文**足以确定**是听写错误时才改。不确定就**保留原词**，或在 note 里写
   「疑似识别错误：<原词>」——绝不允许为了通顺而猜一个词，也绝不允许把本来正确的词改错。
7. 同一个术语在整篇输出里**必须统一**（第一次定下正确写法，后面都用它）。
   如果用户给了「课程词表」或「已确认的术语写法」，那就是**权威写法**，优先采用。
8. 你只生成分析结果；**转写稿原文不会被你的输出覆盖**，所以不要为了"修正原文"而输出整篇稿子。"#;

/// 提示词版本：**改提示词时必须 +1**，否则老缓存会被当成"输入没变"而复用（用户要求）。
/// 2026-09-20：提示词重排 —— 任务指令从 system 移到 user 末尾（前缀缓存对齐）。
/// 2026-10-03：system 加第 5–8 条**纠错铁律**（概括/精讲/章节/术语表不要照抄听写错误），
///            并新增「课程词表 / 已确认术语」附加段（`extras_block`）。
/// 2026-10-15：目标语言版的外语词后面一律括号注意思（lang_rule）。
pub const PROMPT_VERSION: &str = "2026-10-15-foreign-gloss";

/// 精讲自己的提示词版本（2026-10-15 改成讲义）。
///
/// 为什么不直接改上面的全局版本：那会让**所有分类**的缓存同时失效 —— 用户下次点「补生成缺失项」
/// （比如只想补知识点）就会把章节 / 术语表 / 摘要全部重跑一遍、白花钱。只有精讲的提示词变了，
/// 就只让精讲（和跟着它改写的原文版）的缓存失效。
pub const STRUCTURE_PROMPT_VERSION: &str = "2026-10-15-lesson";

/// 摘要自己的提示词版本（2026-10-15：一般长度的课改成一次调用出整节摘要，见 SUMMARY_WHOLE_MAX_CHARS）
pub const SUMMARY_PROMPT_VERSION: &str = "2026-10-15-whole";

/// 缓存键里用的提示词版本：只有改过提示词的分类才带上自己的版本
pub fn prompt_version_for(kind: AnalysisKind) -> String {
    match kind {
        AnalysisKind::Structure => format!("{PROMPT_VERSION}+{STRUCTURE_PROMPT_VERSION}"),
        AnalysisKind::Summary => format!("{PROMPT_VERSION}+{SUMMARY_PROMPT_VERSION}"),
        _ => PROMPT_VERSION.to_string(),
    }
}

/// 输出语言的提示词片段。
///
/// `out` 有两种取值：
///   * `"source"` —— **原文版**：用转写稿自己的语言写（意大利语稿就写意大利语）
///   * 其它 —— 目标语言的中文名（如"中文" / "英语"），用设置里的目标语言写
fn lang_rule(out: &str) -> String {
    if out == "source" {
        "- 输出语言：**全部用转写稿原本的语言写**（意大利语稿就写意大利语、英语稿就写英语；\
         禁止翻译成中文或其它语言）。\n"
            .to_string()
    } else {
        // 外语词后面括号注意思（用户 2026-10-15："对外语不好的学生友好一点"）：
        // 课堂原词照样保留（考试用的就是它们），只是每个后面都跟上意思，不用再去查。
        let eg = if out == "中文" {
            "，例如「crescita demografica（人口增长）」「determina（决定）」"
        } else {
            ""
        };
        format!(
            "- 输出语言：**全部用{out}写**。\n\
             - 文中保留的外语词（老师用的原词、术语、人名、地名、书名、动词等，凡不是{out}的词）**每次出现都在后面\
             紧跟括号注明{out}意思**{eg}；标题、表格、列表里也一样；同一句里重复出现的只注第一次。\n"
        )
    }
}

/// 标题示例只在中文版里给，避免"用意大利语写"时被中文示例带偏
fn title_example(out: &str) -> &'static str {
    if out == "source" {
        ""
    } else {
        "（例如「牛顿三定律与例题」）"
    }
}

/// 所有分类共用的"写在输出里的词要正确"这一条（**放在任务侧，不放进 system**）。
///
/// 为什么单独抽出来并逐类追加（用户 2026-10-03 第四件事的实测结论）：
/// system 里已经写了纠错铁律，但第一次真机验证发现**术语表全对、章节标题还照抄**——
/// 章节标题很短、模型倾向于"照抄原句"，需要在这一类自己的指令里再说一遍。
/// system 逐字节冻结（前缀缓存），所以这句只能挂在任务末尾。
const SPELLING_RULE: &str = "- 你在输出里写到的术语、人名、专有名词、学科词，\
都要用**正确写法**：转写稿是机器听写的，同音/近音/大小写/重音/拼写错误在正文里要写对，\
不要照抄（不确定的词按铁律 6 保留原样或标注，不许猜）。\n";

/// 所有分类共用的 system。**逐字节固定，一个字都不许随请求变化。**
///
/// 为什么把这句话写得这么重：DeepSeek 的前缀缓存按**前缀 token 逐字节匹配**，
/// 而"缓存命中"的输入单价只有未命中的 1/50（flash：$0.003 vs $0.15 /M）。
/// 只要 system 里混进任何一个会变的东西（时间、录音名、目标语言、任务本身），
/// 后面那几万 token 的转写稿就会整段作废。
///
/// 所以本文件的约定是：**system 只放永远不变的角色与铁律；
/// 数据（转写稿）与任务指令一律进 user，且顺序是"数据在前、任务在后"**
/// （理由见 `build_chapters_with` 上方的长注释）。
pub fn system_static() -> &'static str {
    SYSTEM_BASE
}

/// 章节的**任务指令**（不含 system、不含数据）。
///
/// 返回 `(system, task)` 的老签名已经取消：system 现在只有唯一一个来源
/// （`system_static()`），让每个分类各自拼 system 正是当初破坏前缀缓存的根因。
pub fn prompt_chapters_for(out: &str) -> String {
    format!(
        "任务：把这份转写稿切分成有意义的章节，做成可跳转的目录。\n\
         要求：\n\
         - 章节数量按内容自然程度定，通常 4–12 个；一节课不要切成 3 个以下或 30 个以上。\n\
         - 标题简洁具体{ex}，不要用「第一部分」这类空话。\n\
         {spell}\
         {lang}\
         - start_ms 取该章节**第一句话**的时间戳（转成毫秒整数）。\n\
         - 按时间升序。\n\
         输出 JSON：{{\"chapters\":[{{\"start_ms\":12345,\"title\":\"…\",\"note\":\"可选一句话说明\"}}]}}",
        ex = title_example(out),
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

pub fn prompt_glossary() -> String {
    "任务：从这份转写稿里抽出**值得记住的术语**，做成对照表。\n\
     要求：\n\
     - 优先抽外语（意大利语/英语）的专业词、人名、地名、课程概念。\n\
     - 最多 40 条，按**首次出现时间**升序。\n\
     - term 保留原文原形（不要翻译成中文再写回 term）；zh 给准确中文。\n\
     - **term 必须写正确写法**：转写稿里同音/近音/大小写/重音/拼写错的地方在这里要写对\
（例如稿子里 `forza di gravita` → term 写 `forza di gravità`；`pitagora` → `Pitagora`）；\
同一个术语只能出现一种写法，不要既收错误拼写又收正确拼写。\n\
     - start_ms 用该词**首次出现**那句话的时间戳（毫秒整数）。\n\
     - note 可以写课上给的解释（没有就省略）。\n\
     输出 JSON：{{\"terms\":[{{\"term\":\"forza di gravità\",\"zh\":\"重力\",\"start_ms\":12345,\"note\":\"\"}}]}}"
        .to_string()
}

/// 精讲 v2 的**任务指令**（用户 2026-10-15："要让 AI 自己分析然后决定和设计该如何讲"）。
///
/// 写法上的三个要点（都是对着旧版"全是步骤、没有讲解"的问题定的）：
///   1. 先让模型判断学科与讲授逻辑，再选内容块 —— 历史课用时间线 / 对照，理工课用步骤 / 公式；
///   2. **每节至少一段讲解**，步骤必须带解释（旧版只有一句话一步，用户："谁需要这步骤"）；
///   3. 讲解可以用自己的话、可以补理解所需的常识与类比，但事实必须来自稿子（防编造）。
/// ⚠️ 提示词里的引号只能用「」（理由见 prompt_concepts_for）。
pub fn prompt_structure_for(out: &str) -> String {
    format!(
        "任务：把这份课堂转写稿写成一份**精讲讲义**：让没听这节课（或没听懂）的同学，只读这份讲义就能真正弄懂这节课、能复习、能应付考试。\n\
         它不是摘要，也不是步骤清单 —— 要**讲**：每个概念是什么、为什么、怎么用、和相近的概念有什么区别。\n\
         \n\
         第一步（不用输出）：先判断这节课的学科和老师的讲授逻辑，再决定讲义怎么组织。参考：\n\
         - 历史 / 人文：按时间与因果展开；时间节点用 timeline；人物、阶段、观点的差别用 table；原因 → 过程 → 影响要讲透。\n\
         - 理工 / 计算机 / 工程：原理 → 结构或流程 → 方法 → 应用；操作或推导用 steps（每步都说明为什么）；公式、函数、代码用 formula；参数或方案对比用 table。\n\
         - 数学 / 统计：定义 → 定理或公式 → 适用条件 → 例题思路；公式用 formula；容易用错的条件用 callout(warn)。\n\
         - 经济 / 管理 / 社科：概念与模型 → 机制 → 案例 → 不同理论或情形的对比。\n\
         - 语言 / 文学 / 艺术：背景 → 作品或文本分析 → 主题与手法 → 术语。\n\
         - 方法课 / 实操课：目的 → 步骤（带要领）→ 常见错误。\n\
         以上只是参考，按这节课实际怎么讲来定；不要每种块都用，也不要硬凑。\n\
         \n\
         讲义结构：\n\
         - title：讲义标题，概括这节课的主题（不要写成「第几讲」「课堂录音」）；subtitle：一句话说明本讲讲了什么。\n\
         - intro：导读，2–4 句：这节课要解决什么问题、主线是什么、建议怎么读。\n\
         - sections：按课堂的逻辑顺序分节（一般 3–8 节，课越长分得越多）。每节有：\n\
           heading（小标题）；blocks（2–6 个内容块，**每节至少一个 para 讲解段落**，不能只有步骤或列表）；\n\
           refs_ms（这一节内容在稿子里的时间戳，1–3 个）。\n\
         - 内容块的 type 取下面之一：\n\
           para：讲解段落，text 写 2–5 句，把道理讲清楚；\n\
           callout：提示框，tone 取 key（核心结论 / 考点）、warn（易错 / 注意）、tip（方法 / 记忆技巧）、example（类比 / 例子）之一，label 是 2–8 字的小标题，text 是正文；\n\
           steps：有先后顺序的过程，items 每条有 title（短标题）和 text（一两句解释：做什么、为什么）；\n\
           table：对比或归类，headers 是表头，rows 是若干行，每行格子数与表头相同，第一列写对比项；\n\
           timeline：时间节点，items 每条有 time（时间）、title（事件）、text（意义或影响）；\n\
           concepts：这一节新出现的概念，items 每条有 term（概念）、def（一句话定义）、example（例子，可空）；\n\
           list：并列的几条，items 是字符串数组；\n\
           formula：公式 / 函数 / 代码，label 是名称，text 是公式本身（原样写），note 说明各部分含义与用法。\n\
         - key_concepts：全课 4–10 个核心概念：term 写课堂里的原词（外语术语保留原文，括号里附译名），def 一句话定义，example 一个例子（可空）。\n\
         - questions：3–5 道思考题，检验是不是真懂（不要出复述题）；hint 给思路提示，answer 给基于本课内容的参考答案（2–4 句）。\n\
         - recap：3–6 条回顾要点，title 是短标题，text 一两句。\n\
         \n\
         内容要求：\n\
         - 讲解可以用自己的话把老师讲的内容讲清楚，可以补充理解所必需的常识性解释和类比；但事实（人名、日期、数据、结论、公式）必须来自稿子，**不能引入稿子里没讲的新知识点**。\n\
         - 时间节点只写稿子里出现过的时间；稿子里没有讲时间就不要用 timeline。\n\
         - 老师强调的、反复讲的、说「会考」的内容，用 callout(key) 标出来。\n\
         - 稿子太短或几乎没有课程内容（只有寒暄、调试设备）：sections 返回空数组。\n\
         - sections、key_concepts、recap 的 refs_ms 都只能取稿子里出现过的时间戳（毫秒整数）。\n\
         {lang}\
         {spell}\
         输出 JSON（下面把全部块类型都列了一遍只是为了说明格式，实际按需选用）：\n\
         {{\"title\":\"…\",\"subtitle\":\"…\",\"intro\":\"…\",\
         \"sections\":[{{\"heading\":\"…\",\"refs_ms\":[12345],\"blocks\":[\
         {{\"type\":\"para\",\"text\":\"…\"}},\
         {{\"type\":\"callout\",\"tone\":\"key\",\"label\":\"…\",\"text\":\"…\"}},\
         {{\"type\":\"steps\",\"items\":[{{\"title\":\"…\",\"text\":\"…\"}}]}},\
         {{\"type\":\"table\",\"headers\":[\"对比项\",\"…\",\"…\"],\"rows\":[[\"…\",\"…\",\"…\"]]}},\
         {{\"type\":\"timeline\",\"items\":[{{\"time\":\"…\",\"title\":\"…\",\"text\":\"…\"}}]}},\
         {{\"type\":\"concepts\",\"items\":[{{\"term\":\"…\",\"def\":\"…\",\"example\":\"…\"}}]}},\
         {{\"type\":\"list\",\"items\":[\"…\"]}},\
         {{\"type\":\"formula\",\"label\":\"…\",\"text\":\"…\",\"note\":\"…\"}}]}}],\
         \"key_concepts\":[{{\"term\":\"…\",\"def\":\"…\",\"example\":\"…\",\"refs_ms\":[12345]}}],\
         \"questions\":[{{\"q\":\"…\",\"hint\":\"…\",\"answer\":\"…\"}}],\
         \"recap\":[{{\"title\":\"…\",\"text\":\"…\",\"refs_ms\":[12345]}}]}}",
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

/// 答疑的**任务指令**（用户 2026-09：「自己标记不懂的地方 + AI 归纳」）
///
/// 输入不是整篇稿子，而是"用户标记的段落 + 每段前后各一句上下文"，
/// 所以提示词里必须说清这个结构，否则模型会以为自己在读一节课。
pub fn prompt_qa_for(out: &str) -> String {
    format!(
        "任务：下面每一条都是**学生自己标记为「没听懂」**的课堂片段（每条形如 `【标记】` + `【上下文】`）。请逐条讲解，帮他把这里弄懂。\n\
         要求：\n\
         - 每条都要解释：这句话在讲什么、涉及的概念/术语是什么意思、为什么老师要在这里提它。\n\
         - 如果原文被语音识别听错了（明显不成句），先给出**最可能的原意**再解释。\n\
         - point 原样抄回该条 `【标记】` 的原文（不要改写，界面要据此对齐）。\n\
         - 讲解控制在 1–3 句，说人话，别堆术语；必要时给一个例子。\n\
         - refs_ms 只能取该条上下文里出现过的时间戳（毫秒整数）。\n\
         - 最后给 advice：这几处标记集中反映了什么薄弱环节、建议先补什么（2–4 句）。\n\
         {lang}\
         输出 JSON：{{\"items\":[{{\"point\":\"…\",\"explain\":\"…\",\"refs_ms\":[12345]}}],\"advice\":\"…\"}}",
        lang = lang_rule(out),
    )
}

/// 知识点清单的**任务指令**（独立视图；也可由前端从已有分析汇总，不必调 API）
///
/// ⚠️ 提示词里的引号只能用「」（不能用英文直引号）：本文件里提示词是 Rust
/// 字符串字面量，直引号会把字符串截断（踩过一次，编译期就报 unknown prefix）。
pub fn prompt_concepts_for(out: &str) -> String {
    format!(
        "任务：把这份课堂转写稿里的**知识点**单独整理成清单，供复习打勾用。\n\
         要求：\n\
         - 每条是一个「要掌握的点」：概念、公式、定义、规则、操作步骤的要点。\n\
         - name 用课堂里的原词（外语专业词保留原文，不要先翻译成中文）。\n\
         {spell}\
         - note 一句话说明「它是什么 / 为什么重要 / 什么时候用」。\n\
         - level 从「基础」「重点」「易错」里选一个（拿不准就写「基础」）；level **固定写这三个中文词之一、不要翻译**（界面按它上色）。\n\
         - 最多 30 条，按**首次出现时间**升序，不要重复同一点。\n\
         - refs_ms 只能取稿子里出现过的时间戳（毫秒整数）。\n\
         {lang}\
         输出 JSON：{{\"items\":[{{\"name\":\"…\",\"note\":\"…\",\"level\":\"重点\",\"refs_ms\":[12345]}}]}}",
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

/// 解析答疑结果
pub fn parse_qa(raw: &str, cues: &[Cue]) -> Result<QaResult, String> {
    let v = extract_json(raw)?;
    let mut items = Vec::new();
    if let Some(arr) = v.get("items").and_then(|x| x.as_array()) {
        for it in arr {
            let point = as_string(it.get("point").unwrap_or(&serde_json::Value::Null));
            let explain = as_string(it.get("explain").unwrap_or(&serde_json::Value::Null));
            if explain.trim().is_empty() {
                continue;
            }
            items.push(QaItem {
                point,
                explain,
                refs_ms: parse_refs(it.get("refs_ms"), cues),
            });
        }
    }
    if items.is_empty() {
        return Err("模型没有给出任何一条讲解（可能标记的内容太少）".to_string());
    }
    Ok(QaResult {
        items,
        advice: as_string(v.get("advice").unwrap_or(&serde_json::Value::Null)),
    })
}

/// 解析知识点清单
pub fn parse_concepts(raw: &str, cues: &[Cue]) -> Result<ConceptsResult, String> {
    let v = extract_json(raw)?;
    let mut items = Vec::new();
    if let Some(arr) = v.get("items").and_then(|x| x.as_array()) {
        for it in arr {
            let name = as_string(it.get("name").unwrap_or(&serde_json::Value::Null));
            if name.trim().is_empty() {
                continue;
            }
            items.push(Concept {
                name,
                note: as_string(it.get("note").unwrap_or(&serde_json::Value::Null)),
                level: as_string(it.get("level").unwrap_or(&serde_json::Value::Null)),
                refs_ms: parse_refs(it.get("refs_ms"), cues),
            });
        }
    }
    // 空清单 = 这段内容里确实没有要掌握的知识点（不是失败，见 parse_structure 同款注释）。
    // 2026-10-15 起知识点跟着「生成分析」一起批量生成：原来空清单报错，短录音一键生成后
    // 覆盖清单里就会多出一项"知识点失败"。JSON 真解析不出来（extract_json 失败）才是错误。
    Ok(ConceptsResult { items })
}

/// 解析精讲结果
/// 取一个字段的文字（没有 / 不是字符串 → 空串）
fn field(v: &serde_json::Value, key: &str) -> String {
    as_string(v.get(key).unwrap_or(&serde_json::Value::Null))
}

/// 第一个非空的字段（模型偶尔换个近义字段名，比如 def 写成 definition）
fn field_any(v: &serde_json::Value, keys: &[&str]) -> String {
    keys.iter().map(|k| field(v, k)).find(|s| !s.is_empty()).unwrap_or_default()
}

/// 内容块里的条目：字符串（list）或对象（steps / timeline / concepts）都认
fn parse_block_items(v: Option<&serde_json::Value>) -> Vec<BlockItem> {
    let Some(arr) = v.and_then(|x| x.as_array()) else {
        return Vec::new();
    };
    arr.iter()
        .filter_map(|it| {
            let item = if it.is_object() {
                BlockItem {
                    time: field_any(it, &["time", "date", "when"]),
                    title: field_any(it, &["title", "term", "name", "event"]),
                    text: field_any(it, &["text", "def", "definition", "desc", "description", "explain"]),
                    example: field(it, "example"),
                }
            } else {
                BlockItem { text: as_string(it), ..Default::default() }
            };
            (!item.title.is_empty() || !item.text.is_empty()).then_some(item)
        })
        .collect()
}

/// 一个内容块。不认识的类型：有正文就当讲解段落，否则丢掉；空块一律丢掉（不往界面塞空框）。
fn parse_block(b: &serde_json::Value) -> Option<LessonBlock> {
    let kind = field(b, "type").to_lowercase();
    let text = field(b, "text");
    let mut blk = LessonBlock {
        label: field_any(b, &["label", "title"]),
        text: text.clone(),
        note: field(b, "note"),
        ..Default::default()
    };
    match kind.as_str() {
        "callout" | "note" | "tip" | "warning" => {
            let tone = field(b, "tone").to_lowercase();
            blk.kind = "callout".into();
            blk.tone = match tone.as_str() {
                "key" | "warn" | "tip" | "example" => tone.clone(),
                _ if kind == "tip" => "tip".into(),
                _ if kind == "warning" => "warn".into(),
                _ => "key".into(),
            };
            blk.items = parse_block_items(b.get("items"));
            (!blk.text.is_empty() || !blk.items.is_empty()).then_some(blk)
        }
        "steps" | "timeline" | "concepts" | "list" => {
            blk.kind = kind.clone();
            blk.items = parse_block_items(b.get("items"));
            (!blk.items.is_empty()).then_some(blk)
        }
        "table" => {
            blk.kind = "table".into();
            let cells = |row: &serde_json::Value| -> Vec<String> {
                match row {
                    serde_json::Value::Array(a) => a.iter().map(as_string).collect(),
                    serde_json::Value::Object(o) => o.values().map(as_string).collect(),
                    other => vec![as_string(other)],
                }
            };
            let headers: Vec<String> = b.get("headers").map(cells).unwrap_or_default();
            let mut rows: Vec<Vec<String>> = b
                .get("rows")
                .and_then(|x| x.as_array())
                .map(|a| a.iter().map(cells).collect())
                .unwrap_or_default();
            rows.retain(|r| r.iter().any(|c| !c.is_empty()));
            // 每行格子数对齐表头（模型偶尔少写 / 多写一格，界面上会错位）
            let width = if headers.is_empty() {
                rows.iter().map(|r| r.len()).max().unwrap_or(0)
            } else {
                headers.len()
            };
            if rows.is_empty() || width == 0 {
                return None;
            }
            for r in rows.iter_mut() {
                r.resize(width, String::new());
            }
            blk.headers = if headers.iter().all(|h| h.is_empty()) { Vec::new() } else { headers };
            blk.rows = rows;
            Some(blk)
        }
        "formula" | "code" => {
            blk.kind = "formula".into();
            (!blk.text.is_empty()).then_some(blk)
        }
        _ => {
            // para，以及不认识的类型
            blk.kind = "para".into();
            blk.label = String::new();
            (!text.is_empty()).then_some(blk)
        }
    }
}

pub fn parse_structure(raw: &str, cues: &[Cue]) -> Result<StructureResult, String> {
    let v = extract_json(raw)?;

    // ---- v2 讲义 ----
    let mut sections = Vec::new();
    if let Some(arr) = v.get("sections").and_then(|x| x.as_array()) {
        for s in arr {
            let blocks: Vec<LessonBlock> = s
                .get("blocks")
                .and_then(|x| x.as_array())
                .map(|a| a.iter().filter_map(parse_block).collect())
                .unwrap_or_default();
            if blocks.is_empty() {
                continue;
            }
            let heading = field_any(s, &["heading", "title"]);
            sections.push(LessonSection {
                heading: if heading.is_empty() { format!("第 {} 节", sections.len() + 1) } else { heading },
                blocks,
                refs_ms: parse_refs(s.get("refs_ms"), cues),
            });
        }
    }
    let key_concepts: Vec<ConceptCard> = v
        .get("key_concepts")
        .and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|c| {
                    let term = field_any(c, &["term", "name", "title"]);
                    (!term.is_empty()).then(|| ConceptCard {
                        term,
                        def: field_any(c, &["def", "definition", "text"]),
                        example: field(c, "example"),
                        refs_ms: parse_refs(c.get("refs_ms"), cues),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    let questions: Vec<ThinkQuestion> = v
        .get("questions")
        .and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|q| {
                    let text = field_any(q, &["q", "question"]);
                    (!text.is_empty()).then(|| ThinkQuestion {
                        q: text,
                        hint: field(q, "hint"),
                        answer: field(q, "answer"),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    let recap: Vec<RecapPoint> = v
        .get("recap")
        .and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(|r| {
                    let (title, text) = (field(r, "title"), field(r, "text"));
                    if title.is_empty() && text.is_empty() {
                        return None;
                    }
                    // 只有一句话没有小标题：把那句话当标题（界面上标题是粗体的那一行）
                    let (title, text) = if title.is_empty() { (text, String::new()) } else { (title, text) };
                    Some(RecapPoint { title, text, refs_ms: parse_refs(r.get("refs_ms"), cues) })
                })
                .collect()
        })
        .unwrap_or_default();

    // ---- v1（旧提示词的形状；新提示词不再要求，模型万一给了也照收）----
    let mut flows = Vec::new();
    if let Some(arr) = v.get("flows").and_then(|x| x.as_array()) {
        for f in arr {
            let title = as_string(f.get("title").unwrap_or(&serde_json::Value::Null));
            let steps = parse_points(f.get("steps"), cues)
                .into_iter()
                .map(|p| Step {
                    text: p.text,
                    refs_ms: p.refs_ms,
                })
                .collect::<Vec<_>>();
            if steps.is_empty() {
                continue;
            }
            flows.push(StepFlow {
                title: if title.is_empty() {
                    "流程".to_string()
                } else {
                    title
                },
                steps,
            });
        }
    }

    let mut comparisons = Vec::new();
    if let Some(arr) = v.get("comparisons").and_then(|x| x.as_array()) {
        for c in arr {
            let mut rows = Vec::new();
            if let Some(rs) = c.get("rows").and_then(|x| x.as_array()) {
                for r in rs {
                    let left = as_string(r.get("left").unwrap_or(&serde_json::Value::Null));
                    let right = as_string(r.get("right").unwrap_or(&serde_json::Value::Null));
                    if left.is_empty() && right.is_empty() {
                        continue;
                    }
                    rows.push(CompareRow {
                        aspect: as_string(r.get("aspect").unwrap_or(&serde_json::Value::Null)),
                        left,
                        right,
                    });
                }
            }
            if rows.is_empty() {
                continue;
            }
            let refs = c
                .get("refs_ms")
                .and_then(|r| r.as_array())
                .map(|a| {
                    a.iter()
                        .filter_map(as_u64)
                        .map(|ms| snap_to_cues(ms, cues))
                        .collect::<Vec<u64>>()
                })
                .unwrap_or_default();
            comparisons.push(Comparison {
                title: {
                    let t = as_string(c.get("title").unwrap_or(&serde_json::Value::Null));
                    if t.is_empty() {
                        "对照".to_string()
                    } else {
                        t
                    }
                },
                left_title: as_string(c.get("left_title").unwrap_or(&serde_json::Value::Null)),
                right_title: as_string(c.get("right_title").unwrap_or(&serde_json::Value::Null)),
                rows,
                refs_ms: refs,
            });
        }
    }

    let highlights = parse_points(v.get("highlights"), cues);

    // ⚠️ 三种都空 = **这类内容本来就没有可整理的步骤/对照**，不是失败。
    //
    // 曾经把它当错误上报，结果用户在"一键生成全部"之后看到"精讲失败"，
    // 以为功能坏了（其实稿子里就是没有流程/对比）。现在返回空结果，
    // 由界面标注"已生成（这类内容里没有可抽的内容）"，覆盖清单依然是完整的。
    // JSON 真解析不出来（extract_json 失败）才是错误。
    let has_lesson = !sections.is_empty() || !key_concepts.is_empty() || !recap.is_empty();
    Ok(StructureResult {
        // 讲义的标题 / 导读 / 思考题只有在讲义本体（节、概念、回顾）存在时才有意义：
        // 稿子里没内容时模型常常还会客套地写个标题，那种"只有标题的空讲义"按空结果算
        title: if has_lesson { field(&v, "title") } else { String::new() },
        subtitle: if has_lesson { field(&v, "subtitle") } else { String::new() },
        intro: if has_lesson { field(&v, "intro") } else { String::new() },
        sections,
        key_concepts,
        questions: if has_lesson { questions } else { Vec::new() },
        recap,
        flows,
        comparisons,
        highlights,
    })
}

pub fn prompt_summary_chunk_for(out: &str) -> String {
    format!(
        "任务：这是**一节课转写稿的一段**。请提取这一段里的要点。\n\
         要求：\n\
         - 3–8 条要点，每条一句话。\n\
         {lang}\
         {spell}\
         - 每条要点必须给出支撑它的原文时间戳（可能在稿子里出现的一个或多个，毫秒整数）。\n\
         - 只写这一段里真实讲到的内容。\n\
         输出 JSON：{{\"overview\":\"这一段在讲什么（一句话）\",\"points\":[{{\"text\":\"…\",\"refs_ms\":[12345]}}]}}",
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

/// 整节课一次出摘要（2026-10-15 起，稿子不超过 SUMMARY_WHOLE_MAX_CHARS 时走这条）
pub fn prompt_summary_whole_for(out: &str) -> String {
    format!(
        "任务：把这份课堂转写稿写成**整节课的摘要**。\n\
         要求：\n\
         - overview：3–5 句话概括这节课讲了什么、主线是什么。\n\
         - points：6–15 条要点，每条一句话，覆盖整节课（开头、中间、结尾都要有），按时间顺序，不要重复。\n\
         - emphasis：老师**重复强调**或明确提到考试 / 作业 / 截止日期的内容，0–5 条。\n\
         {lang}\
         {spell}\
         - 每条都要带支撑它的原文时间戳（毫秒整数，只能取自稿子里出现的）。\n\
         - 只写稿子里真实讲到的内容。\n\
         输出 JSON：{{\"overview\":\"…\",\"points\":[{{\"text\":\"…\",\"refs_ms\":[12345]}}],\"emphasis\":[{{\"text\":\"…\",\"refs_ms\":[12345]}}]}}",
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

pub fn prompt_summary_merge_for(out: &str) -> String {
    format!(
        "任务：下面是同一节课**各分段的要点**（已经过一轮提炼）。请合并成整节课的摘要。\n\
         要求：\n\
         - overview：3–5 句话概括这节课。\n\
         - points：6–15 条要点，去重、合并同类，按时间顺序。\n\
         - emphasis：老师**重复强调**或明确提到考试/作业/截止日期的内容，0–5 条。\n\
         {lang}\
         {spell}\
         - 每条都要带上给定的时间戳（毫秒整数），不要发明新的。\n\
         输出 JSON：{{\"overview\":\"…\",\"points\":[{{\"text\":\"…\",\"refs_ms\":[12345]}}],\"emphasis\":[{{\"text\":\"…\",\"refs_ms\":[12345]}}]}}",
        lang = lang_rule(out),
        spell = SPELLING_RULE,
    )
}

// ---------------------------------------------------------------------------
// 解析模型产物
// ---------------------------------------------------------------------------

fn as_u64(v: &serde_json::Value) -> Option<u64> {
    if let Some(n) = v.as_u64() {
        return Some(n);
    }
    if let Some(f) = v.as_f64() {
        if f >= 0.0 {
            return Some(f as u64);
        }
    }
    if let Some(s) = v.as_str() {
        // 容忍 "00:12:34" / "12:34" / "12345"
        if let Ok(n) = s.trim().parse::<u64>() {
            return Some(n);
        }
        let parts: Vec<&str> = s.trim().split(':').collect();
        if parts.len() >= 2 {
            let mut secs: u64 = 0;
            let mut ok = true;
            for p in &parts {
                match p.trim().parse::<u64>() {
                    Ok(n) => secs = secs * 60 + n,
                    Err(_) => {
                        ok = false;
                        break;
                    }
                }
            }
            if ok {
                return Some(secs * 1000);
            }
        }
    }
    None
}

fn as_string(v: &serde_json::Value) -> String {
    match v {
        serde_json::Value::String(s) => s.trim().to_string(),
        serde_json::Value::Null => String::new(),
        other => other.to_string(),
    }
}

/// 把 start_ms 夹到 [0, 音频时长]，并且**对齐到真实存在的时间戳**。
///
/// 为什么对齐：模型给的时间戳经常有几百毫秒甚至几秒的偏差，
/// 直接用来跳转会落在错误的位置。这里找最接近的真实 cue 时间戳。
fn snap_to_cues(ms: u64, cues: &[Cue]) -> u64 {
    if cues.is_empty() {
        return ms;
    }
    let mut best = cues[0].start_ms;
    let mut best_d = best.abs_diff(ms);
    for c in cues {
        let d = c.start_ms.abs_diff(ms);
        if d < best_d {
            best_d = d;
            best = c.start_ms;
        }
    }
    best
}

pub fn parse_chapters(raw: &str, cues: &[Cue]) -> Result<Vec<Chapter>, String> {
    let v = extract_json(raw)?;
    let arr = v
        .get("chapters")
        .and_then(|c| c.as_array())
        .ok_or_else(|| format!("响应里没有 chapters 数组。原始片段：{}", truncate(raw, 300)))?;

    let mut out = Vec::new();
    for item in arr {
        let title = as_string(item.get("title").unwrap_or(&serde_json::Value::Null));
        if title.is_empty() {
            continue;
        }
        let start = item
            .get("start_ms")
            .and_then(as_u64)
            .map(|ms| snap_to_cues(ms, cues))
            .unwrap_or_else(|| cues.first().map(|c| c.start_ms).unwrap_or(0));
        let note = item
            .get("note")
            .map(as_string)
            .filter(|s| !s.is_empty());
        out.push(Chapter {
            start_ms: start,
            title,
            note,
        });
    }
    out.sort_by_key(|c| c.start_ms);
    if out.is_empty() {
        return Err("模型没有给出任何有效章节".to_string());
    }
    Ok(out)
}

pub fn parse_glossary(raw: &str, cues: &[Cue]) -> Result<Vec<Term>, String> {
    let v = extract_json(raw)?;
    let arr = v
        .get("terms")
        .and_then(|c| c.as_array())
        .ok_or_else(|| format!("响应里没有 terms 数组。原始片段：{}", truncate(raw, 300)))?;

    let mut out = Vec::new();
    for item in arr {
        let term = as_string(item.get("term").unwrap_or(&serde_json::Value::Null));
        let zh = as_string(item.get("zh").unwrap_or(&serde_json::Value::Null));
        if term.is_empty() || zh.is_empty() {
            continue;
        }
        let start = item
            .get("start_ms")
            .and_then(as_u64)
            .map(|ms| snap_to_cues(ms, cues));
        let note = item
            .get("note")
            .map(as_string)
            .filter(|s| !s.is_empty());
        out.push(Term {
            term,
            zh,
            start_ms: start,
            note,
        });
    }
    out.sort_by_key(|t| t.start_ms.unwrap_or(u64::MAX));
    // 空列表 = 这段内容里确实没有值得记的术语（不是失败，见 parse_structure 同款注释）
    Ok(out)
}

pub fn parse_summary_chunk(raw: &str, cues: &[Cue]) -> Result<SummaryResult, String> {
    let v = extract_json(raw)?;
    let overview = v.get("overview").map(as_string).unwrap_or_default();
    let points = parse_points(v.get("points"), cues);
    // 空 = 这一段（可能是纯静音/无内容）没有要点，不算失败：
    // 否则一节课里总有一段没内容就会把整份摘要判成失败。
    Ok(SummaryResult {
        overview,
        points,
        emphasis: Vec::new(),
    })
}

pub fn parse_summary_merge(raw: &str, cues: &[Cue]) -> Result<SummaryResult, String> {
    let v = extract_json(raw)?;
    Ok(SummaryResult {
        overview: v.get("overview").map(as_string).unwrap_or_default(),
        points: parse_points(v.get("points"), cues),
        emphasis: parse_points(v.get("emphasis"), cues),
    })
}

/// 解析 refs_ms 数组：只保留稿子里真实出现过的时间点（对着 cues 吸附）。
///
/// 为什么要吸附而不是照抄：模型经常给一个"看起来合理"的整数（比如 12345），
/// 直接让用户点会跳到莫名其妙的位置 —— 吸附到最近的**真实**字幕时间才算"可点回原文"。
fn parse_refs(v: Option<&serde_json::Value>, cues: &[Cue]) -> Vec<u64> {
    v.and_then(|x| x.as_array())
        .map(|a| {
            a.iter()
                .filter_map(as_u64)
                .map(|ms| snap_to_cues(ms, cues))
                .collect::<Vec<u64>>()
        })
        .unwrap_or_default()
}

fn parse_points(v: Option<&serde_json::Value>, cues: &[Cue]) -> Vec<SummaryPoint> {    let Some(arr) = v.and_then(|x| x.as_array()) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for item in arr {
        let text = as_string(item.get("text").unwrap_or(&serde_json::Value::Null));
        if text.is_empty() {
            continue;
        }
        let refs = item
            .get("refs_ms")
            .and_then(|r| r.as_array())
            .map(|a| {
                a.iter()
                    .filter_map(as_u64)
                    .map(|ms| snap_to_cues(ms, cues))
                    .collect::<Vec<u64>>()
            })
            .unwrap_or_default();
        out.push(SummaryPoint { text, refs_ms: refs });
    }
    out
}

// ---------------------------------------------------------------------------
// 对外的三个入口
// ---------------------------------------------------------------------------

pub fn build_chapters(cfg: &AiConfig, cues: &[Cue]) -> Result<Vec<Chapter>, String> {
    build_chapters_lang(cfg, cues, "中文")
}

/// 章节（指定输出语言：`"source"` = 原文版，否则是目标语言的中文名）
pub fn build_chapters_lang(cfg: &AiConfig, cues: &[Cue], out: &str) -> Result<Vec<Chapter>, String> {
    let out = out.to_string();
    let opts = ChatOpts::new(AnalysisKind::Chapters);
    build_chapters_with(&|sys, user| chat(cfg, sys, user, 120, opts), cues, &out, "")
}

pub fn build_glossary(cfg: &AiConfig, cues: &[Cue]) -> Result<Vec<Term>, String> {
    let opts = ChatOpts::new(AnalysisKind::Glossary);
    build_glossary_with(&|sys, user| chat(cfg, sys, user, 120, opts), cues, "")
}

// 注：摘要 / 精讲没有"cfg 版入口"。生产路径（analysis_flow.rs 的 run_kind_build）直接用
// `build_summary_with` / `build_structure_with` 并传入 ChatOpts，所以
// 曾经那两个 `build_summary_lang` / `build_structure_lang` 包装函数没人调用，
// 2026-09 代码清理时删掉了（留着只会让下一个人以为有两条入口要同步维护）。

// ---------------------------------------------------------------------------
// 可测试版本：把"调用模型"抽成闭包参数
//
// 为什么要拆：**分块 + 合并**是摘要最容易出错的地方（块边界、逐块失败累积、
// 合并失败回退），但只有长课才会走到 —— 没有 API key 时它等于从未被执行过。
// 抽成闭包后可以用桩函数离线跑通，块逻辑与网络调用彻底解耦。
// ---------------------------------------------------------------------------

type ChatFn<'a> = dyn Fn(&str, &str) -> Result<String, String> + 'a;

/// 把「数据 + 任务」拼成**一条 user 消息**：数据在前，任务钉死在最后。
///
/// ===== 为什么顺序必须是这样（这是全套改动里最省钱的一条）=====
///
/// DeepSeek 的前缀缓存按前缀逐字节匹配，官方 KV Cache 文档的第二个例子说得
/// 很直白：`system + <大文档>` 会被识别成一个"公共前缀单元"，
/// 之后**每次只换末尾那一句任务**的请求都能整段命中。
///
/// 我们这里的情况正好符合：同一条录音要生成 章节 / 术语 / 摘要 / 精讲，
/// 外加各自的原文版 —— 它们**共用同一份转写稿**，只有任务指令不同。
/// 老写法把任务放在 system 里，四个请求从第 0 个 token 就分叉，
/// 那份几万 token 的转写稿一次都命中不了（未命中 $0.15/M vs 命中 $0.003/M）。
/// 新写法把任务挪到末尾，转写稿成了公共前缀。
///
/// ⚠️ 连带约束（改这里前先读一遍）：
///   1. system 必须只来自 `system_static()`，任何分类都不许自己拼 system；
///   2. 数据侧必须是**逐字节相同**的渲染（`transcript_doc`），
///      别按分类加前缀后缀——那等于把公共前缀又切碎了；
///   3. 会随调用变化的东西（段号、语言、任务）一律放在 `task` 这一侧。
fn doc_and_task(doc: &str, task: &str) -> String {
    format!("{doc}\n\n=====\n{task}")
}

/// 「课程词表 / 用户词典 / 已有术语表」这一段：**用户 2026-10-03 的第四件事**。
///
/// 用户的原话：本地模型听错的高难度词、专业术语、同音词会被概括/精讲/章节/术语表
/// 照抄下来，成了错别字；要 AI 结合上下文自己认出正确的词。
///
/// 于是给模型两样东西：
///   * **权威写法清单**（用户在设置里维护的课程词表 + 本内容已生成的术语表）——
///     同一术语全篇必须按它统一，不允许一处一个写法；
///   * **纠错规则**（写在 system 里，见 `SYSTEM_BASE` 第 5–8 条）——
///     上下文能确定就改对、不确定就保留或标记，绝不编造、绝不改正确词。
///
/// 为什么放在**任务这一侧、且在任务指令之前**（不是放进 system、也不是塞进转写稿里）：
/// 见 `doc_and_task` 上面那段"前缀缓存"约束 —— 会随内容变化的东西只能出现在公共前缀之后。
/// 放在这里，同一条录音的章节/术语/摘要/精讲仍然共享 `转写稿 + 词表` 这一段前缀，
/// 只有最后那句任务不同（省钱的机制没有被破坏）。
pub fn extras_block(dict: &str, glossary_terms: &[String]) -> String {
    let mut parts: Vec<String> = Vec::new();
    let dict = dict.trim();
    if !dict.is_empty() {
        parts.push(format!(
            "【用户维护的课程词表 / 专业术语正确写法】（**权威写法**，出现同音/近音/错拼时一律按它写）\n{dict}"
        ));
    }
    if !glossary_terms.is_empty() {
        // 只给"正确写法"这一列：术语表里已有 term（原文原形），它就是这个内容里确定的写法
        let mut uniq: Vec<String> = Vec::new();
        for t in glossary_terms {
            let t = t.trim();
            if !t.is_empty() && !uniq.iter().any(|u| u == t) {
                uniq.push(t.to_string());
            }
        }
        if !uniq.is_empty() {
            parts.push(format!(
                "【本内容已确认的术语写法】（同一术语全篇必须与它一致）\n{}",
                uniq.join("、")
            ));
        }
    }
    parts.join("\n\n")
}

/// 带"词表/术语"附加段的组装：`extras` 为空时**逐字节等于** `doc_and_task`，
/// 这样没有词表的老请求前缀缓存依然命中。
fn doc_task_extras(doc: &str, extras: &str, task: &str) -> String {
    if extras.trim().is_empty() {
        return doc_and_task(doc, task);
    }
    format!("{doc}\n\n=====\n{extras}\n\n{task}")
}

/// 转写稿的统一渲染（所有分类共用，逐字节一致）
fn transcript_doc(cues: &[Cue]) -> String {
    format!("课程转写稿（共 {} 段）：\n\n{}", cues.len(), render_cues(cues))
}

pub fn build_chapters_with(chat_fn: &ChatFn, cues: &[Cue], out: &str, extras: &str) -> Result<Vec<Chapter>, String> {
    let user = doc_task_extras(&transcript_doc(cues), extras, &prompt_chapters_for(out));
    let raw = chat_fn(system_static(), &user)?;
    parse_chapters(&raw, cues)
}

pub fn build_glossary_with(chat_fn: &ChatFn, cues: &[Cue], extras: &str) -> Result<Vec<Term>, String> {
    let user = doc_task_extras(&transcript_doc(cues), extras, &prompt_glossary());
    let raw = chat_fn(system_static(), &user)?;
    parse_glossary(&raw, cues)
}

/// 精讲讲义（一次调用，不分块；空讲义 / 解析失败自动再试一次）
///
/// 与摘要不同：这里**不做分块**。理由是讲义要按整节课的逻辑分节，
/// 分块反而会把一条主线切成两半；而整稿（几百段 ≈ 1 万 token 以内）对
/// DeepSeek 的上下文来说很小。
pub fn build_structure_with(chat_fn: &ChatFn, cues: &[Cue], out: &str, extras: &str) -> Result<StructureResult, String> {
    if cues.is_empty() {
        return Err("转写稿为空，无法生成精讲".to_string());
    }
    let doc = transcript_doc(cues);
    let task = prompt_structure_for(out);
    // 稿子有实际长度（≥ 1500 字）却得到空讲义 = 模型这次没好好写，不是"这节课没内容"
    let substantial = cues.iter().map(|c| c.text.chars().count()).sum::<usize>() >= 1500;
    let mut last_err = String::new();
    // ⚠️ 2026-10-15 真机：一节 423 段、1.6 万字的历史课，模型输出 1.1 万 token（几乎全是思考），
    // 交回来的却是空讲义 —— 界面显示"这类内容里没有可讲解的课程内容"并存进了库。同一节课重跑一次就正常
    // （6 节、10 个概念、5 道题）。DeepSeek 文档也写明 JSON 输出模式"偶尔会返回空内容"。
    // 所以：空讲义 / 解析失败 → 把原文落盘，带着原因**自动再试一次**；两次都不行才报错（覆盖清单显示失败、可重试），
    // 绝不把"模型没写好"当成"这节课没内容"存进库。第二次只在任务末尾加一句，转写稿前缀不变，输入照样命中缓存。
    for attempt in 0..2 {
        let task_now = if attempt == 0 {
            task.clone()
        } else {
            format!("{task}\n\n（上一次没有交出完整讲义：{}。这节课有实际内容，请按上面的结构完整输出 sections、key_concepts、questions、recap。）", short_reason(&last_err))
        };
        let user = doc_task_extras(&doc, extras, &task_now);
        let raw = chat_fn(system_static(), &user)?;
        // 排查用：设了 TN_DUMP_AI_RAW 就无论成败都把模型原文落盘（配合 --run-analysis 复现）
        if std::env::var_os("TN_DUMP_AI_RAW").is_some() {
            eprintln!("[analysis] 精讲原文已存到 {}", dump_raw_output(&raw));
        }
        let n = raw.trim().chars().count();
        match parse_structure(&raw, cues) {
            // 短稿子（寒暄、调设备）给空讲义是正常的
            Ok(r) if !r.is_empty() || (!substantial && n <= 800) => return Ok(r),
            Ok(_) => {
                last_err = format!(
                    "模型输出了 {n} 字，但里面没有讲义内容（没有 sections / key_concepts / recap）；原文已存到 {}",
                    dump_raw_output(&raw)
                );
            }
            Err(e) => last_err = e,
        }
        eprintln!("[analysis] 精讲第 {} 次没成功：{}", attempt + 1, short_reason(&last_err));
    }
    Err(format!("精讲两次都没生成出来，这次结果不保存。{last_err}"))
}

/// 错误信息里给模型看的那一小段（不把落盘路径之类的东西塞进提示词）
fn short_reason(e: &str) -> String {
    e.split(['；', '\n']).next().unwrap_or(e).chars().take(80).collect()
}

/// 答疑（用户 2026-09）：输入是"标记段 + 上下文"的文稿，不是整篇稿子。
///
/// `doc` 由调用方（analysis_flow.rs）按标记拼好；这里只负责组装请求与解析。
/// `cues` 仍传整篇稿子：**时间戳吸附**要用它（否则模型给的毫秒数无处校验）。
pub fn build_qa_with(
    chat_fn: &ChatFn,
    doc: &str,
    cues: &[Cue],
    out: &str,
    extras: &str,
) -> Result<QaResult, String> {
    if doc.trim().is_empty() {
        return Err("还没有标记任何段落：先在字幕列表里点「☆」标出没听懂的地方".to_string());
    }
    let user = doc_task_extras(doc, extras, &prompt_qa_for(out));
    let raw = chat_fn(system_static(), &user)?;
    parse_qa(&raw, cues)
}

/// 知识点清单（一次调用，不分块 —— 它本来就是"提要"性质的产物）
pub fn build_concepts_with(
    chat_fn: &ChatFn,
    cues: &[Cue],
    out: &str,
    extras: &str,
) -> Result<ConceptsResult, String> {
    if cues.is_empty() {
        return Err("转写稿为空，无法生成知识点清单".to_string());
    }
    let user = doc_task_extras(&transcript_doc(cues), extras, &prompt_concepts_for(out));
    let raw = chat_fn(system_static(), &user)?;
    parse_concepts(&raw, cues)
}

/// 把「标记段 + 前后各 `ctx` 段上下文」渲染成答疑用的文稿。
///
/// 为什么带上下文：被标记的往往是一句话（甚至半句），单独发过去模型没法判断
/// 老师在讲什么；带前后各一段就足以还原语境，而且比整篇稿子便宜得多。
pub fn marks_doc(cues: &[Cue], marks: &[i64], ctx: usize) -> String {
    let mut out = String::new();
    let mut seen: Vec<usize> = Vec::new();
    for m in marks {
        let idx = *m as usize;
        if idx >= cues.len() {
            continue;
        }
        if seen.contains(&idx) {
            continue;
        }
        seen.push(idx);
        let lo = idx.saturating_sub(ctx);
        let hi = (idx + ctx + 1).min(cues.len());
        let mut ctx_lines: Vec<String> = Vec::new();
        for (i, c) in cues.iter().enumerate().take(hi).skip(lo) {
            if i == idx {
                continue;
            }
            ctx_lines.push(format!("[{}] {}", fmt_ms(c.start_ms), c.text.trim()));
        }
        out.push_str(&format!(
            "【标记】[{}] {}\n",
            fmt_ms(cues[idx].start_ms),
            cues[idx].text.trim()
        ));
        out.push_str(&format!("【上下文】{}\n\n", ctx_lines.join(" / ")));
    }
    out
}

// ---------------------------------------------------------------------------
// 原文版 = 目标语言版**逐条改写**（用户 2026-10-15）
//
// 用户原话：「摘要和原文的内容不太一致，有时候只有中文有更多内容，而原文可能就少一块」。
// 根因：原文版以前是**另一次独立生成**（同一份转写稿、换个"用原文写"的指令），
// 摘要还是分块各自生成再合并 —— AI 两次各写各的，条目多少、详略、取舍自然对不上。
//
// 现在：先有目标语言版，原文版拿它当底稿**逐条改写**成转写稿的语言；
// 而且不信任模型的"保证"——用 `merge_texts` 以目标版为骨架，只从模型输出里取文字：
// 结构、条目数、顺序、所有时间戳一律以目标版为准，对不上就判失败、不保存。
// 转写稿仍作为公共前缀（与其它分类逐字节相同 → 前缀缓存命中，输入几乎不花钱），
// 用来让模型写出老师原话里的术语，而不是从中文"回译"。
// ---------------------------------------------------------------------------

/// 原文版改写时**不许动**的字段（程序用的取值 / 本来就是原话）：一律沿用目标版。
/// type / tone 是精讲讲义里给界面用的块类型与提示框语气（2026-10-15 起），翻译了界面就认不出来了。
const ORIG_KEEP_KEYS: &[&str] = &["level", "point", "type", "tone"];

/// `lang`：转写稿语言的中文名（如「意大利语」）；不知道就传空串。
///
/// ⚠️ 2026-10-15 原文版改写关掉思考后真机：只说"转写稿本身的语言"时，模型把 10 个中文章节标题
/// **原样抄了回来**（判断不出该写成哪种语言）。所以知道语言时一定写明。
pub fn prompt_orig_rewrite(target_json: &str, lang: &str) -> String {
    let which = if lang.trim().is_empty() {
        "**转写稿本身的语言**（也就是老师上课说的语言）".to_string()
    } else {
        format!("**{lang}**（也就是转写稿本身的语言、老师上课说的语言；不要保留中文）")
    };
    format!(
        "下面是根据上面这份转写稿生成的分析结果（JSON）。请把其中**所有给人看的文字**改写成\
         {which}，得到与它一一对应的原文版。\n\
         硬性要求：\n\
         1. JSON 结构、字段名、数组里的条目数量与顺序**完全不变**：一条对一条，不增、不删、不合并、不拆分；\n\
         2. 所有数字字段（时间戳等）原样照抄；\n\
         3. 术语、人名、专有名词用转写稿里老师的原词（有权威写法清单时按清单写）；\n\
         4. 意思与原条目一致，不要补充原条目没有的内容，也不要省略；\n\
         5. 只输出 JSON，不要任何解释。\n\n\
         分析结果：\n{target_json}"
    )
}

/// 以 `target` 为骨架，只从 `rewritten` 里取**字符串**：
/// 对象逐字段对齐、数组长度必须相等、数字 / 布尔 / null 一律沿用 target（时间戳不许模型改）。
/// 模型漏掉字段时：目标版那个字段是空串就沿用，否则判失败（宁可不存，也不存半中半外的原文版）。
pub fn merge_texts(target: &serde_json::Value, rewritten: &serde_json::Value) -> Result<serde_json::Value, String> {
    use serde_json::Value;
    // 纯数据（数字 / 布尔 / null，或只装着它们的数组 —— 时间戳 refs_ms 就是这种）：
    // 整个沿用目标版，模型给了什么、给没给都不看
    fn is_data(v: &Value) -> bool {
        match v {
            Value::String(_) | Value::Object(_) => false,
            Value::Array(a) => a.iter().all(is_data),
            _ => true,
        }
    }
    if is_data(target) {
        return Ok(target.clone());
    }
    match (target, rewritten) {
        (Value::Object(t), Value::Object(r)) => {
            let mut out = serde_json::Map::new();
            for (k, tv) in t {
                let v = if ORIG_KEEP_KEYS.contains(&k.as_str()) || is_data(tv) {
                    tv.clone()
                } else {
                    match r.get(k) {
                        Some(rv) => merge_texts(tv, rv).map_err(|e| format!("{k}.{e}"))?,
                        None if matches!(tv, Value::String(s) if s.trim().is_empty()) => tv.clone(),
                        None if !matches!(tv, Value::String(_) | Value::Object(_) | Value::Array(_)) => tv.clone(),
                        None => return Err(format!("缺少字段 {k}")),
                    }
                };
                out.insert(k.clone(), v);
            }
            Ok(Value::Object(out))
        }
        (Value::Array(t), Value::Array(r)) => {
            if t.len() != r.len() {
                return Err(format!("条目数 {}（目标版是 {}）", r.len(), t.len()));
            }
            t.iter()
                .zip(r)
                .enumerate()
                .map(|(i, (a, b))| merge_texts(a, b).map_err(|e| format!("[{i}]{e}")))
                .collect::<Result<Vec<_>, _>>()
                .map(Value::Array)
        }
        (Value::String(_), Value::String(s)) => Ok(Value::String(s.clone())),
        (Value::String(_), other) => Err(format!("应为文字，模型给了 {other}")),
        (Value::Object(_), _) | (Value::Array(_), _) => Err("结构与目标版不同".to_string()),
        // 数字 / 布尔 / null：一律以目标版为准
        (t, _) => Ok(t.clone()),
    }
}

/// 原文版：把目标语言版逐条改写成转写稿的语言（一次调用）
/// 原文版里有多少条文字和目标版**一模一样**（= 没改写，原样抄回）：返回 (相同条数, 参与比较的条数)。
/// 只比较 ≥ 2 个字的文字字段，跳过不许改写的字段（ORIG_KEEP_KEYS）。
fn echo_stats(t: &serde_json::Value, m: &serde_json::Value) -> (usize, usize) {
    use serde_json::Value;
    match (t, m) {
        (Value::String(a), Value::String(b)) if a.trim().chars().count() >= 2 => {
            (usize::from(a.trim() == b.trim()), 1)
        }
        (Value::Array(x), Value::Array(y)) => x
            .iter()
            .zip(y)
            .map(|(a, b)| echo_stats(a, b))
            .fold((0, 0), |s, e| (s.0 + e.0, s.1 + e.1)),
        (Value::Object(x), Value::Object(y)) => x
            .iter()
            .filter(|(k, _)| !ORIG_KEEP_KEYS.contains(&k.as_str()))
            .filter_map(|(k, a)| y.get(k).map(|b| echo_stats(a, b)))
            .fold((0, 0), |s, e| (s.0 + e.0, s.1 + e.1)),
        _ => (0, 0),
    }
}

/// 原文版改写时，**一次调用**交给模型的目标版最多这么多字符（JSON 序列化后）。
///
/// 2026-11-25 用户两次遇到「精讲·原文：模型输出被截断（finish_reason=length）」，重试也没用：
/// 原文版改写关掉了思考、整篇一次输出，而中文译成意大利语要长约 2.3 倍（真机：摘要 6.8k 字符 → 15.6k）。
/// 两小时的课精讲有 1.4 万字符，原文版约 3 万多字符、近万 token，超过服务商在不思考模式下的单次输出上限 ——
/// 每次都截在同一个地方，所以重试必然失败。现在超过这个长度就**按小节分批改写再拼回**：
/// 每批约 4000 字符 → 原文约 9000 字符（约 3k token），远低于上限；每批照样逐条校验（merge_texts / echo_stats）。
/// 每批的转写稿前缀相同，输入照样命中缓存，多出来的主要是几次调用的往返时间。
pub const ORIG_PIECE_MAX_CHARS: usize = 4_000;

fn json_chars(v: &serde_json::Value) -> usize {
    serde_json::to_string(v).map(|s| s.chars().count()).unwrap_or(0)
}

/// 底稿里有没有给人看的字（没有就不用调模型）
fn has_text(v: &serde_json::Value) -> bool {
    match v {
        serde_json::Value::String(s) => !s.trim().is_empty(),
        serde_json::Value::Array(a) => a.iter().any(has_text),
        serde_json::Value::Object(o) => o.values().any(has_text),
        _ => false,
    }
}

pub fn build_orig_rewrite_with(
    chat_fn: &ChatFn,
    cues: &[Cue],
    target: &serde_json::Value,
    extras: &str,
    lang: &str,
) -> Result<serde_json::Value, String> {
    build_orig_rewrite_limit(chat_fn, cues, target, extras, lang, ORIG_PIECE_MAX_CHARS)
}

/// `max`：一次交给模型的目标版最多多少字符（测试里传小值走分批那条路）
pub fn build_orig_rewrite_limit(
    chat_fn: &ChatFn,
    cues: &[Cue],
    target: &serde_json::Value,
    extras: &str,
    lang: &str,
    max: usize,
) -> Result<serde_json::Value, String> {
    // 底稿里一个字都没有（空结果，比如这类内容里本来就没有可抽的东西）：没东西可改写，
    // 直接沿用、不调模型（2026-10-15 真机：精讲底稿是 {} 时照样调了一次模型，白花一次钱）
    if !has_text(target) {
        return Ok(target.clone());
    }
    // 数组交给模型前会包成 {"items": [...]}（见 rewrite_piece），多出约 12 个字符：预算里先扣掉
    let budget = if target.is_array() { max.saturating_sub(12) } else { max };
    if json_chars(target) <= budget {
        return rewrite_piece(chat_fn, cues, target, extras, lang);
    }
    use serde_json::Value;
    match target {
        // 数组（章节、或拆下来的小节 / 内容块）：相邻几条凑一批、每批不超过 max；单条就超长的再往里拆
        Value::Array(items) => {
            let mut out: Vec<Value> = Vec::with_capacity(items.len());
            let mut batch: Vec<Value> = Vec::new();
            let mut size = 0usize;
            let flush = |batch: &mut Vec<Value>, out: &mut Vec<Value>| -> Result<(), String> {
                if batch.is_empty() {
                    return Ok(());
                }
                let piece = Value::Array(std::mem::take(batch));
                match build_orig_rewrite_limit(chat_fn, cues, &piece, extras, lang, max)? {
                    Value::Array(done) => out.extend(done),
                    other => return Err(format!("原文版分批改写交回的不是列表：{}", truncate(&other.to_string(), 80))),
                }
                Ok(())
            };
            for it in items {
                let n = json_chars(it) + 1; // 每条后面的逗号也算进去（外面的方括号在 budget 里扣过了）
                if n > budget {
                    flush(&mut batch, &mut out)?;
                    size = 0;
                    out.push(build_orig_rewrite_limit(chat_fn, cues, it, extras, lang, max)?);
                    continue;
                }
                if size + n > budget {
                    flush(&mut batch, &mut out)?;
                    size = 0;
                }
                batch.push(it.clone());
                size += n;
            }
            flush(&mut batch, &mut out)?;
            Ok(Value::Array(out))
        }
        // 对象（精讲讲义 / 一个小节）：长的数组字段（sections、blocks…）单独拆出去分批，
        // 剩下的骨架（标题、导读、核心概念、思考题、回顾…）一次改写；最后按原来的字段拼回
        Value::Object(map) => {
            let big: Vec<String> = map
                .iter()
                .filter(|(_, v)| v.is_array() && json_chars(v) > max / 4)
                .map(|(k, _)| k.clone())
                .collect();
            if big.is_empty() {
                // 没有可拆的长列表（比如一个特别长的段落）：只能整块交（极少见）
                return rewrite_piece(chat_fn, cues, target, extras, lang);
            }
            let mut skeleton = map.clone();
            for k in &big {
                skeleton.insert(k.clone(), Value::Array(Vec::new()));
            }
            let skeleton = Value::Object(skeleton);
            let mut done = if has_text(&skeleton) {
                build_orig_rewrite_limit(chat_fn, cues, &skeleton, extras, lang, max)?
            } else {
                skeleton
            };
            for k in &big {
                eprintln!("[analysis] 原文版改写：「{k}」较长（{} 字符），分批改写", json_chars(&map[k]));
                let part = build_orig_rewrite_limit(chat_fn, cues, &map[k], extras, lang, max)?;
                if let Value::Object(o) = &mut done {
                    o.insert(k.clone(), part);
                }
            }
            Ok(done)
        }
        _ => rewrite_piece(chat_fn, cues, target, extras, lang),
    }
}

/// 一次调用改写一块（原来的整篇改写逻辑，原样保留）：交回来逐条对齐、检查是不是原样抄回，不对就带原因再试一次
fn rewrite_piece(
    chat_fn: &ChatFn,
    cues: &[Cue],
    target: &serde_json::Value,
    extras: &str,
    lang: &str,
) -> Result<serde_json::Value, String> {
    // 底稿是裸数组（章节）：包成 {"items": [...]} 再给模型。JSON 输出模式只认对象 ——
    // 2026-10-15 关掉思考后真机：直接给数组，模型交回来的是一串首尾相连的对象（`{…}{…}{…}`，不是合法 JSON），
    // 两次都失败。包一层后它照着对象的形状写，下面再拆开。
    let wrapped;
    let shown = if target.is_array() {
        wrapped = serde_json::json!({ "items": target });
        &wrapped
    } else {
        target
    };
    let task = prompt_orig_rewrite(&serde_json::to_string(shown).map_err(|e| e.to_string())?, lang);
    let doc = transcript_doc(cues);
    let mut last_err = String::new();
    // 最多两次（2026-10-15）：精讲改成讲义后结构又长又深（几十个块），模型偶尔漏一条 / 并掉两条；
    // 第二次把"哪里对不上"告诉它。改动只在任务那一侧，转写稿前缀不变，输入照样命中缓存。
    for attempt in 0..2 {
        let task_now = if attempt == 0 {
            task.clone()
        } else {
            format!("{task}\n\n（上一次的结果与目标版对不上：{last_err}。请严格一条对一条，不增、不删、不合并。）")
        };
        let user = doc_task_extras(&doc, extras, &task_now);
        let raw = chat_fn(system_static(), &user)?;
        let mut v = match extract_json(&raw) {
            Ok(v) => v,
            Err(e) => {
                last_err = e;
                continue;
            }
        };
        // 底稿是数组（章节）：拆开上面包的那层 {"items": [...]}（模型换了键名也认第一个数组）
        if target.is_array() {
            if let Some(arr) = v
                .get("items")
                .filter(|x| x.is_array())
                .or_else(|| v.as_object().and_then(|o| o.values().find(|x| x.is_array())))
                .cloned()
            {
                v = arr;
            }
        }
        match merge_texts(target, &v) {
            // 结构对上了，但大部分文字和目标版一模一样 = 没改写（关思考后真机见过：中文原样抄回）
            Ok(m) => {
                let (same, total) = echo_stats(target, &m);
                if total >= 2 && same * 10 >= total * 6 {
                    last_err = format!("没有改写成原文，{same}/{total} 条原样抄回了目标版的文字");
                } else {
                    return Ok(m);
                }
            }
            Err(e) => last_err = e,
        }
    }
    Err(format!("原文版与目标版对不上（{last_err}），这次结果不保存"))
}

/// 稿子不超过这么多字：摘要**一次调用**整节课出（超过才分块 + 合并）。
///
/// 为什么改（用户 2026-10-15 "全部一起太烧钱了"）：原来一律按 6000 字分块 —— 一节 35 分钟、1.6 万字的课
/// 要 5 次调用（4 块 + 合并），真机日志里摘要一项就占了整次生成约 3 万输出 token（总共 8 万）；
/// 而且分块调用的数据各不相同，**吃不到**转写稿的前缀缓存。6 万字约是两个多小时的课，
/// 对 DeepSeek 的上下文来说一次读完没有压力，与精讲、知识点用的是同一份稿子 → 输入照样命中缓存。
pub const SUMMARY_WHOLE_MAX_CHARS: usize = 60_000;

pub fn build_summary_with(chat_fn: &ChatFn, cues: &[Cue], out: &str, extras: &str) -> Result<SummaryResult, String> {
    build_summary_limit(chat_fn, cues, out, extras, SUMMARY_WHOLE_MAX_CHARS)
}

/// `whole_max`：稿子不超过这么多字就一次调用出整节摘要；超过才分块 + 合并（测试里传 0 走分块那条路）
pub fn build_summary_limit(
    chat_fn: &ChatFn,
    cues: &[Cue],
    out: &str,
    extras: &str,
    whole_max: usize,
) -> Result<SummaryResult, String> {
    let total: usize = cues.iter().map(|c| c.text.chars().count()).sum();
    if !cues.is_empty() && total <= whole_max {
        let user = doc_task_extras(&transcript_doc(cues), extras, &prompt_summary_whole_for(out));
        // 解析失败、或有实际内容的课却一条要点都没有（JSON 输出模式偶尔交空，见 build_structure_with）
        // → 再试一次；API 层面的失败 chat_fn 自己会重试
        let mut last_err = String::new();
        for _ in 0..2 {
            let raw = chat_fn(system_static(), &user)?;
            match parse_summary_merge(&raw, cues) {
                Ok(r) if !r.points.is_empty() || total < 1500 => return Ok(r),
                Ok(_) => last_err = format!("模型没有给出任何要点（原文已存到 {}）", dump_raw_output(&raw)),
                Err(e) => last_err = e,
            }
        }
        return Err(format!("摘要两次都没生成出来，这次结果不保存：{last_err}"));
    }
    let chunks = chunk_cues(cues, 6000);    if chunks.is_empty() {
        return Err("转写稿为空，无法生成摘要".to_string());
    }

    let task_chunk = prompt_summary_chunk_for(out);
    let mut partials: Vec<SummaryResult> = Vec::new();
    let mut errors: Vec<String> = Vec::new();

    for (i, ch) in chunks.iter().enumerate() {
        // 段号属于"每次都会变"的东西 → 放在任务那一侧，
        // 数据侧（转写稿本身）保持和其它调用一致的渲染方式
        let task = format!(
            "{task_chunk}\n\n（本次分析的是第 {}/{} 段）",
            i + 1,
            chunks.len()
        );
        let user = doc_task_extras(&transcript_doc(ch), extras, &task);
        match chat_fn(system_static(), &user).and_then(|raw| parse_summary_chunk(&raw, ch)) {
            Ok(r) => partials.push(r),
            Err(e) => errors.push(format!("第 {} 段失败：{e}", i + 1)),
        }
    }

    if partials.is_empty() {
        return Err(format!("所有分段都失败了。{}", errors.join(" | ")));
    }

    // 单块直接返回（不必再花一次调用去"合并"自己）
    if partials.len() == 1 {
        let mut r = partials.remove(0);
        r.emphasis = Vec::new();
        return Ok(r);
    }

    let joined = partials
        .iter()
        .enumerate()
        .map(|(i, p)| {
            let pts = p
                .points
                .iter()
                .map(|x| {
                    let refs = x
                        .refs_ms
                        .iter()
                        .map(|m| fmt_ms(*m))
                        .collect::<Vec<_>>()
                        .join(",");
                    format!("- [{}] {}", refs, x.text)
                })
                .collect::<Vec<_>>()
                .join("\n");
            format!("## 第 {} 段\n{}\n", i + 1, pts)
        })
        .collect::<Vec<_>>()
        .join("\n");

    // 合并阶段同样"数据在前、任务在后"：分段要点是大块数据，任务指令钉在末尾
    let user = doc_task_extras(&joined, extras, &prompt_summary_merge_for(out));
    match chat_fn(system_static(), &user).and_then(|raw| parse_summary_merge(&raw, cues)) {
        Ok(r) => Ok(r),
        Err(e) => {
            // 合并失败也要给用户东西：退回"分段要点拼起来"，并说明合并失败
            errors.push(format!("合并阶段失败：{e}"));
            Ok(SummaryResult {
                overview: format!("（合并失败，以下是分段要点；{}）", errors.join(" | ")),
                points: partials.into_iter().flat_map(|p| p.points).collect(),
                emphasis: Vec::new(),
            })
        }
    }
}

/// 供前端显示：把毫秒格式化成 mm:ss
pub fn format_ms(ms: u64) -> String {
    fmt_ms(ms)
}

#[cfg(test)]
mod tests {
    use super::*;

    // ---- 原文版 = 目标版逐条改写（用户 2026-10-15：原文版比中文版少一块）----

    #[test]
    fn orig_rewrite_keeps_structure_and_timestamps_from_target() {
        let target = serde_json::json!({
            "overview": "这节课讲宫廷爱情。",
            "points": [{"text": "宫廷爱情的定义", "refs_ms": [1000, 5000]},
                       {"text": "安德烈亚斯的手册", "refs_ms": [60000]}],
            "emphasis": []
        });
        // 模型改写了文字，但**偷偷改了时间戳**、还多给了一个字段
        let rewritten = serde_json::json!({
            "overview": "La lezione parla di amor cortese.",
            "points": [{"text": "Definizione di amor cortese", "refs_ms": [9999]},
                       {"text": "Il manuale di Andrea Cappellano", "refs_ms": [60000]}],
            "emphasis": [],
            "extra": "x"
        });
        let m = merge_texts(&target, &rewritten).expect("应能合并");
        assert_eq!(m["overview"], "La lezione parla di amor cortese.");
        assert_eq!(m["points"][0]["text"], "Definizione di amor cortese");
        assert_eq!(m["points"][0]["refs_ms"], serde_json::json!([1000, 5000]), "时间戳必须沿用目标版");
        assert!(m.get("extra").is_none(), "目标版没有的字段不收");
    }

    #[test]
    fn orig_rewrite_rejects_missing_or_extra_items() {
        let target = serde_json::json!({"points": [{"text": "一", "refs_ms": []}, {"text": "二", "refs_ms": []}]});
        // 少了一条 → 就是用户看到的"原文版少一块"，必须拒收
        let short = serde_json::json!({"points": [{"text": "uno", "refs_ms": []}]});
        assert!(merge_texts(&target, &short).is_err());
        let long = serde_json::json!({"points": [{"text": "uno"}, {"text": "due"}, {"text": "tre"}]});
        assert!(merge_texts(&target, &long).is_err());
        // 漏掉非空文字字段 → 拒收（不存半中半外的原文版）
        let missing = serde_json::json!({"points": [{"refs_ms": []}, {"text": "due"}]});
        assert!(merge_texts(&target, &missing).is_err());
    }

    #[test]
    fn orig_rewrite_keeps_protected_fields() {
        let target = serde_json::json!({"items": [{"name": "导数", "level": "重点", "point": "原话", "refs_ms": [3]}]});
        let rewritten = serde_json::json!({"items": [{"name": "Derivata", "level": "importante", "point": "frase", "refs_ms": [3]}]});
        let m = merge_texts(&target, &rewritten).unwrap();
        assert_eq!(m["items"][0]["name"], "Derivata");
        assert_eq!(m["items"][0]["level"], "重点", "level 是界面按它上色的取值，不许翻译");
        assert_eq!(m["items"][0]["point"], "原话");
    }

    // ---- 精讲 v2：讲义（用户 2026-10-15："全是步骤没有讲解"）----

    /// 讲义的完整解析：各类内容块、条目近义字段、表格对齐、时间戳吸附
    #[test]
    fn lesson_parses_blocks_and_normalizes() {
        let cues = cues();
        let raw = r#"{"title":"电信系统基础","subtitle":"一句话","intro":"导读",
          "sections":[{"heading":"核心概念","refs_ms":[99999],"blocks":[
            {"type":"para","text":"讲解。"},
            {"type":"callout","tone":"weird","label":"考点","text":"会考"},
            {"type":"steps","items":[{"title":"信源","text":"产生信息"},{"title":"","text":""}]},
            {"type":"table","headers":["对比项","A","B"],"rows":[["介质","铜缆"],["", "", ""]]},
            {"type":"timeline","items":[{"date":"1054","event":"东西教会分裂","text":"影响"}]},
            {"type":"concepts","items":[{"term":"换能器","definition":"转换装置"}]},
            {"type":"list","items":["一","",{"text":"二"}]},
            {"type":"formula","label":"IF","text":"=IF(B2=0,\"\",D2)","note":"去前导零"},
            {"type":"mystery","text":"当段落"},
            {"type":"steps","items":[]}]},
           {"heading":"空节","blocks":[{"type":"para","text":""}]}],
          "key_concepts":[{"term":"信道","def":"通道","refs_ms":[1]},{"term":""}],
          "questions":[{"q":"为什么？","hint":"想想","answer":"因为"},{"q":""}],
          "recap":[{"title":"","text":"只有一句"}]}"#;
        let r = parse_structure(raw, &cues).unwrap();
        assert_eq!(r.title, "电信系统基础");
        assert_eq!(r.sections.len(), 1, "没有内容块的节要丢掉");
        let b = &r.sections[0].blocks;
        let kinds: Vec<&str> = b.iter().map(|x| x.kind.as_str()).collect();
        assert_eq!(kinds, ["para", "callout", "steps", "table", "timeline", "concepts", "list", "formula", "para"]);
        assert_eq!(b[1].tone, "key", "不认识的语气回落到 key");
        assert_eq!(b[2].items.len(), 1, "空步骤丢掉");
        assert_eq!(b[3].rows, vec![vec!["介质".to_string(), "铜缆".into(), "".into()]], "补齐格子、丢空行");
        assert_eq!((b[4].items[0].time.as_str(), b[4].items[0].title.as_str()), ("1054", "东西教会分裂"));
        assert_eq!((b[5].items[0].title.as_str(), b[5].items[0].text.as_str()), ("换能器", "转换装置"));
        assert_eq!(b[6].items.len(), 2);
        assert_eq!(b[7].text, "=IF(B2=0,\"\",D2)");
        let all: Vec<u64> = cues.iter().map(|c| c.start_ms).collect();
        assert!(all.contains(&r.sections[0].refs_ms[0]), "节的出处必须吸附到真实时间点");
        assert_eq!(r.key_concepts.len(), 1);
        assert_eq!(r.questions.len(), 1);
        assert_eq!((r.recap[0].title.as_str(), r.recap[0].text.as_str()), ("只有一句", ""));
        assert!(!r.is_empty());
        // 新结果只写 v2 字段：旧字段为空时不落库，前端据此分辨新旧版
        let v = serde_json::to_value(&r).unwrap();
        assert!(v.get("flows").is_none() && v.get("sections").is_some());
    }

    /// 稿子里没有课程内容：只有客套标题的"空讲义"按空结果算（不是失败）；非 JSON 才报错
    #[test]
    fn lesson_without_body_is_empty_not_error() {
        let r = parse_structure(r#"{"title":"课前调试","sections":[],"questions":[{"q":"?"}]}"#, &cues()).unwrap();
        assert!(r.is_empty() && r.title.is_empty() && r.questions.is_empty());
        assert!(parse_structure("不是 JSON", &cues()).is_err());
        // 库里的旧版精讲（v1）照常能读
        let old: StructureResult =
            serde_json::from_str(r#"{"flows":[{"title":"流程","steps":[{"text":"一"}]}],"comparisons":[],"highlights":[]}"#).unwrap();
        assert_eq!(old.flows.len(), 1);
        assert!(!old.is_empty());
    }

    /// 讲义的原文版：块类型 / 提示框语气不许被翻译（界面按它们渲染），其它文字照常改写
    #[test]
    fn orig_rewrite_keeps_lesson_block_types() {
        let target = serde_json::json!({"sections": [{"heading": "概念", "refs_ms": [3],
            "blocks": [{"type": "callout", "tone": "warn", "label": "注意", "text": "易错"},
                       {"type": "table", "headers": ["项", "值"], "rows": [["甲", "乙"]]}]}]});
        let rewritten = serde_json::json!({"sections": [{"heading": "Concetto", "refs_ms": [9],
            "blocks": [{"type": "riquadro", "tone": "attenzione", "label": "Nota", "text": "Errore comune"},
                       {"type": "tabella", "headers": ["Voce", "Valore"], "rows": [["A", "B"]]}]}]});
        let m = merge_texts(&target, &rewritten).unwrap();
        let b = &m["sections"][0]["blocks"];
        assert_eq!((b[0]["type"].as_str(), b[0]["tone"].as_str()), (Some("callout"), Some("warn")));
        assert_eq!(b[0]["label"], "Nota");
        assert_eq!(b[1]["type"], "table");
        assert_eq!(b[1]["rows"][0][1], "B", "表格格子是文字，要改写");
        assert_eq!(m["sections"][0]["refs_ms"][0], 3, "时间戳以目标版为准");
    }

    /// 原文版第一次对不上 → 带着原因再试一次；两次都对不上才报错（不存半截原文版）
    #[test]
    fn orig_rewrite_retries_once_on_mismatch() {
        let cues = cues();
        let target = serde_json::json!({"points": [{"text": "一"}, {"text": "二"}]});
        let n = std::cell::Cell::new(0);
        let flaky = |_s: &str, u: &str| -> Result<String, String> {
            n.set(n.get() + 1);
            Ok(if n.get() == 1 {
                r#"{"points":[{"text":"uno"}]}"#.into()
            } else {
                assert!(u.contains("对不上"), "第二次要把失败原因告诉模型");
                r#"{"points":[{"text":"uno"},{"text":"due"}]}"#.into()
            })
        };
        let m = build_orig_rewrite_with(&flaky, &cues, &target, "", "").unwrap();
        assert_eq!((n.get(), m["points"][1]["text"].as_str()), (2, Some("due")));

        let n2 = std::cell::Cell::new(0);
        let bad = |_s: &str, _u: &str| -> Result<String, String> {
            n2.set(n2.get() + 1);
            Ok(r#"{"points":[]}"#.into())
        };
        assert!(build_orig_rewrite_with(&bad, &cues, &target, "", "").is_err());
        assert_eq!(n2.get(), 2, "最多两次，不能无限重试花钱");

        // 底稿是裸数组（章节）：给模型的是 {"items": [...]}（JSON 输出模式只认对象），交回来再拆开
        let chapters = serde_json::json!([{"start_ms": 0, "title": "开场", "note": "点名"}]);
        let saw_wrap = std::cell::Cell::new(false);
        let wrap_stub = |_s: &str, u: &str| -> Result<String, String> {
            saw_wrap.set(u.contains(r#"{"items":[{"#));
            Ok(r#"{"items":[{"start_ms":0,"title":"Apertura","note":"Appello"}]}"#.into())
        };
        let m = build_orig_rewrite_with(&wrap_stub, &cues, &chapters, "", "意大利语").unwrap();
        assert!(saw_wrap.get(), "数组底稿要包成对象再给模型");
        assert!(prompt_orig_rewrite("{}", "意大利语").contains("**意大利语**"), "知道语言时要写明");

        // 结构对上了但中文原样抄回 = 没改写：再试一次，两次都这样就报错（真机关思考后见过）
        let target2 = serde_json::json!({"points": [{"text": "课堂点名"}, {"text": "人口增长的原因"}]});
        let n3 = std::cell::Cell::new(0);
        let echo = |_s: &str, _u: &str| -> Result<String, String> {
            n3.set(n3.get() + 1);
            Ok(r#"{"points":[{"text":"课堂点名"},{"text":"人口增长的原因"}]}"#.into())
        };
        let e = build_orig_rewrite_with(&echo, &cues, &target2, "", "意大利语").unwrap_err();
        assert!(e.contains("原样抄回"), "{e}");
        assert_eq!(n3.get(), 2);
        assert_eq!((m[0]["title"].as_str(), m[0]["start_ms"].as_u64()), (Some("Apertura"), Some(0)));

        // 底稿一个字都没有（空结果）：没东西可改写，不该调模型
        let boom = |_s: &str, _u: &str| -> Result<String, String> { panic!("底稿是空的，不该调模型") };
        for empty in [serde_json::json!({}), serde_json::json!({"points": [], "overview": " "})] {
            assert_eq!(build_orig_rewrite_with(&boom, &cues, &empty, "", "").unwrap(), empty);
        }
    }

    /// 假"翻译"：从提示词里取出要改写的 JSON，把每个字符串前面加 "IT "，原样交回（数字不动）
    fn fake_translate(u: &str) -> (String, usize) {
        fn tr(v: &serde_json::Value) -> serde_json::Value {
            match v {
                serde_json::Value::String(s) => serde_json::Value::String(format!("IT {s}")),
                serde_json::Value::Array(a) => serde_json::Value::Array(a.iter().map(tr).collect()),
                serde_json::Value::Object(o) => {
                    serde_json::Value::Object(o.iter().map(|(k, v)| (k.clone(), tr(v))).collect())
                }
                other => other.clone(),
            }
        }
        let at = u.rfind("分析结果：\n").expect("提示词里要有分析结果");
        let body = u[at + "分析结果：\n".len()..].trim();
        let v: serde_json::Value = serde_json::from_str(body).expect("交给模型的是合法 JSON");
        (tr(&v).to_string(), body.chars().count())
    }

    fn assert_all_translated(src: &serde_json::Value, got: &serde_json::Value) {
        match (src, got) {
            (serde_json::Value::String(a), serde_json::Value::String(b)) => {
                if !a.trim().is_empty() {
                    assert_eq!(b, &format!("IT {a}"));
                }
            }
            (serde_json::Value::Array(a), serde_json::Value::Array(b)) => {
                assert_eq!(a.len(), b.len(), "条目数要一致");
                a.iter().zip(b).for_each(|(x, y)| assert_all_translated(x, y));
            }
            (serde_json::Value::Object(a), serde_json::Value::Object(b)) => {
                assert_eq!(a.len(), b.len(), "字段要一致");
                for (k, x) in a {
                    if ORIG_KEEP_KEYS.contains(&k.as_str()) {
                        assert_eq!(x, &b[k], "受保护字段（{k}）沿用目标版");
                    } else {
                        assert_all_translated(x, &b[k]);
                    }
                }
            }
            (x, y) => assert_eq!(x, y, "数字 / 时间戳原样照抄"),
        }
    }

    /// 2026-11-25 用户：两小时的课「精讲·原文」总是被截断（finish_reason=length），重试也没用。
    /// 原文版改写现在超过上限就按小节分批：每次交给模型的都不超过上限；拼回来与目标版逐条对应、时间戳不变；
    /// 一个特别长的小节再往里拆到内容块；短的照旧一次调用。
    #[test]
    fn long_orig_rewrite_is_split_into_pieces() {
        let cues = cues();
        let para = "这一段讲的是课堂里的一个重要概念，老师举了好几个例子来说明它为什么重要。".repeat(3);
        let sec = |i: usize, blocks: usize| {
            serde_json::json!({
                "heading": format!("第 {i} 节的小标题"), "refs_ms": [i * 1000],
                "blocks": (0..blocks).map(|b| serde_json::json!({"type": "para", "text": format!("{para}（{i}-{b}）")})).collect::<Vec<_>>()
            })
        };
        let mut sections: Vec<serde_json::Value> = (1..=6).map(|i| sec(i, 2)).collect();
        sections.push(sec(7, 12)); // 一个特别长的小节
        let target = serde_json::json!({
            "title": "讲义标题", "subtitle": "副标题", "intro": "导读：这节课的主线。",
            "sections": sections,
            "key_concepts": [{"term": "概念甲", "def": "它的定义", "refs_ms": [5]}],
            "questions": [{"q": "为什么？", "hint": "想一想", "answer": "因为如此"}],
            "recap": [{"title": "要点", "text": "说明文字", "refs_ms": [7]}]
        });
        let max = 700;
        assert!(json_chars(&target) > max * 4, "测试底稿要足够长");
        let calls = std::cell::Cell::new(0);
        let biggest = std::cell::Cell::new(0);
        let stub = |_s: &str, u: &str| -> Result<String, String> {
            let (out, n) = fake_translate(u);
            calls.set(calls.get() + 1);
            biggest.set(biggest.get().max(n));
            Ok(out)
        };
        let m = build_orig_rewrite_limit(&stub, &cues, &target, "", "意大利语", max).unwrap();
        assert!(calls.get() >= 4, "长讲义要分成多次调用（实得 {} 次）", calls.get());
        assert!(biggest.get() <= max, "每次交给模型的不超过上限（最大一次 {} 字符）", biggest.get());
        assert_all_translated(&target, &m);
        assert_eq!(m["sections"][6]["blocks"].as_array().unwrap().len(), 12, "长小节拆开后条目数不变");
        assert_eq!(m["sections"][3]["refs_ms"][0], 4000);

        // 短的照旧一次调用（行为与原来一致）
        let short = serde_json::json!({"points": [{"text": "一条要点"}, {"text": "第二条要点"}]});
        calls.set(0);
        let m2 = build_orig_rewrite_with(&stub, &cues, &short, "", "意大利语").unwrap();
        assert_eq!(calls.get(), 1);
        assert_all_translated(&short, &m2);

        // 某一批两次都对不上 → 整个原文版报错（不存半截）
        let bad_after = std::cell::Cell::new(0);
        let flaky = |_s: &str, u: &str| -> Result<String, String> {
            bad_after.set(bad_after.get() + 1);
            if bad_after.get() >= 3 {
                Ok(r#"{"items":[]}"#.into())
            } else {
                Ok(fake_translate(u).0)
            }
        };
        assert!(build_orig_rewrite_limit(&flaky, &cues, &target, "", "意大利语", max).is_err());
    }

    /// 2026-10-15 真机：一节有实际内容的课拿到空讲义并存进了库（界面显示"没有可讲解的内容"）。
    /// 现在：空讲义自动再试一次（第二次提示词里带原因）；两次都空才报错；短稿子给空讲义仍是正常结果。
    #[test]
    fn empty_lesson_on_real_lecture_retries_then_fails() {
        let long: Vec<Cue> = (0..40)
            .map(|i| Cue {
                index: i,
                start_ms: i as u64 * 10_000,
                end_ms: i as u64 * 10_000 + 9_000,
                text: "la crescita demografica dipende dal miglioramento alimentare".into(),
            })
            .collect();
        let good = r#"{"title":"人口增长","sections":[{"heading":"原因","refs_ms":[0],"blocks":[{"type":"para","text":"讲解"}]}]}"#;
        let n = std::cell::Cell::new(0);
        let flaky = |_s: &str, u: &str| -> Result<String, String> {
            n.set(n.get() + 1);
            if n.get() == 1 {
                return Ok("{}".into());
            }
            assert!(u.contains("上一次没有交出完整讲义"), "第二次要告诉模型上次的问题");
            Ok(good.into())
        };
        let r = build_structure_with(&flaky, &long, "中文", "").unwrap();
        assert_eq!((n.get(), r.sections.len()), (2, 1));

        let n2 = std::cell::Cell::new(0);
        let empty = |_s: &str, _u: &str| -> Result<String, String> {
            n2.set(n2.get() + 1);
            Ok(r#"{"title":"只有标题","sections":[]}"#.into())
        };
        let e = build_structure_with(&empty, &long, "中文", "").unwrap_err();
        assert!(e.contains("两次"), "{e}");
        assert_eq!(n2.get(), 2, "最多两次，不能无限重试花钱");

        // 非 JSON 也算一次失败、再试一次
        let n4 = std::cell::Cell::new(0);
        let junk_then_good = |_s: &str, _u: &str| -> Result<String, String> {
            n4.set(n4.get() + 1);
            Ok(if n4.get() == 1 { "不是 JSON".into() } else { good.into() })
        };
        assert_eq!(build_structure_with(&junk_then_good, &long, "中文", "").unwrap().sections.len(), 1);

        // 短稿子（只有寒暄）给空讲义是正常结果：不重试、不报错
        let n3 = std::cell::Cell::new(0);
        let short_empty = |_s: &str, _u: &str| -> Result<String, String> {
            n3.set(n3.get() + 1);
            Ok("{}".into())
        };
        assert!(build_structure_with(&short_empty, &cues(), "中文", "").unwrap().is_empty());
        assert_eq!(n3.get(), 1);
    }

    /// 只有精讲的提示词版本变了：其它分类的缓存键必须不变（否则「补生成」会把全部分类重跑一遍）
    #[test]
    fn only_changed_kinds_get_a_new_prompt_version() {
        // 提示词没改的分类：缓存键不变（否则「补生成」会把它们全部重跑一遍、白花钱）
        for k in [AnalysisKind::Chapters, AnalysisKind::Glossary, AnalysisKind::Concepts, AnalysisKind::Qa] {
            assert_eq!(prompt_version_for(k), PROMPT_VERSION, "{k:?}");
        }
        // 改过提示词的两类（精讲 → 讲义；摘要 → 整节一次出）：各带自己的版本
        assert!(prompt_version_for(AnalysisKind::Structure).contains(STRUCTURE_PROMPT_VERSION));
        assert!(prompt_version_for(AnalysisKind::Summary).contains(SUMMARY_PROMPT_VERSION));
        assert_ne!(prompt_version_for(AnalysisKind::Structure), prompt_version_for(AnalysisKind::Summary));
    }

    // ---- 思考档位路由（用户 2026-09 新增设置项）---------------------------
    //
    // 这组测试的价值：把"哪一类该用哪一档"钉死。它是**成本与质量的唯一开关**，
    // 以后谁想改路由，必须先改测试 —— 而改测试时就会看到上面那张实测表。

    #[test]
    fn auto_downgrades_only_measured_kinds() {
        // 章节：实测 low 与 high 同级 → auto 走 low；关思考会出错目录，所以不能再往下降
        let p = resolve_effort("auto", AnalysisKind::Chapters);
        assert_eq!(p.reasoning_effort, Some("low"), "章节应当走 low");
        assert!(!p.disable_thinking, "章节关思考实测会错（只剩 1 条 / 后半节没章节）");
        // 没实测过的一律保持标准档 —— auto 只省钱、不冒险
        for k in [AnalysisKind::Summary, AnalysisKind::Structure] {
            let p = resolve_effort("auto", k);
            assert_eq!(p.reasoning_effort, Some("high"), "{k:?} 应当保持 high");
        }
    }

    #[test]
    fn explicit_levels_beat_auto_routing() {
        // 用户显式选的档位必须压过 auto 的路由（否则设置项是假的）
        for k in [AnalysisKind::Chapters, AnalysisKind::Summary, AnalysisKind::Structure] {
            assert_eq!(resolve_effort("high", k).reasoning_effort, Some("high"));
            assert_eq!(resolve_effort("max", k).reasoning_effort, Some("max"));
            assert_eq!(resolve_effort("low", k).reasoning_effort, Some("low"));
        }
        // 越界值 → 回落 auto（与设置层"读不到就回落默认"的策略一致）
        assert_eq!(
            resolve_effort("乱写的", AnalysisKind::Chapters).reasoning_effort,
            Some("low")
        );
    }

    /// 术语表 / 知识点：不管设置里是哪一档都不思考（用户 2026-10-15 决定，依据 resolve_effort 上的第二张实测表）
    #[test]
    fn glossary_and_concepts_never_think() {
        for setting in ["auto", "low", "high", "max", "off", "乱写的"] {
            for k in [AnalysisKind::Glossary, AnalysisKind::Concepts] {
                let p = resolve_effort(setting, k);
                assert!(p.disable_thinking && p.reasoning_effort.is_none(), "{setting} / {k:?}");
                assert_eq!(p.tag(), "off");
            }
        }
    }

    #[test]
    fn off_disables_thinking_without_effort_param() {
        // 关闭思考：只发 thinking=disabled，不发 effort（两者同时发语义冲突）
        let p = resolve_effort("off", AnalysisKind::Chapters);
        assert!(p.disable_thinking);
        assert_eq!(p.reasoning_effort, None);
        assert_eq!(p.tag(), "off");
    }

    #[test]
    fn effort_tag_is_resolved_value_not_raw_setting() {
        // 缓存键用的是 tag：auto 与 low 在章节上解析结果相同 → tag 必须相同，
        // 否则用户把设置从 auto 改成 low 会让缓存白白失效
        assert_eq!(
            resolve_effort("auto", AnalysisKind::Chapters).tag(),
            resolve_effort("low", AnalysisKind::Chapters).tag()
        );
        // 而真正不同的档位必须给出不同的 tag（否则缓存键区分不出来）
        assert_ne!(
            resolve_effort("low", AnalysisKind::Chapters).tag(),
            resolve_effort("high", AnalysisKind::Chapters).tag()
        );
    }

    #[test]
    fn thinking_params_only_sent_to_deepseek_like_endpoints() {
        let mk = |base: &str, model: &str| AiConfig {
            api_key: "k".into(),
            base_url: base.into(),
            model: model.into(),
            thinking: "auto".into(),
        };
        assert!(supports_thinking_params(&mk("https://api.deepseek.com/v1", "deepseek-flash")));
        // 模型名像 DeepSeek、地址是自建网关 → 也发（one-api 这类场景）
        assert!(supports_thinking_params(&mk("http://127.0.0.1:8000/v1", "deepseek-chat")));
        // 完全无关的服务商 → 一个参数都不发，宁可不省钱也不能让请求 400
        assert!(!supports_thinking_params(&mk("https://api.openai.com/v1", "gpt-4o")));
    }

    #[test]
    fn max_tokens_must_not_starve_long_outputs() {
        // 这条是"墓碑"测试：max_tokens 曾经按分类给到 4000/8000，
        // 结果真机上输出最长的两类（术语表/精讲）开始报"没有可解析的 JSON"，
        // 而原始输出是中途断掉的 JSON。现在**不再发送**这个参数。
        // 若将来有人恢复它，必须同时保证：给得足够大 + finish_reason=length 明确报错。
        let cfg = AiConfig {
            api_key: "k".into(),
            base_url: "https://api.deepseek.com/v1".into(),
            model: "deepseek-flash".into(),
            thinking: "auto".into(),
        };
        let body = build_body(&cfg, &serde_json::json!([]), ChatOpts::new(AnalysisKind::Structure), true);
        assert!(
            body.get("max_tokens").is_none(),
            "输出上限不该由我们设置（语义不明，见 analysis.rs 顶部的说明）"
        );
        assert_eq!(body["reasoning_effort"], "high", "思考档位仍然照常发送");

        // 原文版改写（纯翻译）：不管设置里是哪一档都关掉思考
        for setting in ["auto", "low", "high", "max"] {
            let c = AiConfig { thinking: setting.into(), ..cfg.clone() };
            let b = build_body(&c, &serde_json::json!([]), ChatOpts::rewrite(AnalysisKind::Summary), true);
            assert_eq!(b["thinking"]["type"], "disabled", "{setting}");
            assert!(b.get("reasoning_effort").is_none(), "{setting}");
        }
    }

    // ---- 前缀缓存对齐（2026-09 提示词重排）--------------------------------
    //
    // 这一组是"50 倍成本差异"的守门员：DeepSeek 命中缓存的输入单价是
    // 未命中的 1/50，而命中要求**前缀逐字节相同**。谁哪天顺手往 system 里
    // 加一句"目标语言是中文"或者把任务挪回去，成本立刻翻几十倍且没人会发现
    // —— 除非有这两条测试。

    #[test]
    fn system_carries_no_per_request_content() {
        let s = system_static();
        // 逐字节固定：同一个函数调两次必须一模一样（没有隐藏的时间/随机量）
        assert_eq!(s, system_static());
        // 任务与语言都不许留在 system 里（它们进 user 的末尾）
        assert!(!s.contains("任务："), "system 里混进了任务指令");
        assert!(!s.contains("输出语言"), "system 里混进了语言规则");
        assert!(!s.contains("课程转写稿"), "system 里混进了数据");
        // 反过来：任务里也不该再重复 system（重复不会破坏缓存，但会白花钱）
        for task in [
            prompt_chapters_for("中文"),
            prompt_chapters_for("source"),
            prompt_glossary(),
            prompt_structure_for("中文"),
            prompt_summary_chunk_for("中文"),
            prompt_summary_merge_for("中文"),
        ] {
            assert!(!task.contains("你是课程笔记助手"), "任务里重复了 system 正文");
        }
    }

    #[test]
    fn different_tasks_share_the_whole_document_prefix() {
        // 同一条录音的章节与术语表：数据侧必须逐字节相同，只有末尾任务不同。
        // 这正是官方 KV Cache 文档 Example 2 的形状（大文档在前、任务在最后）。
        let cs = cues();
        let doc = transcript_doc(&cs);
        let u1 = doc_and_task(&doc, &prompt_chapters_for("中文"));
        let u2 = doc_and_task(&doc, &prompt_glossary());

        assert!(u1.starts_with(&doc) && u2.starts_with(&doc), "数据必须整体在最前面");
        // 公共前缀至少要覆盖"整份数据 + 分隔符"；实际会再多几个字符
        // （两类任务都以「任务：」开头），所以这里是下界而不是等式。
        // 反过来说：如果谁把数据挪到任务后面，common 会掉到个位数，这条就会挂。
        let floor = doc.chars().count() + "\n\n=====\n".chars().count();
        let common = u1
            .chars()
            .zip(u2.chars())
            .take_while(|(a, b)| a == b)
            .count();
        assert!(
            common >= floor,
            "两类分析之间应当共享整整一份转写稿作为前缀：实际 {common} < {floor}"
        );
    }

    /// 用户 2026-10-03 第四件事：纠错铁律必须真的在 system 里。
    ///
    /// 这些条目是用户逐条提的要求，少了任何一条，模型就会照抄听写错误、
    /// 或者反过来为了"通顺"乱改、把正确词改错。所以逐条断言。
    #[test]
    fn system_prompt_has_dictation_correction_rules() {
        let s = system_static();
        for needle in [
            "机器听写",
            "同音",
            "只改词，不改意思",
            "足以确定",
            "保留原词",
            "疑似识别错误",
            "必须统一",
            "权威写法",
            "转写稿原文不会被你的输出覆盖",
        ] {
            assert!(s.contains(needle), "system 提示词里缺少纠错要求：{needle}");
        }
    }

    /// 词表 / 已确认术语的注入：内容对、位置对（在数据之后、任务之前）。
    #[test]
    fn extras_block_injects_dict_and_glossary_before_task() {
        let d = extras_block("induzione elettromagnetica\nforza di gravità", &["derivata".into(), "derivata".into(), "byte".into()]);
        assert!(d.contains("induzione elettromagnetica"));
        assert!(d.contains("权威写法"));
        assert!(d.contains("derivata"), "已确认术语要注入");
        assert_eq!(d.matches("derivata").count(), 1, "重复术语只出现一次");
        // 空词表 + 空术语 → 空的附加段（此时请求逐字节与老版本一致，缓存不失效）
        assert!(extras_block("", &[]).is_empty());

        let doc = "课程转写稿（共 1 段）：\n[00:00] ciao";
        let task = prompt_chapters_for("中文");
        let with_dict = doc_task_extras(doc, &d, &task);
        assert!(with_dict.starts_with(doc), "数据仍然在最前面（缓存前缀不变）");
        let pos_extras = with_dict.find("induzione").unwrap();
        let pos_task = with_dict.find("任务：").unwrap();
        assert!(pos_extras < pos_task, "词表要在任务指令之前：这样同类分析之间仍共享前缀");
        // 空附加段时逐字节等于老写法
        assert_eq!(doc_task_extras(doc, "", &task), doc_and_task(doc, &task));
    }

    /// 提示词变化后：缓存键（prompt 版本）必须变，否则老结果会被当成"输入没变"复用。
    /// 历次：2026-10-03 词表纠错（dict-fix）→ 2026-10-15 外语词括号注意思（foreign-gloss）。
    #[test]
    fn prompt_version_bumped_for_dict_support() {
        assert_eq!(PROMPT_VERSION, "2026-10-15-foreign-gloss");
        assert_ne!(PROMPT_VERSION, "2026-10-03-dict-fix", "改了提示词就必须换版本");
    }

    /// 目标语言版：外语词每次出现都要括号注意思（用户 2026-10-15）；原文版（全用原语言写）不该有这条
    #[test]
    fn target_language_rule_glosses_foreign_words() {
        let zh = lang_rule("中文");
        assert!(zh.contains("紧跟括号注明中文意思") && zh.contains("crescita demografica（人口增长）"));
        let en = lang_rule("英语");
        assert!(en.contains("紧跟括号注明英语意思") && !en.contains("人口增长"), "非中文目标语言不能给中文示例");
        assert!(!lang_rule("source").contains("括号"));
        // 用到这条规则的分类都带上了
        for p in [prompt_chapters_for("中文"), prompt_structure_for("中文"), prompt_summary_whole_for("中文"), prompt_concepts_for("中文")] {
            assert!(p.contains("紧跟括号注明中文意思"));
        }
    }

    fn cues() -> Vec<Cue> {
        vec![
            Cue {
                index: 0,
                start_ms: 0,
                end_ms: 1000,
                text: "buongiorno".into(),
            },
            Cue {
                index: 1,
                start_ms: 12_345,
                end_ms: 15_000,
                text: "forza di gravità".into(),
            },
            Cue {
                index: 2,
                start_ms: 60_000,
                end_ms: 62_000,
                text: "leggi di Newton".into(),
            },
        ]
    }

    #[test]
    fn extract_json_handles_fences_and_prose() {
        assert!(extract_json("{\"a\":1}").is_ok());
        assert!(extract_json("```json\n{\"a\":1}\n```").is_ok());
        assert!(extract_json("好的，这是结果：{\"a\":1} 完毕").is_ok());
        assert!(extract_json("完全不是 json").is_err());
    }

    #[test]
    fn chapters_snap_to_real_timestamps() {
        // 模型给 13000（真实是 12345）→ 应对齐到 12345
        let raw = r#"{"chapters":[{"start_ms":13000,"title":"重力"},{"start_ms":59000,"title":"牛顿"}]}"#;
        let ch = parse_chapters(raw, &cues()).unwrap();
        assert_eq!(ch[0].start_ms, 12_345);
        assert_eq!(ch[1].start_ms, 60_000);
    }

    #[test]
    fn glossary_accepts_clock_strings() {
        let raw = r#"{"terms":[{"term":"forza","zh":"力","start_ms":"0:12"}]}"#;
        let t = parse_glossary(raw, &cues()).unwrap();
        // 12 秒 → 最接近的真实时间戳是 12345
        assert_eq!(t[0].start_ms, Some(12_345));
    }

    #[test]
    fn chunking_splits_long_transcripts() {
        let long: Vec<Cue> = (0..400)
            .map(|i| Cue {
                index: i,
                start_ms: i as u64 * 1000,
                end_ms: i as u64 * 1000 + 900,
                text: "x".repeat(50),
            })
            .collect();
        let chunks = chunk_cues(&long, 6000);
        assert!(chunks.len() > 1, "长稿必须被切成多块");
        assert_eq!(chunks.iter().map(|c| c.len()).sum::<usize>(), 400);
    }

    #[test]
    fn summary_parses_points_and_refs() {
        let raw = r#"{"overview":"讲重力","points":[{"text":"牛顿三定律","refs_ms":[60000]}]}"#;
        let s = parse_summary_chunk(raw, &cues()).unwrap();
        assert_eq!(s.overview, "讲重力");
        assert_eq!(s.points[0].refs_ms, vec![60_000]);
    }

    /// 端到端（不联网）：模型原始输出 → 解析 → 存库 → 读回来。
    ///
    /// 这一段覆盖了"API 通了之后"的全部本地逻辑，所以即使没有 key
    /// 也能验证流水线是通的（API 那一跳由 `test_ai_config` 单独验证）。
    #[test]
    fn analysis_round_trips_through_database() {
        let dir = std::env::temp_dir().join(format!("tn-analysis-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        crate::db::init(&db).unwrap();

        // 需要一条 videometa，analyses 有外键
        crate::db::upsert_videometa(
            &db,
            "test-video",
            &crate::db::MetaUpdate {
                title: Some("测试".into()),
                webpage_url: "local://test-video".into(),
                ..Default::default()
            },
        )
        .unwrap();

        // 模型输出（模拟真实返回：带 ```json 围栏 + 时间戳有点偏）
        let raw = "```json\n{\"chapters\":[{\"start_ms\":13000,\"title\":\"开场\"},{\"start_ms\":59000,\"title\":\"牛顿定律\",\"note\":\"重点\"}]}\n```";
        let chapters = parse_chapters(raw, &cues()).unwrap();
        let payload = serde_json::to_string(&chapters).unwrap();
        crate::db::save_analysis(&db, "test-video", "chapters", &payload, "test-model", "refined").unwrap();

        // 读回来
        let (back, model, created, based_on) = crate::db::load_analysis(&db, "test-video", "chapters")
            .unwrap()
            .expect("应该能读回刚存的章节");
        assert_eq!(model, "test-model");
        assert!(!created.is_empty());
        let parsed: Vec<Chapter> = serde_json::from_str(&back).unwrap();
        assert_eq!(parsed.len(), 2);
        assert_eq!(parsed[0].start_ms, 12_345, "时间戳应对齐到真实 cue");
        assert_eq!(parsed[1].title, "牛顿定律");

        // 覆盖写：同一 (video_id, kind) 只留一份
        crate::db::save_analysis(&db, "test-video", "chapters", "[]", "m2", "refined").unwrap();
        let list = crate::db::list_analyses(&db, "test-video").unwrap();
        assert_eq!(list.len(), 1, "同类型不应堆积多份");
        assert_eq!(list[0].0, "chapters");

        // 删除
        crate::db::delete_analysis(&db, "test-video", None).unwrap();
        assert!(crate::db::load_analysis(&db, "test-video", "chapters")
            .unwrap()
            .is_none());

        let _ = std::fs::remove_dir_all(&dir);
    }

    /// 造一份足够长的转写稿，逼出多块（每块上限 6000 字符）
    fn long_cues(n: usize) -> Vec<Cue> {
        (0..n)
            .map(|i| Cue {
                index: i,
                start_ms: i as u64 * 1000,
                end_ms: i as u64 * 1000 + 900,
                text: format!("frase numero {i} con parole italiane abbastanza lunghe per riempire"),
            })
            .collect()
    }

    /// **分块 + 合并**这条路径（没有 key 时它本来永远不会被执行）。
    /// 2026-10-15 起只有超长的课（> SUMMARY_WHOLE_MAX_CHARS）才走它，测试里传 0 强制走这条路。
    #[test]
    fn summary_chunks_then_merges() {
        let cues = long_cues(140); // 每段约 70 字符 → 总量远超 6000
        let chunks = chunk_cues(&cues, 6000);
        assert!(chunks.len() >= 2, "这份稿子应该被切成多块，实际 {} 块", chunks.len());

        // 桩：按"任务指令"区分分段阶段还是合并阶段。
        // ⚠️ 2026-09 提示词重排后任务不再在 system 里（system 现在是逐字节固定的），
        // 所以这里必须看 **user**（= 数据 + 任务），看 system 会永远判成 chunk。
        let calls = std::cell::RefCell::new(Vec::<String>::new());
        let stub = |_sys: &str, user: &str| -> Result<String, String> {
            let is_merge = user.contains("合并");
            calls.borrow_mut().push(if is_merge { "merge".into() } else { "chunk".into() });
            if is_merge {
                Ok(r#"{"overview":"整节课讲了意语基础","points":[{"text":"要点A","refs_ms":[0]},{"text":"要点B","refs_ms":[12000]}],"emphasis":[{"text":"考试会考","refs_ms":[60000]}]}"#.into())
            } else {
                Ok(r#"{"overview":"这一段在讲意语","points":[{"text":"分段要点","refs_ms":[1000]}]}"#.into())
            }
        };

        let out = build_summary_limit(&stub, &cues, "中文", "", 0).expect("分块+合并应当成功");
        let c = calls.borrow();
        let chunk_calls = c.iter().filter(|x| *x == "chunk").count();
        let merge_calls = c.iter().filter(|x| *x == "merge").count();

        assert_eq!(chunk_calls, chunks.len(), "每块各调一次");
        assert_eq!(merge_calls, 1, "最后合并一次");
        // 合并结果来自 merge 阶段的桩
        assert_eq!(out.overview, "整节课讲了意语基础");
        assert_eq!(out.points.len(), 2);
        assert_eq!(out.emphasis.len(), 1);
        assert_eq!(out.emphasis[0].text, "考试会考");
        // 时间戳被对齐到真实 cue
        assert_eq!(out.points[1].refs_ms, vec![12_000]);
    }

    /// 单块时不该多花一次"合并"调用
    #[test]
    fn summary_single_chunk_skips_merge() {
        let cues = long_cues(10); // 很短，只有一块
        let calls = std::cell::RefCell::new(0);
        let stub = |_sys: &str, _user: &str| -> Result<String, String> {
            *calls.borrow_mut() += 1;
            Ok(r#"{"overview":"短课","points":[{"text":"只有一条","refs_ms":[0]}]}"#.into())
        };
        let out = build_summary_limit(&stub, &cues, "中文", "", 0).unwrap();
        assert_eq!(*calls.borrow(), 1, "单块只应调用一次模型");
        assert_eq!(out.points.len(), 1);
    }

    /// 某一块失败不影响整体；合并失败则退回分段要点（不能丢结果）
    #[test]
    fn summary_survives_partial_and_merge_failure() {
        // 需要 ≥3 块：失败一块后还应剩 ≥2 块，才会继续走合并
        let cues = long_cues(300);
        let chunk_count = chunk_cues(&cues, 6000).len();
        assert!(chunk_count >= 3, "这个用例需要至少 3 块，实际 {chunk_count}");

        // (a) 只有一块失败（其余 ≥2 块成功）→ 仍然合并，结果正常
        let n = std::cell::Cell::new(0);
        let stub_partial = |_sys: &str, user: &str| -> Result<String, String> {
            if user.contains("合并") {
                return Ok(r#"{"overview":"合并成功","points":[{"text":"P","refs_ms":[0]}],"emphasis":[]}"#.into());
            }
            let i = n.get();
            n.set(i + 1);
            // 让最后一块失败，保证还剩 >=2 块成功（只剩 1 块时本来就不该合并）
            if i == chunk_count - 1 {
                Err("模拟这一块网络失败".into())
            } else {
                Ok(r#"{"overview":"ok","points":[{"text":"分段","refs_ms":[0]}]}"#.into())
            }
        };
        let out = build_summary_limit(&stub_partial, &cues, "中文", "", 0).expect("部分失败也要出结果");
        assert_eq!(
            out.overview, "合并成功",
            "还剩多块时应继续走合并（总块数 {chunk_count}）"
        );

        // (b) 只剩 1 块成功 → 不该去调合并（省一次请求），直接返回那块的要点
        let n2 = std::cell::Cell::new(0);
        let calls2 = std::cell::Cell::new(0);
        let stub_one_left = |_sys: &str, user: &str| -> Result<String, String> {
            if user.contains("合并") {
                calls2.set(calls2.get() + 1);
                return Ok(r#"{"overview":"不该走到这里","points":[],"emphasis":[]}"#.into());
            }
            let i = n2.get();
            n2.set(i + 1);
            if i == 0 {
                Ok(r#"{"overview":"唯一成功的一块","points":[{"text":"幸存要点","refs_ms":[0]}]}"#.into())
            } else {
                Err("其余块都失败".into())
            }
        };
        let out_one = build_summary_limit(&stub_one_left, &cues, "中文", "", 0).expect("剩一块也要出结果");
        assert_eq!(calls2.get(), 0, "只剩一块时不应调合并");
        assert_eq!(out_one.overview, "唯一成功的一块");
        assert_eq!(out_one.points.len(), 1);

        // (c) 合并阶段失败：退回分段要点，并在 overview 里说明
        let stub_merge_fail = |_sys: &str, user: &str| -> Result<String, String> {
            if user.contains("合并") {
                return Err("模拟合并失败".into());
            }
            Ok(r#"{"overview":"ok","points":[{"text":"分段要点","refs_ms":[0]}]}"#.into())
        };
        let out2 = build_summary_limit(&stub_merge_fail, &cues, "中文", "", 0).expect("合并失败也要给东西");
        assert!(out2.overview.contains("合并"), "应说明合并失败：{}", out2.overview);
        assert!(!out2.points.is_empty(), "分段要点不能丢");
        assert!(out2.points.iter().all(|p| p.text == "分段要点"));

        // (d) 所有块都失败 → 必须报错，而不是返回空摘要
        let stub_all_fail = |_s: &str, _u: &str| -> Result<String, String> { Err("全挂".into()) };
        assert!(build_summary_limit(&stub_all_fail, &cues, "中文", "", 0).is_err());
    }

    /// 一般长度的课（≤ SUMMARY_WHOLE_MAX_CHARS）：整节一次调用出摘要（含老师强调），
    /// 而且请求的开头就是整份转写稿 —— 与精讲 / 知识点同一个前缀，输入能命中缓存
    #[test]
    fn summary_whole_lecture_is_one_call_sharing_the_prefix() {
        let cues = long_cues(140); // 约 1 万字：原来要切成 2 块以上再合并
        assert!(chunk_cues(&cues, 6000).len() >= 2);
        let users = std::cell::RefCell::new(Vec::<String>::new());
        let stub = |_s: &str, u: &str| -> Result<String, String> {
            users.borrow_mut().push(u.to_string());
            Ok(r#"{"overview":"整节","points":[{"text":"要点A","refs_ms":[0]},{"text":"要点B","refs_ms":[12000]}],"emphasis":[{"text":"考试会考","refs_ms":[60000]}]}"#.into())
        };
        let out = build_summary_with(&stub, &cues, "中文", "").unwrap();
        assert_eq!(users.borrow().len(), 1, "整节只调一次");
        assert!(users.borrow()[0].starts_with(&transcript_doc(&cues)), "开头必须是整份转写稿（共享前缀）");
        assert_eq!((out.points.len(), out.emphasis.len()), (2, 1), "老师强调也要有");
        assert_eq!(out.points[1].refs_ms, vec![12_000]);

        // 有实际内容却一条要点都没有（JSON 模式偶尔交空）→ 再试一次，两次都空就报错，不存空摘要
        let n = std::cell::Cell::new(0);
        let empty = |_s: &str, _u: &str| -> Result<String, String> {
            n.set(n.get() + 1);
            Ok(r#"{"overview":"","points":[],"emphasis":[]}"#.into())
        };
        assert!(build_summary_with(&empty, &cues, "中文", "").is_err());
        assert_eq!(n.get(), 2);
    }

    /// 章节与术语表也能通过同一个注入点离线跑通
    #[test]
    fn chapters_and_glossary_via_injected_chat() {
        let cues = cues();
        let ch_stub =
            |_s: &str, _u: &str| -> Result<String, String> { Ok(r#"{"chapters":[{"start_ms":0,"title":"开场"}]}"#.into()) };
        let ch = build_chapters_with(&ch_stub, &cues, "中文", "").unwrap();
        assert_eq!(ch[0].title, "开场");

        let gl_stub = |_s: &str, _u: &str| -> Result<String, String> {
            Ok(r#"{"terms":[{"term":"forza","zh":"力","start_ms":12345}]}"#.into())
        };
        let gl = build_glossary_with(&gl_stub, &cues, "").unwrap();
        assert_eq!(gl[0].term, "forza");
        assert_eq!(gl[0].zh, "力");
    }

    /// 模型返回垃圾时必须报错（不能让用户以为"生成了但没内容"）
    #[test]
    fn garbage_model_output_is_an_error() {
        let cues = cues();
        let bad = |_s: &str, _u: &str| -> Result<String, String> { Ok("我觉得这节课很好".into()) };
        assert!(build_chapters_with(&bad, &cues, "中文", "").is_err());
        assert!(build_glossary_with(&bad, &cues, "").is_err());
        assert!(build_summary_with(&bad, &cues, "中文", "").is_err());
    }

    /// 答疑（用户 2026-09）：只发"标记段 + 上下文"，且把上下文一起给模型。
    #[test]
    fn qa_uses_only_marked_segments_with_context() {
        let cues = cues(); // 测试数据只有 3 段（0/1/2），所以标记中间那段
        let doc = marks_doc(&cues, &[1], 1);
        assert!(doc.contains("【标记】"), "标记行要有标注：{doc}");
        assert!(doc.contains("【上下文】"), "上下文行要有标注：{doc}");
        assert!(doc.contains(cues[0].text.trim()), "应包含前一段");
        assert!(doc.contains(cues[2].text.trim()), "应包含后一段");
        // 标记那一行必须是**被标记段**的原文（界面据此对齐），且上下文行里不重复它
        let marks_line = doc.lines().find(|l| l.starts_with("【标记】")).unwrap_or("");
        assert!(marks_line.contains(cues[1].text.trim()), "标记行要是被标记的原文：{marks_line}");

        let stub = |_s: &str, u: &str| -> Result<String, String> {
            // 断言请求里确实只有标记那几段（顺便验证上下文进了 user 消息）
            assert!(u.contains("【标记】"));
            Ok(r#"{"items":[{"point":"x","explain":"这是解释","refs_ms":[0]}],"advice":"多复习这里"}"#.into())
        };
        let r = build_qa_with(&stub, &doc, &cues, "中文", "").unwrap();
        assert_eq!(r.items[0].explain, "这是解释");
        assert_eq!(r.advice, "多复习这里");

        // 没有标记时**不能**发请求：直接报可操作的错误
        let boom = |_s: &str, _u: &str| -> Result<String, String> { panic!("不该发请求") };
        let err = build_qa_with(&boom, "", &cues, "中文", "").unwrap_err();
        assert!(err.contains("标记"), "错误信息要告诉用户先去标记：{err}");
    }

    /// 知识点清单：解析 name/note/level/refs，并按 cues 吸附时间戳。
    #[test]
    fn concepts_parse_and_snap() {
        let cues = cues();
        let stub = |_s: &str, _u: &str| -> Result<String, String> {
            Ok(r#"{"items":[{"name":"forza","note":"力","level":"重点","refs_ms":[99999]}]}"#.into())
        };
        let r = build_concepts_with(&stub, &cues, "中文", "").unwrap();
        assert_eq!(r.items[0].name, "forza");
        assert_eq!(r.items[0].level, "重点");
        // 99999 是模型编的，必须吸附到稿子里真实出现过的时间点
        let all: Vec<u64> = cues.iter().map(|c| c.start_ms).collect();
        assert!(all.contains(&r.items[0].refs_ms[0]), "refs 必须落在真实时间点上");

        // 没有知识点 = 空结果（不是失败）；JSON 解析不出来才报错
        let none = |_s: &str, _u: &str| -> Result<String, String> { Ok(r#"{"items":[]}"#.into()) };
        assert!(build_concepts_with(&none, &cues, "中文", "").unwrap().items.is_empty());
        let junk = |_s: &str, _u: &str| -> Result<String, String> { Ok("不是 JSON".into()) };
        assert!(build_concepts_with(&junk, &cues, "中文", "").is_err());
    }

    /// 没配 key / 没开开关时不能崩，也不能返回假数据
    #[test]
    fn ai_config_absent_returns_none() {
        let dir = std::env::temp_dir().join(format!("tn-aicfg-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let db = dir.join("data.db");
        crate::db::init(&db).unwrap();

        // 默认：开关关着、没有 key
        assert!(crate::settings::ai_config(&db).is_none());

        // 只有 key、开关没开 → 依然 None（默认关闭必须真的挡住）
        crate::settings::set(&db, crate::settings::KEY_AI_API_KEY, "sk-x").unwrap();
        assert!(crate::settings::ai_config(&db).is_none());

        // 开了开关但没 key → None
        crate::settings::set(&db, crate::settings::KEY_AI_API_KEY, "").unwrap();
        crate::settings::set_bool(&db, crate::settings::KEY_AI_ENABLED, true).unwrap();
        assert!(crate::settings::ai_config(&db).is_none());

        // 两者都有 → Some
        crate::settings::set(&db, crate::settings::KEY_AI_API_KEY, "sk-real").unwrap();
        let cfg = crate::settings::ai_config(&db).expect("应当可用");
        assert_eq!(cfg.api_key, "sk-real");
        assert_eq!(cfg.base_url, crate::settings::DEFAULT_AI_BASE_URL);
        assert_eq!(cfg.model, crate::settings::DEFAULT_AI_MODEL);

        let _ = std::fs::remove_dir_all(&dir);
    }
}

