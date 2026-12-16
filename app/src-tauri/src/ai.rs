//! AI 调用的**可靠性**基础件（用户 2026-09）。
//!
//! 解决三个烧钱/白等的问题：
//!   1. 一次失败就甩给用户，用户手点一次就再真实调一次 → 这里做**请求内自动重试**；
//!   2. 网络抖动、限流、超时、参数错、内容超长混在一起，全都重试 → 这里做**失败分类**：
//!      只有可重试的才重试，参数/鉴权类立刻报原因，内容超长则截断后再试；
//!   3. 模型偶尔把 JSON 包在 ```fence``` 里或输出不完整就判整轮失败 → 这里做**容错解析**。
//!
//! 重试参数按用户 2026-09 确认：**最多重试 2 次**（含首次共 3 次调用）、
//! **指数退避 1s → 2s → 4s**；单次超时由调用方按分类给（普通 60s / 精讲与长文 180s）。

use std::time::Duration;

/// 失败分类：决定"要不要再花一次调用"。
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailKind {
    /// 网络/超时/限流/5xx/解析异常 —— 值得重试
    Retryable,
    /// 参数错误、鉴权失败、模型名不对 —— 重试也没用，直接报原因
    Fatal,
    /// 内容超长/上下文超限 —— 截断后再试一次（不算普通重试）
    TooLong,
}

/// 按 API 错误文本分类。
///
/// 为什么用文本而不是错误码类型：`chat()` 把状态码和响应体拼成了一句话
/// （"API 返回 401：..."），这里按同样的口径判定，避免改动既有错误格式。
pub fn classify(err: &str) -> FailKind {
    let e = err.to_lowercase();
    // 内容超长 / 上下文超限
    for k in [
        "context length",
        "context_length",
        "maximum context",
        "too many tokens",
        "max_tokens",
        "reduce the length",
        "413",
        "上下文长度",
        "超出长度",
    ] {
        if e.contains(k) {
            return FailKind::TooLong;
        }
    }
    // 鉴权 / 参数 / 模型不可用 —— 不重试
    for k in [
        "401", "403", "400", "404", "422",
        "unauthorized", "invalid api key", "invalid_api_key", "forbidden",
        "model not found", "does not exist", "invalid_request_error",
        "insufficient", "quota", "余额", "欠费", "鉴权", "参数",
    ] {
        if e.contains(k) {
            return FailKind::Fatal;
        }
    }
    // 其余（网络中断、超时、429、5xx、空响应、解析失败）都可重试
    FailKind::Retryable
}

/// 带重试与退避地执行一次 AI 调用。
///
/// `attempt` 每次被调用就是**一次真实模型调用**，所以这里严格按用户确认的次数执行：
/// 首次 + `max_retries` 次重试。每次失败都会通过 `log` 记录原因（便于事后定位），
/// 只有全部失败才把可读原因返回给上层。
///
/// `attempt` 的参数是**本次尝试的输入预算百分比**（100 = 原样）：
/// 遇到"内容超长"时降到 [`TOO_LONG_BUDGET`]，调用方据此把输入裁短再试。
/// 为什么必须给它一个参数：以前这里只是 `continue` 重新调用一次
/// —— 输入一个字都没变，等于明知会失败还再花一次钱（而且注释还写着"上层会缩减输入"，
/// 实际没有任何一层做了这件事）。参数化之后，缩减是真的发生的。
pub fn with_retry<F, L>(
    what: &str,
    max_retries: u32,
    mut attempt: F,
    mut log: L,
) -> Result<String, String>
where
    F: FnMut(u32) -> Result<String, String>,
    L: FnMut(&str),
{
    let mut retry = 0u32;
    let mut extra = 0u32; // 因"内容超长"而额外获得的截断重试
    let mut budget = 100u32;
    loop {
        match attempt(budget) {
            Ok(text) => return Ok(text),
            Err(e) => {
                let kind = classify(&e);
                log(&format!(
                    "{what}第 {} 次调用失败（{}）：{}",
                    retry + extra + 1,
                    match kind {
                        FailKind::Retryable => "可重试",
                        FailKind::Fatal => "不重试（参数/鉴权类）",
                        FailKind::TooLong => "内容超长",
                    },
                    e.lines().next().unwrap_or("").chars().take(160).collect::<String>()
                ));
                match kind {
                    FailKind::Fatal => return Err(e),
                    FailKind::TooLong => {
                        if extra >= 1 {
                            return Err(format!(
                                "{e}\n（已把输入裁到 {TOO_LONG_BUDGET}% 重试过，仍然超长；\
                                 请减少单次分析的内容量）"
                            ));
                        }
                        extra += 1;
                        budget = TOO_LONG_BUDGET;
                        log(&format!("输入裁到 {TOO_LONG_BUDGET}% 后重试…"));
                        continue;
                    }
                    FailKind::Retryable => {
                        if retry >= max_retries {
                            // 直接用本轮的 `e`：它和原来的 `last_err` 是同一个值
                            // （每次进失败分支都会先赋值），这样就不必留一个
                            // "赋了初值却永远读不到"的变量（编译器会警告）。
                            return Err(format!(
                                "{e}\n（已自动重试 {max_retries} 次仍失败，可能是网络或服务端问题）"
                            ));
                        }
                        let wait = 1u64 << retry; // 1s, 2s, 4s…
                        log(&format!("{} 秒后重试…", wait));
                        std::thread::sleep(Duration::from_secs(wait));
                        retry += 1;
                    }
                }
            }
        }
    }
}

/// 内容超长时把输入裁到原长的百分之多少。
///
/// 60 是个折中：留得太多可能还是超长（那就白跑一次），
/// 留得太少则结果质量明显下降（而且裁掉的部分是不可恢复的）。
pub const TOO_LONG_BUDGET: u32 = 60;

/// 容错解析 JSON：模型经常把 JSON 包在 Markdown 围栏里、前后带解释文字，
/// 或结尾被截断。这里按"从宽到严"依次尝试，尽量不做无谓的重试。
pub fn parse_json_tolerant(raw: &str) -> Result<serde_json::Value, String> {
    let t = raw.trim();
    // 1) 直接解析
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(t) {
        return Ok(v);
    }
    // 2) 去掉 ```json ... ``` 围栏
    let stripped = strip_fences(t);
    if let Ok(v) = serde_json::from_str::<serde_json::Value>(&stripped) {
        return Ok(v);
    }
    // 3) 截取第一个 { 或 [ 到最后一个 } 或 ] 之间的片段（JSON 前后夹了解释文字）
    let slice = json_slice(&stripped);
    if let Some(seg) = &slice {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(seg) {
            return Ok(v);
        }
    }
    // 4) 修补（去掉尾随逗号、补齐未闭合的括号/引号）。两种取法都试，**留下保住内容更多的那个**：
    //    a. 到最后一个闭括号为止的片段（上面那个）；
    //    b. 从第一个 `{`/`[` 一直取到末尾 —— 输出被截断到一个闭括号都没有时只有它能用。
    //
    //    ⚠️ 2026-10-16 修：原来先修 a、修成了就返回。可截断的输出里只要中途有一个完整的小数组
    //    （精讲讲义里到处是 `"refs_ms":[0]`），a 就在那里被截断 —— 修出来的 JSON 合法，
    //    却丢了后面几乎所有内容（回归用例里整份讲义被修成了一个空讲义）。
    let tail = stripped.find(['{', '[']).map(|s| stripped[s..].to_string());
    let mut best: Option<(usize, serde_json::Value)> = None;
    for cand in [slice, tail].into_iter().flatten() {
        if let Ok(v) = serde_json::from_str::<serde_json::Value>(&repair_json(&cand)) {
            if best.as_ref().map_or(true, |(n, _)| cand.len() > *n) {
                best = Some((cand.len(), v));
            }
        }
    }
    if let Some((_, v)) = best {
        return Ok(v);
    }
    Err(format!(
        "模型输出不是合法 JSON（已尝试去掉围栏/截取片段/修补结构）。原始片段：{}",
        raw.chars().take(240).collect::<String>()
    ))
}

fn strip_fences(s: &str) -> String {
    let mut out = String::new();
    let mut in_fence = false;
    for line in s.lines() {
        let l = line.trim_start();
        if l.starts_with("```") {
            in_fence = !in_fence;
            continue;
        }
        if in_fence || !s.contains("```") {
            out.push_str(line);
            out.push('\n');
        }
    }
    out
}

fn json_slice(s: &str) -> Option<String> {
    let start = s.find(['{', '['])?;
    let end_obj = s.rfind('}');
    let end_arr = s.rfind(']');
    let end = match (end_obj, end_arr) {
        (Some(a), Some(b)) => a.max(b),
        (Some(a), None) => a,
        (None, Some(b)) => b,
        (None, None) => return None,
    };
    if end <= start {
        return None;
    }
    Some(s[start..=end].to_string())
}

/// 修补常见的"不完整/不规范 JSON"：尾随逗号、未闭合的括号（截断输出）。
///
/// ⚠️ 2026-09 修复了一个真机故障：这里以前是"**先把所有 `]` 补完，再补所有 `}`**"
/// （分别数深度、分别补）。那个做法只在 `{ [ { } ...` 这类"同层收尾"的形状下正确；
/// 而精讲的结构是 `{ [ { [ {` —— 对象套在数组里、数组又套在对象里，
/// 交错嵌套时补出来是非法的（`]]}}}` 而不是 `}]}]\}`），于是**只差几个括号也救不回来**，
/// 用户看到的就是"模型没有返回可解析的 JSON"。
///
/// 现在改成用一个栈记"每个开括号对应哪个闭括号"，最后**后开先闭**地补 ——
/// 这才是正确做法，任意嵌套深度都对。
fn repair_json(s: &str) -> String {
    let mut t = s.trim().trim_end_matches(',').to_string();
    // 去掉对象/数组里最后一个成员后的逗号（`,}` / `,]`）
    loop {
        let n = t.replace(",}", "}").replace(",]", "]");
        if n == t {
            break;
        }
        t = n;
    }
    // 扫一遍，把"还没闭合的括号"按开启顺序记进栈（栈里存的是它对应的闭括号）
    let mut stack: Vec<char> = Vec::new();
    let mut in_str = false;
    let mut esc = false;
    for c in t.chars() {
        if in_str {
            if esc {
                esc = false;
            } else if c == '\\' {
                esc = true;
            } else if c == '"' {
                in_str = false;
            }
            continue;
        }
        match c {
            '"' => in_str = true,
            '{' => stack.push('}'),
            '[' => stack.push(']'),
            // 多出来的闭括号（模型偶尔会多写）：忽略，别让它把栈搞乱
            '}' | ']' => {
                stack.pop();
            }
            _ => {}
        }
    }
    // 截断在字符串中间：先把引号补上，否则后面的括号会被当成字符串内容
    if in_str {
        t.push('"');
    }
    // 后开先闭：`{ [ { [ {` → `} ] } ] }`
    while let Some(c) = stack.pop() {
        t.push(c);
    }
    t
}

/// 按字符上限裁剪长文本：**保留开头与结尾**（开头有主题、结尾常有结论/作业），
/// 中间用省略标记替代，避免整轮超长导致反复重试。
pub fn cap_text(s: &str, limit: usize) -> String {
    let n = s.chars().count();
    if n <= limit {
        return s.to_string();
    }
    let head = limit * 3 / 5;
    let tail = limit - head;
    let head_s: String = s.chars().take(head).collect();
    let tail_s: String = s.chars().skip(n - tail).collect();
    format!("{head_s}\n\n……（中间省略 {} 字，避免超出模型上下文）……\n\n{tail_s}", n - head - tail)
}

/// 每个录音的调用与 token 统计（用户要求"成本可见"）。
#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct CostStat {
    pub calls: u64,
    pub retries: u64,
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    /// ★ 命中前缀缓存的输入 token（DeepSeek `usage.prompt_cache_hit_tokens`）。
    /// 它和未命中**单价差 50 倍**（flash 低谷价 $0.003 vs $0.15 /M），
    /// 所以这两个数才是"这次调用到底贵不贵"的主因，比总 token 更有信息量。
    pub cache_hit_tokens: u64,
    /// ★ 未命中缓存的输入 token（`usage.prompt_cache_miss_tokens`）
    pub cache_miss_tokens: u64,
    /// 其中"**可共享前缀的调用**"那部分的命中/未命中。
    ///
    /// 为什么要单独统计：摘要的分块阶段每次喂的是**不同的片段**，
    /// 它们之间天生没有共同前缀，命中率必然是 0 —— 这不是故障。
    /// 真机日志里总命中率被这几次 0% 拉到 62%，于是"偏低"告警误报，
    /// 真正的信号（其余请求 93~96%）被盖住了。分开算，告警才说真话。
    pub share_hit_tokens: u64,
    pub share_miss_tokens: u64,
    /// 建缓存那一次（每条录音的第一次调用）的输入 token —— 它必然全未命中。
    ///
    /// 单独记下来是为了把账说清楚：看到"未命中 27k"时，先减去这一项再看剩下多少，
    /// 就知道"到底有没有真的对齐失败"（2026-09-29 用户就是被这个数字问过一次）。
    pub warm_tokens: u64,
}

impl CostStat {
    /// 缓存命中率（hit / (hit+miss)）。没有任何输入 token 时返回 None。
    pub fn cache_hit_rate(&self) -> Option<f64> {
        rate(self.cache_hit_tokens, self.cache_miss_tokens)
    }

    /// 只看可共享前缀的调用 —— 这一项才是"前缀对齐有没有生效"的指标。
    pub fn share_hit_rate(&self) -> Option<f64> {
        rate(self.share_hit_tokens, self.share_miss_tokens)
    }
}

fn rate(hit: u64, miss: u64) -> Option<f64> {
    let total = hit + miss;
    if total == 0 {
        None
    } else {
        Some(hit as f64 / total as f64)
    }
}

/// 取某条录音的累计统计（测试与界面用；没有记录时返回默认值）
pub fn cost_stat(key: &str) -> CostStat {
    stats()
        .lock()
        .map(|m| m.get(key).cloned().unwrap_or_default())
        .unwrap_or_default()
}

/// 一次调用的用量记录。
#[derive(Debug, Clone, Copy, Default)]
pub struct UsageRec {
    pub prompt_tokens: u64,
    pub completion_tokens: u64,
    pub cache_hit_tokens: u64,
    pub cache_miss_tokens: u64,
}

static STATS: std::sync::OnceLock<std::sync::Mutex<std::collections::HashMap<String, CostStat>>> =
    std::sync::OnceLock::new();

fn stats() -> &'static std::sync::Mutex<std::collections::HashMap<String, CostStat>> {
    STATS.get_or_init(|| std::sync::Mutex::new(std::collections::HashMap::new()))
}

/// 最近一次调用的用量（由 analysis.rs 在收到 usage 时写入，
/// 调用方取走即清零 → 用于把 token 归到"哪个录音"上）。
///
/// 为什么用 Mutex 而不是几个 atomic：字段从 2 个变成 4 个，
/// 分开存会出现"读的时候刚好被下一次调用写了一半"的错配。
static LAST_USAGE: std::sync::OnceLock<std::sync::Mutex<UsageRec>> = std::sync::OnceLock::new();

fn last_usage() -> &'static std::sync::Mutex<UsageRec> {
    LAST_USAGE.get_or_init(|| std::sync::Mutex::new(UsageRec::default()))
}

/// 记下"刚收到的 usage"（analysis.rs 在收到响应时调用），并**逐次打印一行**。
///
/// 为什么把打印放在这里而不是各调用点：以前只有 `chat()`（分析）那条路打印，
/// "录音 AI 对话"那条路只记不打印 —— 命中率看得见的只有一半。
/// 放在这里之后，两条路必然都打，谁也不会再漏。
///
/// 为什么必须逐次打印而不是只算总账：出问题的往往是**某一次**调用
/// （比如同一批里第 2、3 个请求才开始命中），总账平均下来会把问题摊平。
/// 命中单价是未命中的 1/50，所以这一行的命中率就是"这次贵不贵"的主因。
pub fn note_usage(u: UsageRec) {
    if let Ok(mut g) = last_usage().lock() {
        *g = u;
    }
    let total = u.cache_hit_tokens + u.cache_miss_tokens;
    if total > 0 {
        eprintln!(
            "[ai] 本次调用：输入 {} token（命中 {} / 未命中 {}，命中率 {}）｜输出 {}",
            total,
            u.cache_hit_tokens,
            u.cache_miss_tokens,
            pct(u.cache_hit_tokens as f64 / total as f64),
            u.completion_tokens
        );
    } else {
        // 非 DeepSeek 的服务商可能不回这两个字段：明确写出来，别让人以为命中率是 0
        eprintln!(
            "[ai] 本次调用：输入 {} token｜输出 {}（服务商没回缓存命中字段，命中率无法计算）",
            u.prompt_tokens, u.completion_tokens
        );
    }
}

/// 取走并清零"最近一次调用的用量"（用于归属到当前录音）。
pub fn take_last_usage() -> UsageRec {
    match last_usage().lock() {
        Ok(mut g) => std::mem::take(&mut *g),
        Err(_) => UsageRec::default(),
    }
}

/// 记一次**真实模型调用**（含重试次数）与它的 token 用量。
///
/// `shareable` = 这次调用的输入**能不能与同批其它调用共享前缀**。
/// 摘要的分块/合并阶段传 false（每次输入都不一样，命中率必然 0，不是故障）。
///
/// ⚠️ 2026-09-29 修正一处**误报**（用户被它误导过）：同一条录音的**第一次**调用
/// 是"把前缀写进缓存"的那一次，它按定义不可能命中（缓存还不存在）。
/// 旧实现把它算进"可共享的调用命中率"，于是用户看到的是
/// 「可共享的调用命中率 0%（命中 0 / 未命中 10991）（偏低：检查提示词前缀里是否混进了
/// 会变的内容）」—— 而实际上前缀对齐是好的，第二、三次调用真的命中（真机 93~96%）。
/// 现在第一次调用不计入这一项：告警说真话才有意义。
pub fn note_call(key: &str, retries: u64, u: UsageRec, shareable: bool) {
    if let Ok(mut m) = stats().lock() {
        let e = m.entry(key.to_string()).or_default();
        // 这条录音在这次进程里的第 1 次调用 = 建缓存的那一次
        let warms_cache = e.calls == 0;
        e.calls += 1;
        e.retries += retries;
        e.prompt_tokens += u.prompt_tokens;
        e.completion_tokens += u.completion_tokens;
        e.cache_hit_tokens += u.cache_hit_tokens;
        e.cache_miss_tokens += u.cache_miss_tokens;
        if shareable && !warms_cache {
            e.share_hit_tokens += u.cache_hit_tokens;
            e.share_miss_tokens += u.cache_miss_tokens;
        }
        if warms_cache {
            e.warm_tokens += u.cache_miss_tokens.max(u.prompt_tokens);
        }
    }
}

// ---------------------------------------------------------------------------
// 同一个 (录音, 分类) 不许并发跑两遍
// ---------------------------------------------------------------------------

/// 正在生成中的任务（键：`video_id|kind`）。
///
/// 为什么必须有它（用户 2026-09-29：「术语表补生成了 3 次才成功，消耗约 20 万 token」）：
/// 一次生成要跑几十秒到几分钟，而「补生成」按钮在结果落库之前点几次，
/// **每一次都会真的再调一遍模型** —— 同一份工作付三遍钱。
/// 有了它：第一个请求占坑，后来的请求（同一个 video+kind）直接告诉用户"正在生成中"，
/// 连 API 都不会碰。`JobGuard` 在 drop 时自动释放，所以中途报错、提前 return 都不会漏。
static INFLIGHT: std::sync::OnceLock<std::sync::Mutex<std::collections::HashSet<String>>> =
    std::sync::OnceLock::new();

fn inflight() -> &'static std::sync::Mutex<std::collections::HashSet<String>> {
    INFLIGHT.get_or_init(|| std::sync::Mutex::new(std::collections::HashSet::new()))
}

/// 占用一个任务位。返回 `None` = 已经有同名任务在跑（调用方**不要**再调模型）。
pub fn begin_job(key: &str) -> Option<JobGuard> {
    let mut g = inflight().lock().ok()?;
    if !g.insert(key.to_string()) {
        return None;
    }
    Some(JobGuard { key: key.to_string() })
}

/// 任务位守卫：drop 时自动释放（含 panic / 提前 return 的路径）。
pub struct JobGuard {
    key: String,
}

impl Drop for JobGuard {
    fn drop(&mut self) {
        if let Ok(mut g) = inflight().lock() {
            g.remove(&self.key);
        }
    }
}

/// 现在有哪些任务在跑（界面显示"生成中"用；也是排错时"到底卡在哪一类"的答案）。
pub fn inflight_jobs() -> Vec<String> {
    inflight()
        .lock()
        .map(|g| g.iter().cloned().collect())
        .unwrap_or_default()
}

/// 等同名任务结束（任务位被释放）。返回 `true` = 已释放；`false` = 等满 `max` 它还在跑。
///
/// 为什么要等、而不是直接报"正在生成中"（用户 2026-12-10：「原文精讲试了好多遍都失败」）：
/// 原来第二个请求只等 2.5 秒就报错，界面把它标成红色的「失败」——
/// 可第一个任务其实还在正常跑，几十秒后就成功落库了，用户看到的是一个假失败。
/// 现在第二个请求等第一个跑完，再去读它落库的结果：照样不重复调用模型。
pub fn wait_job_released(key: &str, max: Duration) -> bool {
    let start = std::time::Instant::now();
    loop {
        let busy = inflight().lock().map(|g| g.contains(key)).unwrap_or(false);
        if !busy {
            return true;
        }
        if start.elapsed() >= max {
            return false;
        }
        std::thread::sleep(Duration::from_millis(200));
    }
}

/// 每个任务位**最近一次失败**的原因（键同 [`begin_job`]）。
///
/// 等在后面的请求（见 [`wait_job_released`]）发现前一个任务没留下结果时，
/// 要把**它的真实原因**告诉用户，而不是自己再调一遍模型（那等于用户点一次付两次钱）。
/// 每次拿到任务位时清掉旧的（[`clear_job_error`]），所以读到的永远是"刚才那一次"的。
static JOB_ERRORS: std::sync::OnceLock<std::sync::Mutex<std::collections::HashMap<String, String>>> =
    std::sync::OnceLock::new();

fn job_errors() -> &'static std::sync::Mutex<std::collections::HashMap<String, String>> {
    JOB_ERRORS.get_or_init(|| std::sync::Mutex::new(std::collections::HashMap::new()))
}

/// 记下这个任务位这一次的失败原因（在任务位释放**之前**调，等在后面的请求才读得到）。
pub fn set_job_error(key: &str, msg: &str) {
    if let Ok(mut g) = job_errors().lock() {
        g.insert(key.to_string(), msg.to_string());
    }
}

/// 这个任务位最近一次的失败原因（没有 = 上一次没失败，或从没跑过）。
pub fn job_error(key: &str) -> Option<String> {
    job_errors().lock().ok().and_then(|g| g.get(key).cloned())
}

/// 新的一次开始了：旧的失败原因作废。
pub fn clear_job_error(key: &str) {
    if let Ok(mut g) = job_errors().lock() {
        g.remove(key);
    }
}

fn pct(v: f64) -> String {
    format!("{:.0}%", v * 100.0)
}

/// 该录音的累计成本（用户要求"成本可见"）。
///
/// 2026-09 起分两行报命中率，原因是真机日志暴露了误报：
///   * **总命中率** —— 把所有调用算进去。摘要分块那几次天生 0%，
///     会把总命中率拉低（真机上 62%），单看它容易以为前缀对齐没生效；
///   * **可共享调用的命中率** —— 只算"本可以与同批共享前缀"的调用。
///     这一项才是"前缀对齐有没有生效"的指标（真机上 93~96%）。
///
/// 告警只挂在后者上：告警说真话才有意义，否则用户会学会忽略它。
pub fn cost_line(key: &str) -> String {
    let m = match stats().lock() {
        Ok(m) => m,
        Err(_) => return String::new(),
    };
    match m.get(key) {
        None => "本条录音本次没有发生模型调用".to_string(),
        Some(s) => {
            let total = match s.cache_hit_rate() {
                Some(r) => pct(r),
                None => "未知（服务商没回缓存字段）".to_string(),
            };
            let share = match s.share_hit_rate() {
                Some(r) => {
                    let warn = if s.share_hit_tokens + s.share_miss_tokens > 2_000 && r < 0.5 {
                        "（偏低：检查提示词前缀里是否混进了会变的内容）"
                    } else {
                        ""
                    };
                    format!(
                        "｜可共享的调用命中率 {}{}（命中 {} / 未命中 {}）",
                        pct(r),
                        warn,
                        s.share_hit_tokens,
                        s.share_miss_tokens
                    )
                }
                // 全是分块类调用时没有"可共享"样本，别硬算
                None => String::new(),
            };
            // 建缓存那次单列出来：它是"必然全未命中"的一笔，不算故障。
            // （2026-09-29 之前它混在可共享命中率里，用户看到 0% 以为前缀对齐坏了。）
            let warm = if s.warm_tokens > 0 {
                format!("｜建缓存的首次调用 {} token（必然未命中）", s.warm_tokens)
            } else {
                String::new()
            };
            format!(
                "成本：本条录音累计 {} 次模型调用（其中重试 {} 次），\
                 token 累计 in={} out={}（合计 {}）；\
                 前缀缓存命中率 {}（命中 {} / 未命中 {}）{}{}",
                s.calls,
                s.retries,
                s.prompt_tokens,
                s.completion_tokens,
                s.prompt_tokens + s.completion_tokens,
                total,
                s.cache_hit_tokens,
                s.cache_miss_tokens,
                share,
                warm
            )
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn classify_splits_retryable_from_fatal() {
        // 冒烟：鉴权/参数类不重试，网络/超时类重试，超长单独一类
        assert_eq!(classify("API 返回 401：invalid api key"), FailKind::Fatal);
        assert_eq!(classify("API 返回 400：bad request"), FailKind::Fatal);
        assert_eq!(classify("无法连接 API（timed out）"), FailKind::Retryable);
        assert_eq!(classify("API 返回 429：rate limit"), FailKind::Retryable);
        assert_eq!(classify("This model's maximum context length is 128000"), FailKind::TooLong);
    }

    #[test]
    fn retry_stops_after_confirmed_limit() {
        let mut calls = 0;
        let r = with_retry(
            "测试",
            2,
            |_b: u32| { calls += 1; Err("网络中断".to_string()) },
            |_| {},
        );
        assert!(r.is_err());
        assert_eq!(calls, 3, "首次 + 2 次重试 = 3 次调用（用户确认的上限）");
        assert!(r.unwrap_err().contains("已自动重试 2 次"));
    }

    #[test]
    fn retry_succeeds_on_second_attempt() {
        let mut calls = 0;
        let r = with_retry(
            "测试",
            2,
            |_b: u32| {
                calls += 1;
                if calls == 1 {
                    Err("连接被重置".to_string())
                } else {
                    Ok("{\"ok\":1}".to_string())
                }
            },
            |_| {},
        );
        assert_eq!(r.unwrap(), "{\"ok\":1}");
        assert_eq!(calls, 2);
    }

    #[test]
    fn fatal_is_not_retried() {
        let mut calls = 0;
        let r = with_retry(
            "测试",
            2,
            |_b: u32| { calls += 1; Err("API 返回 403：forbidden".into()) },
            |_| {},
        );
        assert!(r.is_err());
        assert_eq!(calls, 1, "鉴权失败不该再花钱");
    }

    /// 内容超长时，重试必须**真的把输入裁短**（以前是原样重发一次，白花钱）
    #[test]
    fn too_long_retry_actually_shrinks_the_input() {
        let seen = std::cell::RefCell::new(Vec::<u32>::new());
        let r = with_retry(
            "测试",
            2,
            |budget: u32| {
                seen.borrow_mut().push(budget);
                // 永远报超长：用来观察"第二次尝试的预算"
                Err("This model's maximum context length is 128000".to_string())
            },
            |_| {},
        );
        assert!(r.is_err());
        let budgets = seen.borrow().clone();
        assert_eq!(budgets, vec![100, TOO_LONG_BUDGET], "第二次必须以缩小后的预算重试");
        assert!(
            r.unwrap_err().contains("仍然超长"),
            "第二次仍超长时要给出可操作的说明"
        );
        // 普通重试（网络类）不该改预算，否则会白白丢掉前缀缓存
        let seen2 = std::cell::RefCell::new(Vec::<u32>::new());
        let n = std::cell::Cell::new(0);
        let _ = with_retry(
            "测试",
            2,
            |budget: u32| {
                seen2.borrow_mut().push(budget);
                n.set(n.get() + 1);
                if n.get() < 3 {
                    Err("网络中断".to_string())
                } else {
                    Ok("{}".to_string())
                }
            },
            |_| {},
        );
        assert!(
            seen2.borrow().iter().all(|b| *b == 100),
            "网络类重试必须原样重发（改了输入就命中不了前缀缓存）"
        );
    }

    /// 真实故障回归（2026-09）：精讲/术语表报"没有可解析的 JSON"，
    /// 而模型输出是**中途断掉的嵌套 JSON**。
    ///
    /// 用用户截图里的那段做样本 —— 它的形状是 `{ [ { [ {`，
    /// 正是旧修补逻辑（先补完所有 `]` 再补所有 `}`）救不回来的那种。
    #[test]
    fn truncated_nested_json_is_repaired() {
        // 断在 steps 数组里的一个 step 对象中间
        let raw = r#"{"flows":[{"title":"加洛林帝国的行政控制流程","steps":[{"text":"将帝国划分为伯爵领。"#;
        let v = parse_json_tolerant(raw).expect("嵌套被截断的 JSON 必须能修补");
        assert_eq!(v["flows"][0]["title"], "加洛林帝国的行政控制流程");
        assert_eq!(v["flows"][0]["steps"][0]["text"], "将帝国划分为伯爵领。");
    }

    /// 截断到"一个闭括号都没有"时也要能救（旧代码在这条路上根本不会尝试修补：
    /// json_slice 找不到闭括号就直接放弃了）
    #[test]
    fn truncated_json_without_any_closing_bracket_is_repaired() {
        let raw = "```json\n{\"terms\":[{\"term\":\"forza\",\"zh\":\"力\"";
        let v = parse_json_tolerant(raw).expect("没有闭括号也必须能修补");
        assert_eq!(v["terms"][0]["term"], "forza");
        assert_eq!(v["terms"][0]["zh"], "力");
    }

    /// 断在字符串中间：要先把引号补上，否则补出来的括号会被当成字符串内容
    #[test]
    fn truncated_inside_a_string_is_repaired() {
        let raw = r#"{"chapters":[{"start_ms":12345,"title":"牛顿三定律"#;
        let v = parse_json_tolerant(raw).expect("断在字符串里也要能修补");
        assert_eq!(v["chapters"][0]["title"], "牛顿三定律");
    }

    /// 补出来的括号顺序必须正确（`}]}]\}` 而不是 `]]}}}`）
    #[test]
    fn repair_closes_brackets_in_reverse_open_order() {
        let fixed = repair_json(r#"{"a":[{"b":[{"c":"d"#);
        assert_eq!(fixed, r#"{"a":[{"b":[{"c":"d"}]}]}"#);
        // 真的能被 serde 解析（等于把上面的断言落到实际解析器上）
        assert!(serde_json::from_str::<serde_json::Value>(&fixed).is_ok());
    }

    #[test]
    fn tolerant_json_handles_fences_and_truncation() {        let a = parse_json_tolerant("```json\n{\"chapters\":[1,2]}\n```").unwrap();
        assert_eq!(a["chapters"][1], 2);
        let b = parse_json_tolerant("好的，结果是：{\"chapters\":[{\"t\":\"x\"}]} 以上").unwrap();
        assert_eq!(b["chapters"][0]["t"], "x");
        // 被截断的输出（缺 ] 与 }）也要能救回来
        let c = parse_json_tolerant("{\"chapters\":[{\"t\":\"x\"},").unwrap();
        assert_eq!(c["chapters"][0]["t"], "x");
        // 尾随逗号
        let d = parse_json_tolerant("{\"a\":1,}").unwrap();
        assert_eq!(d["a"], 1);
        // 截断的输出中途有一个完整的小数组（讲义里的 refs_ms）：不能只修到那个 `]` 为止、把后面全丢了
        let e = parse_json_tolerant(
            "{\"title\":\"T\",\"sections\":[{\"heading\":\"H\",\"refs_ms\":[0],\"blocks\":[{\"type\":\"para\",\"text\":\"讲到一半",
        )
        .unwrap();
        assert_eq!(e["sections"][0]["blocks"][0]["text"], "讲到一半", "截断点之前的内容要全部保住");
        // 正常 JSON 后面跟一句话：仍然只取 JSON 本身
        let f = parse_json_tolerant("{\"a\":[1]} 以上就是结果").unwrap();
        assert_eq!(f["a"][0], 1);
    }

    #[test]
    fn cap_text_keeps_head_and_tail() {
        let s: String = (0..100).map(|i| char::from(b'a' + (i % 26) as u8)).collect();
        let c = cap_text(&s, 20);
        assert!(c.chars().count() > 20, "省略标记会让总长略超上限，但正文被压到 20 字符内");
        assert!(c.contains("中间省略"));
        assert!(c.starts_with(&s[..5]));
        assert!(c.trim_end().ends_with(&s[s.len() - 3..]));
    }

    /// 建缓存那次调用不能算进"可共享的调用命中率"（2026-09-29 用户被 0% 误导过）。
    #[test]
    fn warmup_call_is_not_counted_as_shareable() {
        let key = "unit-test-warmup";
        let u = |hit: u64, miss: u64| UsageRec {
            prompt_tokens: hit + miss,
            completion_tokens: 10,
            cache_hit_tokens: hit,
            cache_miss_tokens: miss,
        };
        // 第 1 次：建缓存 → 全未命中，但不该出现在"可共享"里
        note_call(key, 0, u(0, 10_000), true);
        assert_eq!(cost_stat(key).share_hit_tokens + cost_stat(key).share_miss_tokens, 0,
                   "首次调用（建缓存）不算可共享");
        assert_eq!(cost_stat(key).warm_tokens, 10_000, "首次调用的输入单独记账");
        // 第 2、3 次：应当命中（前缀对齐生效）
        note_call(key, 0, u(9_000, 1_000), true);
        note_call(key, 0, u(9_000, 1_000), true);
        let s = cost_stat(key);
        let rate = s.share_hit_rate().expect("有可共享样本");
        assert!((rate - 0.9).abs() < 1e-9, "可共享命中率 = 9000/10000，实得 {rate}");
        let line = cost_line(key);
        assert!(!line.contains("偏低"), "命中率 90% 不该告警：{line}");
        assert!(line.contains("建缓存的首次调用"), "成本行要说清必然未命中的那一笔：{line}");
    }

    /// 同一个 (录音, 分类) 同时只允许一个任务在跑 —— 重复点击不该再花一次钱。
    #[test]
    fn only_one_job_per_key() {
        let key = "unit-test-inflight";
        let g1 = begin_job(key).expect("第一个应当拿到任务位");
        assert!(begin_job(key).is_none(), "同名任务在跑时，第二个必须被挡住");
        assert!(inflight_jobs().iter().any(|k| k == key), "在跑列表里能看到它");
        drop(g1);
        let g2 = begin_job(key).expect("释放后可以再跑");
        drop(g2);
        assert!(!inflight_jobs().iter().any(|k| k == key), "释放后不在列表里");
    }

    /// 第二个请求要**等到**第一个跑完（而不是 2.5 秒就报"正在生成中"——那会被界面标成假失败）。
    #[test]
    fn wait_job_released_waits_for_running_job() {
        let key = "unit-test-wait-release";
        let g = begin_job(key).expect("拿到任务位");
        let t0 = std::time::Instant::now();
        let h = std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(600));
            drop(g);
        });
        assert!(wait_job_released(key, Duration::from_secs(10)), "第一个跑完后应当返回 true");
        let waited = t0.elapsed();
        assert!(waited >= Duration::from_millis(550), "必须真的等到释放，实际只等了 {waited:?}");
        assert!(waited < Duration::from_secs(5), "释放后要很快醒来，实际等了 {waited:?}");
        h.join().unwrap();
        assert!(wait_job_released(key, Duration::from_millis(1)), "没人占着时立即返回 true");
    }

    /// 等满上限还没跑完：返回 false（调用方据此告诉用户"还在后台跑"），而且不会把任务位抢走。
    #[test]
    fn wait_job_released_gives_up_after_max() {
        let key = "unit-test-wait-timeout";
        let g = begin_job(key).expect("拿到任务位");
        assert!(!wait_job_released(key, Duration::from_millis(300)), "一直占着就该等满后返回 false");
        assert!(begin_job(key).is_none(), "等待方不能把别人的任务位释放掉");
        drop(g);
    }

    /// 失败原因：记下 → 等在后面的人读到；新的一次开始时清掉旧的。
    #[test]
    fn job_error_roundtrip() {
        let key = "unit-test-job-error";
        clear_job_error(key);
        assert_eq!(job_error(key), None);
        set_job_error(key, "精讲：第 1 次调用失败（超时）");
        assert_eq!(job_error(key).as_deref(), Some("精讲：第 1 次调用失败（超时）"));
        clear_job_error(key);
        assert_eq!(job_error(key), None, "新的一次开始后不能再读到上一次的失败");
    }
}
