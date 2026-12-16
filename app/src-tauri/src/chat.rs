//! 录音 AI 对话（用户 2026-09 要求）
//!
//! 设计约束（都是用户明确指定的）：
//!   1. **一一对应**：每条录音只有一份对话，打开就是延续同一份记录；
//!   2. **永久保存**：落盘在 `<数据目录>\ChatRecords\<video_id>\`，重启/关页面都不丢；
//!   3. **跨对话可检索**：AI 每次作答都能看到**其它录音**聊过什么（摘要进上下文）；
//!   4. **上传文件归位**：文件存在该对话自己的 `files\` 里，不散落；
//!   5. **只在删除录音时级联删除**（挂在 library_cmd.rs 的 delete_content 上，走既有确认流程）；
//!   6. **不得编造**：提示词明确"只能依据给定资料回答，引用历史只能引用摘要里确实有的"。
//!
//! 目录结构：
//! ```text
//! <数据目录>\ChatRecords\
//!     index.json                 ← 检索索引（所有对话的元信息，跨对话列表用它）
//!     <video_id>\
//!         chat.json              ← 完整对话（消息 + 上传文件元信息）
//!         files\<原名>            ← 用户上传的原始文件
//!         files\<原名>.txt        ← 抽出来的文本（给模型看的，原始文件保持不动）
//! ```

use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::analysis;
use crate::app_paths;

/// 单元测试用的根目录（只有测试会设；正式运行永远走数据目录）
#[cfg(test)]
static TEST_ROOT: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();

/// 对话记录的根目录（数据目录下的 `ChatRecords`）
pub fn root() -> PathBuf {
    #[cfg(test)]
    {
        if let Some(p) = TEST_ROOT.get() {
            return p.clone();
        }
    }
    app_paths().data.join("ChatRecords")
}

pub fn dir(video_id: &str) -> PathBuf {
    root().join(video_id)
}

pub fn files_dir(video_id: &str) -> PathBuf {
    dir(video_id).join("files")
}

fn record_path(video_id: &str) -> PathBuf {
    dir(video_id).join("chat.json")
}

fn index_path() -> PathBuf {
    root().join("index.json")
}

/// 上传的文件（元信息进 chat.json；原文与抽取文本落在 files\ 下）
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UploadedFile {
    /// 用户看到的名字（原始文件名）
    pub name: String,
    /// 落盘名（同名文件会加序号，避免互相覆盖）
    pub stored: String,
    pub size: u64,
    /// text | image | unsupported
    pub kind: String,
    /// 解析结果说明（"PDF 12 页"、"文本（utf-8）"…）或失败原因
    pub note: String,
    pub chars: usize,
    pub added_at: String,
    /// 图片是否**已经随某一次提问发给过模型**（用户 2026-09 定的策略：图片"只发当轮"）。
    ///
    /// 为什么用持久化标记而不是"看第几条消息"：对话是长期的、随时可能重开，
    /// 用消息序号推"哪一轮"很容易在重开、删消息、失败重试之后算错。
    /// 一个明确的布尔位不会算错，而且重开后行为一致。
    /// 老记录里没有这个字段 → 默认 false → 会再发一次（可接受）。
    #[serde(default)]
    pub sent_to_model: bool,
}

/// 一条消息
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatMessage {
    /// user | assistant
    pub role: String,
    pub content: String,
    pub at: String,
    /// 这条提问引用了哪些上传文件（文件名）
    #[serde(default)]
    pub files: Vec<String>,
    /// 模型回答失败时的标记（内容里是错误说明，不是模型输出）
    #[serde(default)]
    pub error: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ChatRecord {
    pub video_id: String,
    /// 录音名（导出文件名直接用它，见 §导出）
    pub title: String,
    pub created_at: String,
    pub updated_at: String,
    #[serde(default)]
    pub messages: Vec<ChatMessage>,
    #[serde(default)]
    pub files: Vec<UploadedFile>,
}

/// 索引条目：跨对话列表与"AI 知道之前聊过什么"都靠它
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChatIndexEntry {
    pub video_id: String,
    pub title: String,
    pub updated_at: String,
    pub message_count: usize,
    pub file_count: usize,
}

fn now() -> String {
    // 复用 record.rs 的本地时间实现，保持全项目时间格式一致
    crate::record::chrono_like_now()
}

fn now_iso() -> String {
    // 排序用：YYYY-MM-DDTHH:MM:SS（本地时区，够用且可读）
    let s = now();
    s.replace(' ', "T") + ":00"
}

/// 录音名（从数据库取；重命名后自动跟上 —— 导出文件名规则要求"与录音名完全一致"）
pub fn title_of(video_id: &str) -> String {
    let paths = app_paths();
    crate::db::get_videometa(&paths.db, video_id)
        .ok()
        .flatten()
        .and_then(|m| m.title)
        .filter(|t| !t.trim().is_empty())
        .unwrap_or_else(|| video_id.to_string())
}

/// 读一份对话；不存在就按录音名建一份空的（**不新建第二个对话**）
pub fn load_or_create(video_id: &str, title: &str) -> Result<ChatRecord, String> {
    let p = record_path(video_id);
    if p.is_file() {
        let raw = std::fs::read_to_string(&p).map_err(|e| format!("读取对话记录失败：{e}"))?;
        let mut rec: ChatRecord = serde_json::from_str(&raw)
            .map_err(|e| format!("对话记录损坏（{e}）：{}", p.display()))?;
        // 录音被重命名过 → 标题跟着更新（导出文件名也就会跟着变）
        if !title.is_empty() && rec.title != title {
            rec.title = title.to_string();
            let _ = save(&mut rec);
        }
        return Ok(rec);
    }
    std::fs::create_dir_all(files_dir(video_id)).map_err(|e| format!("建对话目录失败：{e}"))?;
    let mut rec = ChatRecord {
        video_id: video_id.to_string(),
        title: title.to_string(),
        created_at: now_iso(),
        updated_at: now_iso(),
        messages: Vec::new(),
        files: Vec::new(),
    };
    save(&mut rec)?;
    Ok(rec)
}

/// 读写对话记录的锁（同一进程内）。见 [`update_record`]。
fn record_lock() -> std::sync::MutexGuard<'static, ()> {
    static LOCK: std::sync::OnceLock<std::sync::Mutex<()>> = std::sync::OnceLock::new();
    LOCK.get_or_init(|| std::sync::Mutex::new(()))
        .lock()
        .unwrap_or_else(|e| e.into_inner())
}

/// 加锁读一份对话（不存在就建一份空的）。加锁是为了不读到另一个线程**写到一半**的文件。
pub fn read_record(video_id: &str, title: &str) -> Result<ChatRecord, String> {
    let _g = record_lock();
    load_or_create(video_id, title)
}

/// 改一份对话记录的唯一入口：**加锁 → 读盘上最新的 → 改 → 存**，返回改完的记录。
///
/// 为什么（用户 2026-12-12 报「对话一换页面就消失」时一起查出来的）：以前各命令都是
/// "开头读一份 → 中间干很久的活（调模型几分钟 / 识别扫描件几十秒）→ 最后把手里那份整份存回去"，
/// 两件事一交叠，后存的就把先存的改动冲掉：思考期间上传的附件从列表里消失、删掉的附件又回来、
/// 两问同时跑丢掉一问。现在耗时的活一律在锁外做完，只在这里短暂持锁读-改-写。
pub fn update_record(
    video_id: &str,
    title: &str,
    f: impl FnOnce(&mut ChatRecord),
) -> Result<ChatRecord, String> {
    let _g = record_lock();
    let mut rec = load_or_create(video_id, title)?;
    f(&mut rec);
    save(&mut rec)?;
    Ok(rec)
}

/// 只给无界面自检用：记录文件的展示路径
pub fn record_path_display(video_id: &str) -> String {
    record_path(video_id).to_string_lossy().to_string()
}

/// 落盘 + 刷新索引
pub fn save(rec: &mut ChatRecord) -> Result<(), String> {
    rec.updated_at = now_iso();
    std::fs::create_dir_all(files_dir(&rec.video_id))
        .map_err(|e| format!("建对话目录失败：{e}"))?;
    let text = serde_json::to_string_pretty(rec).map_err(|e| format!("序列化对话失败：{e}"))?;
    std::fs::write(record_path(&rec.video_id), text).map_err(|e| format!("写对话记录失败：{e}"))?;
    rebuild_index()
}

/// 重建 index.json（每次保存后刷新；条数不多，直接全量重建最简单也最不容易错）
pub fn rebuild_index() -> Result<(), String> {
    let mut out: Vec<ChatIndexEntry> = Vec::new();
    if let Ok(rd) = std::fs::read_dir(root()) {
        for e in rd.filter_map(|e| e.ok()) {
            let p = e.path().join("chat.json");
            if !p.is_file() {
                continue;
            }
            if let Ok(raw) = std::fs::read_to_string(&p) {
                if let Ok(rec) = serde_json::from_str::<ChatRecord>(&raw) {
                    out.push(ChatIndexEntry {
                        video_id: rec.video_id.clone(),
                        title: rec.title.clone(),
                        updated_at: rec.updated_at.clone(),
                        message_count: rec.messages.len(),
                        file_count: rec.files.len(),
                    });
                }
            }
        }
    }
    out.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
    std::fs::create_dir_all(root()).map_err(|e| format!("建 ChatRecords 失败：{e}"))?;
    let text = serde_json::to_string_pretty(&out).map_err(|e| format!("序列化索引失败：{e}"))?;
    std::fs::write(index_path(), text).map_err(|e| format!("写索引失败：{e}"))
}

/// 级联删除（只应由删录音调用，且已在界面上确认过）
pub fn delete_all(video_id: &str) -> Result<(), String> {
    let _g = record_lock(); // 别赶上另一个线程正在存这份记录（存到一半被删，或删完又被存回来半份）
    let d = dir(video_id);
    if d.is_dir() {
        std::fs::remove_dir_all(&d).map_err(|e| format!("删除对话记录失败：{e}"))?;
    }
    rebuild_index()
}

/// 删除单个上传文件（原文 + 抽取文本一起删）
pub fn delete_file(video_id: &str, stored: &str) -> Result<(), String> {
    let fd = files_dir(video_id);
    for cand in [fd.join(stored), fd.join(format!("{stored}.txt"))] {
        if cand.is_file() {
            let _ = std::fs::remove_file(&cand);
        }
    }
    Ok(())
}

/// 把文件名变成安全的落盘名（Windows 非法字符 + 重名加序号）
fn safe_stored_name(dir: &Path, name: &str) -> String {
    let mut base: String = name
        .chars()
        .map(|c| if r#"\/:*?"<>|"#.contains(c) { '_' } else { c })
        .collect();
    if base.trim().is_empty() {
        base = "file".to_string();
    }
    if !dir.join(&base).exists() {
        return base;
    }
    let (stem, ext) = match base.rsplit_once('.') {
        Some((s, e)) => (s.to_string(), format!(".{e}")),
        None => (base.clone(), String::new()),
    };
    for i in 2..1000 {
        let cand = format!("{stem}({i}){ext}");
        if !dir.join(&cand).exists() {
            return cand;
        }
    }
    format!("{stem}-{}{ext}", std::process::id())
}

/// 调 Python 抽取文本（PDF/Word/Excel/文本类）；图片只登记不打字
pub fn extract_file_text(path: &Path) -> Result<(String, String, String, usize), String> {
    let py = crate::asr::python_exe()?;
    let script = app_paths().runtime.join("extract_text.py");
    if !py.is_file() || !script.is_file() {
        return Err(format!(
            "找不到解析器（{} 或 {}）",
            py.display(),
            script.display()
        ));
    }
    // ⚠️ 必须走 python_command（UTF-8 环境 + 不弹黑窗）：
    // 少了它，带 emoji 的 txt / md 会因 GBK 编码失败而"上传失败"，见该函数的说明。
    let out = python_command(&py)
        .arg(&script)
        .arg(path)
        .output()
        .map_err(|e| format!("启动解析器失败：{e}"))?;
    let stdout = String::from_utf8_lossy(&out.stdout);
    let line = stdout
        .lines()
        .rev()
        .find(|l| l.trim_start().starts_with('{'))
        .ok_or_else(|| format!("解析器没有返回结果：{}", String::from_utf8_lossy(&out.stderr)))?;
    let v: serde_json::Value =
        serde_json::from_str(line).map_err(|e| format!("解析器输出无法解析：{e}"))?;
    if v.get("ok").and_then(|b| b.as_bool()) != Some(true) {
        let err = v.get("error").and_then(|s| s.as_str()).unwrap_or("解析失败");
        let hint = v.get("hint").and_then(|s| s.as_str()).unwrap_or("");
        return Err(if hint.is_empty() {
            err.to_string()
        } else {
            format!("{err}（建议：{hint}）")
        });
    }
    let kind = v.get("kind").and_then(|s| s.as_str()).unwrap_or("text").to_string();
    let note = v.get("note").and_then(|s| s.as_str()).unwrap_or("").to_string();
    let text = v.get("text").and_then(|s| s.as_str()).unwrap_or("").to_string();
    let chars = v.get("chars").and_then(|n| n.as_u64()).unwrap_or(0) as usize;
    Ok((kind, note, text, chars))
}

/// 把抽取出来的文本写到 `<原文>.txt` 旁边（原始文件保持不动）
fn write_side_text(video_id: &str, stored: &str, text: &str) -> Result<(), String> {
    let p = files_dir(video_id).join(format!("{stored}.txt"));
    std::fs::write(&p, text).map_err(|e| format!("写解析结果失败：{e}"))
}

fn read_side_text(video_id: &str, stored: &str) -> Option<String> {
    std::fs::read_to_string(files_dir(video_id).join(format!("{stored}.txt"))).ok()
}

// ---------------------------------------------------------------------------
// 上下文拼装
// ---------------------------------------------------------------------------

/// 本录音的分析资料（转写 + 章节 + 摘要 + 精讲）——AI 回答的**唯一事实来源**
fn recording_material(video_id: &str, max_transcript_chars: usize) -> String {
    let paths = app_paths();
    let mut out = String::new();

    if let Ok(Some((payload, _, _, _))) = crate::db::load_analysis(&paths.db, video_id, "chapters") {
        out.push_str("\n【章节】\n");
        out.push_str(&payload);
        out.push('\n');
    }
    for (kind, label) in [("summary", "摘要"), ("structure", "精讲（讲义）")] {
        if let Ok(Some((payload, _, _, _))) = crate::db::load_analysis(&paths.db, video_id, kind) {
            out.push_str(&format!("\n【{label}】\n{payload}\n"));
        }
    }
    // 转写稿：长课只取开头 + 结尾（中间靠摘要/章节覆盖），并明确告诉模型被截断了
    let cues = crate::db::load_transcript(&paths.db, video_id, "refined")
        .or_else(|_| crate::db::load_transcript(&paths.db, video_id, "realtime"))
        .unwrap_or_default();
    if !cues.is_empty() {
        let rendered: Vec<String> = cues
            .iter()
            .map(|c| format!("[{}] {}", fmt_ms(c.start_ms), c.text.trim()))
            .collect();
        let joined = rendered.join("\n");
        if joined.chars().count() <= max_transcript_chars {
            out.push_str(&format!("\n【转写稿（完整）】\n{joined}\n"));
        } else {
            let head: String = joined.chars().take(max_transcript_chars / 2).collect();
            let tail: String = joined
                .chars()
                .rev()
                .take(max_transcript_chars / 2)
                .collect::<Vec<char>>()
                .into_iter()
                .rev()
                .collect();
            out.push_str(&format!(
                "\n【转写稿（过长，仅给开头与结尾；中间请用章节/摘要/精讲检索）】\n{head}\n……（中间省略）……\n{tail}\n"
            ));
        }
    }
    if out.trim().is_empty() {
        out.push_str("\n（这条录音还没有任何分析内容，只能依据用户上传的文件回答。）\n");
    }
    out
}

fn fmt_ms(ms: u64) -> String {
    let t = ms / 1000;
    format!("{:02}:{:02}", t / 60, t % 60)
}

/// 上传文件的可读文本（含"图片"的说明，让模型知道有图）。
///
/// ⚠️ 必须限长：这段文本进的是**每轮都会重发**的固定腿，
/// 一个 200 页 PDF 会让每一轮提问都重新计费一次（而且它排在前缀中间，
/// 一换文件后面的历史全部作废）。上限按"够用就行"给，超出的部分
/// 用首尾保留策略裁掉，并明确告诉模型"中间省略了"。
fn uploaded_material(video_id: &str, rec: &ChatRecord) -> String {
    const MAX_PER_FILE: usize = 8_000;
    const MAX_TOTAL: usize = 24_000;
    let mut out = String::new();
    for f in &rec.files {
        if out.chars().count() >= MAX_TOTAL {
            out.push_str("\n（其余上传文件因长度上限未展开）\n");
            break;
        }
        match f.kind.as_str() {
            "image" => out.push_str(&format!(
                "\n【上传的图片：{}】\n（图片已随消息一起提供给模型查看；{}）\n",
                f.name, f.note
            )),
            _ => {
                if let Some(t) = read_side_text(video_id, &f.stored) {
                    let body = crate::ai::cap_text(&t, MAX_PER_FILE);
                    out.push_str(&format!("\n【上传文件：{}（{}）】\n{}\n", f.name, f.note, body));
                }
            }
        }
    }
    out
}

/// 其它录音的对话摘要（**跨对话记忆**）
///
/// 只给"每条对话的第一问 + 最后一问一答"，并整体限量：
/// 目的是让模型知道"之前聊过什么/定了什么"，而不是把全部历史塞进上下文。
fn other_chats_digest(video_id: &str, max_chars: usize) -> String {
    let mut out = String::new();
    let mut entries: Vec<ChatRecord> = Vec::new();
    if let Ok(rd) = std::fs::read_dir(root()) {
        for e in rd.filter_map(|e| e.ok()) {
            let p = e.path().join("chat.json");
            if !p.is_file() {
                continue;
            }
            if let Ok(raw) = std::fs::read_to_string(&p) {
                if let Ok(rec) = serde_json::from_str::<ChatRecord>(&raw) {
                    if rec.video_id != video_id && !rec.messages.is_empty() {
                        entries.push(rec);
                    }
                }
            }
        }
    }
    entries.sort_by(|a, b| b.updated_at.cmp(&a.updated_at));
    for rec in entries {
        if out.chars().count() >= max_chars {
            break;
        }
        let mut block = format!("\n--- 录音「{}」（{} 条消息）---\n", rec.title, rec.messages.len());
        if let Some(first_q) = rec.messages.iter().find(|m| m.role == "user") {
            block.push_str(&format!("最早问过：{}\n", trim_chars(&first_q.content, 120)));
        }
        let tail: Vec<&ChatMessage> = rec.messages.iter().rev().take(2).collect();
        for m in tail.into_iter().rev() {
            let who = if m.role == "user" { "用户" } else { "AI" };
            block.push_str(&format!("{}：{}\n", who, trim_chars(&m.content, 200)));
        }
        out.push_str(&block);
    }
    out
}

fn trim_chars(s: &str, n: usize) -> String {
    let t: String = s.chars().take(n).collect();
    if s.chars().count() > n {
        format!("{t}…")
    } else {
        t
    }
}

/// 组装给模型的消息数组。
///
/// ===== 排布规则（2026-09 重排，直接决定多轮对话的缓存命中率）=====
///
/// ```text
/// [system]  角色规则 + 本录音名 + 录音资料 + 上传文件（文本）+ 其它录音摘要
/// [history] 历史：最早 2 条 + （中间省略标记）+ 最近 N 条
/// [user]    本轮提问（单独一条，内容只有问题本身）
/// [user]    图片（**只发"还没发过"的那一轮**，且放在最后）
/// ```
///
/// 三条规矩，理由分别如下：
///
/// **1）越稳定的越靠前：规则 → 资料 → 上传文件 → 摘要 → 历史 → 提问。**
/// 前缀缓存只认"从头逐字节相同"。任何一块变动，它**之后**的全部作废。
///
/// **2）图片只发当轮，而且必须放在最后一条**（用户 2026-09 定的策略）。
/// 图片 base64 之后能到几百万字符，是整条提示词里最贵的一块，每轮都发 = 每轮重读一遍。
/// 既然只发一次，就**必须放在末尾**：若放在 system 之后（靠前的位置），
/// 第二轮没有图片，前缀会在"该出现图片却没有"的地方直接断掉，
/// 前面的资料与历史跟着全部作废；放末尾则只有图片那一小段不共享，
/// 第二轮仍能盖住第一轮的整条前缀。
/// （曾为"每轮都发"把图片放在 system 之后 —— 那个布局配"只发当轮"是错的，别再改回去。）
///
/// **3）'其它录音摘要'留在 system 末尾。**
/// 曾经想过把它挪到最后，推演下来反而更差：它在 system 末尾时，只要别处没有新对话，
/// 整条前缀（资料 + 摘要 + 历史 + 上一轮问答）全部可复用；挪到最后则每轮都从
/// "上一条提问之后"断开，永久损失摘要那一整段。它一变，损失的只是"它之后"的部分。
///
/// 另外：本轮提问必须是**最后一条文本消息且只有问题本身** —— 下一轮会把它逐字重放
/// 进历史，而上一轮的模型输出会作为"输出结束位置"被服务端持久化成缓存单元，
/// 两边逐字节对齐，第 2 轮就能吃到第 1 轮的全部前缀。
pub fn build_messages(
    video_id: &str,
    rec: &ChatRecord,
    question: &str,
    history_limit: usize,
) -> Vec<serde_json::Value> {
    // ① system：按"稳定性从高到低"排列，摘要在最后（它是最容易变的那块）
    let system = format!(
        "你是这条录音的助教。回答规则（必须遵守）：\n\
         1. **只能依据下面给出的「本录音资料」和「用户上传的文件」回答**，不要用资料之外的知识补细节；\n\
         2. 引用其它录音的对话时，只能引用「其它录音的对话摘要」里**确实存在**的内容，**严禁编造**\n\
         之前没聊过的结论、决定或安排；摘要里没有的，就说「之前的对话里没有提到」；\n\
         3. 资料里查不到就直说「这条录音里没有提到」，不要猜；\n\
         4. 回答用中文，简洁分点；引用时间点用 [分:秒] 格式（资料里给过时间戳）；\n\
         5. 用户上传的文件也是资料的一部分，可以据此回答（要说清是来自哪个文件）。\n\
         \n===== 本录音：{} =====\n{}\n\
         \n===== 用户上传的文件 =====\n{}\n\
         \n===== 其它录音的对话摘要（仅供你知道之前聊过什么）=====\n{}\n",
        rec.title,
        recording_material(video_id, 24000),
        uploaded_material(video_id, rec),
        other_chats_digest(video_id, 6000),
    );

    let mut msgs: Vec<serde_json::Value> = vec![serde_json::json!({
        "role": "system",
        "content": system,
    })];

    // ② 历史：保留最早的 2 条（对话起点，也是前缀的稳定头部）+ 最近 N 条。
    //
    // 为什么不从头部丢（老写法）：丢头部 = 前缀每轮整体平移 = 缓存全废。
    // 省略标记插在固定位置，它每次只变几个字，而那个位置本来就是"即将分歧"的地方，
    // 所以标上去不额外损失命中率，却能让模型知道这里有断档。
    const HEAD_KEEP: usize = 2;
    let live: Vec<&ChatMessage> = rec.messages.iter().filter(|m| !m.error).collect();
    let head = live.len().min(HEAD_KEEP);
    let tail_from = live.len().saturating_sub(history_limit).max(head);
    for m in &live[..head] {
        msgs.push(serde_json::json!({ "role": m.role, "content": m.content }));
    }
    if tail_from > head {
        msgs.push(serde_json::json!({
            "role": "assistant",
            "content": format!("（中间 {} 条消息已省略）", tail_from - head),
        }));
    }
    for m in &live[tail_from..] {
        msgs.push(serde_json::json!({ "role": m.role, "content": m.content }));
    }

    // ③ 本轮提问：单独一条，内容只有问题本身（理由见函数头最后一段）
    msgs.push(serde_json::json!({ "role": "user", "content": question }));

    // ④ 图片：只发**还没发过**的那些（用户策略：只发当轮），最多 2 张、每张 ≤4MB。
    //    放在最后一条 —— 理由见函数头第 2 条（放前面会让第二轮的前缀直接断掉）。
    let mut images: Vec<serde_json::Value> = Vec::new();
    for f in rec
        .files
        .iter()
        .filter(|f| f.kind == "image" && !f.sent_to_model)
        .take(2)
    {
        let p = files_dir(video_id).join(&f.stored);
        let Ok(bytes) = std::fs::read(&p) else { continue };
        if bytes.len() > 4 * 1024 * 1024 {
            continue;
        }
        let mime = match p
            .extension()
            .and_then(|s| s.to_str())
            .map(|s| s.to_ascii_lowercase())
            .as_deref()
        {
            Some("png") => "image/png",
            Some("gif") => "image/gif",
            Some("webp") => "image/webp",
            _ => "image/jpeg",
        };
        images.push(serde_json::json!({
            "type": "image_url",
            "image_url": { "url": format!("data:{mime};base64,{}", base64_encode(&bytes)) }
        }));
    }
    if !images.is_empty() {
        let mut parts = vec![serde_json::json!({
            "type": "text",
            "text": "（用户上传的图片，见下。注意：它只会随这一轮发送一次。）"
        })];
        parts.extend(images);
        msgs.push(serde_json::json!({ "role": "user", "content": parts }));
    }

    msgs
}

/// 生成一轮回答（界面 `chat_ask` 与命令行 `--chat-ask` 共用，保证两边行为一致）。
///
/// `web` = 本轮允许联网（对话输入框左边的「联网」开关，默认开，2026-10-28 用户定）：
/// 把三个联网工具交给模型，模型要查就替它查（`web_tools`），查完把结果塞回去再问，最多 `MAX_ROUNDS` 轮；
/// 最后一轮用 `tool_choice: none` 逼它作答。用到网上资料时，回答末尾附「联网来源」（Markdown 链接，界面里点了用浏览器打开）。
/// 全部联网都失败、又没查到任何东西时，在回答前写明"以下只根据课堂资料回答"。
///
/// 返回 (回答, 本轮**所有**请求的用量合计) —— 工具循环会发好几次请求，只记最后一次就把成本算少了。
pub fn answer(
    cfg: &crate::settings::AiConfig,
    video_id: &str,
    rec: &ChatRecord,
    question: &str,
    web: bool,
) -> (Result<String, String>, crate::ai::UsageRec) {
    let mut msgs = build_messages(video_id, rec, question, 16);
    let mut usage = crate::ai::UsageRec::default();
    fn add(sum: &mut crate::ai::UsageRec, u: crate::ai::UsageRec) {
        sum.prompt_tokens += u.prompt_tokens;
        sum.completion_tokens += u.completion_tokens;
        sum.cache_hit_tokens += u.cache_hit_tokens;
        sum.cache_miss_tokens += u.cache_miss_tokens;
    }
    if !web {
        let r = analysis::chat_messages(cfg, &msgs, 180, false, analysis::dialog_opts());
        add(&mut usage, crate::ai::take_last_usage());
        return (r, usage);
    }

    // 联网说明插在本轮提问之前（提问后面可能还跟着一条图片消息）：前面的系统提示和历史不动，前缀缓存照常命中
    let q_at = msgs
        .iter()
        .rposition(|m| m.get("content").and_then(|c| c.as_str()) == Some(question))
        .unwrap_or(msgs.len().saturating_sub(1));
    msgs.insert(q_at, serde_json::json!({ "role": "system", "content": crate::web_tools::guidance() }));

    let specs = crate::web_tools::specs();
    let mut actions: Vec<String> = Vec::new();
    let mut failures: Vec<String> = Vec::new();
    let mut sources: Vec<(String, String)> = Vec::new();
    let mut round = 0;
    let text = loop {
        let last = round >= crate::web_tools::MAX_ROUNDS;
        let msg = analysis::chat_turn(
            cfg,
            &msgs,
            Some((&specs, if last { "none" } else { "auto" })),
            180,
            false,
            analysis::dialog_opts(),
        );
        add(&mut usage, crate::ai::take_last_usage());
        let msg = match msg {
            Ok(m) => m,
            Err(e) => return (Err(e), usage),
        };
        let calls: Vec<serde_json::Value> = msg
            .get("tool_calls")
            .and_then(|c| c.as_array())
            .cloned()
            .unwrap_or_default();
        if calls.is_empty() || last {
            break msg.get("content").and_then(|c| c.as_str()).unwrap_or("").to_string();
        }
        // 整条 assistant 消息原样放回历史（含 tool_calls；DeepSeek 思考模式下还有 reasoning_content，必须一起传回）
        msgs.push(msg.clone());
        for c in &calls {
            let id = c.get("id").and_then(|v| v.as_str()).unwrap_or("").to_string();
            let name = c.pointer("/function/name").and_then(|v| v.as_str()).unwrap_or("");
            let args = c.pointer("/function/arguments").and_then(|v| v.as_str()).unwrap_or("{}");
            let r = crate::web_tools::run(name, args);
            eprintln!("[chat][web] {}{}", r.action, r.error.as_ref().map(|e| format!(" → 失败：{e}")).unwrap_or_default());
            actions.push(r.action.clone());
            if let Some(e) = r.error {
                failures.push(e);
            }
            for s in r.sources {
                if !sources.iter().any(|(_, u)| *u == s.1) {
                    sources.push(s);
                }
            }
            msgs.push(serde_json::json!({ "role": "tool", "tool_call_id": id, "content": r.content }));
        }
        round += 1;
    };

    if text.trim().is_empty() {
        return (Err("模型返回了空回答".to_string()), usage);
    }
    let mut out = String::new();
    if !failures.is_empty() && sources.is_empty() {
        out.push_str(&format!(
            "> 联网没有成功（{}），下面只根据课堂资料回答。\n\n",
            failures.first().cloned().unwrap_or_default()
        ));
    }
    out.push_str(text.trim());
    if !actions.is_empty() {
        out.push_str(&format!("\n\n🔎 本次联网：{}", actions.join("；")));
    }
    if !sources.is_empty() {
        out.push_str("\n\n**联网来源**\n");
        for (i, (title, url)) in sources.iter().enumerate() {
            let title = title.replace(['[', ']'], " ");
            out.push_str(&format!("{}. [{}]({})\n", i + 1, title.trim(), url));
        }
    }
    (Ok(out.trim_end().to_string()), usage)
}

/// 提问那一刻还没发给过模型的图片（落盘名）。这一问回答成功后，就给**这些**打「已发」。
///
/// 为什么要在提问时就记下来、而不是回答完再看：回答完存盘用的是盘上最新的记录（见 [`update_record`]），
/// 思考期间新传的图片也在里面 —— 它们这一问并没有发出去，要留到下一轮再发。
pub fn unsent_images(rec: &ChatRecord) -> Vec<String> {
    rec.files
        .iter()
        .filter(|f| f.kind == "image" && !f.sent_to_model)
        .map(|f| f.stored.clone())
        .collect()
}

/// 把一问一答接到记录上（调用方传进来的应当是**盘上最新的**记录，见 [`update_record`]）。
///
/// - `asked_at` / `asked_files`：提问那一刻的时间、当时有哪些附件（这一问引用的就是它们）；
/// - `sent_images`：提问时的 [`unsent_images`]。**只在模型成功回答之后**给它们打「已发」：
///   失败了要留着下一轮再发，否则用户会莫名丢掉那张图 ——
///   "只发当轮"这个策略本身已经够省了，不该再因为一次失败把图弄丢。
pub fn apply_turn(
    rec: &mut ChatRecord,
    question: &str,
    asked_at: &str,
    asked_files: Vec<String>,
    sent_images: &[String],
    reply: &Result<String, String>,
) {
    rec.messages.push(ChatMessage {
        role: "user".into(),
        content: question.to_string(),
        at: asked_at.to_string(),
        files: asked_files,
        error: false,
    });
    match reply {
        Ok(text) => {
            for f in rec.files.iter_mut() {
                if sent_images.contains(&f.stored) {
                    f.sent_to_model = true;
                }
            }
            rec.messages.push(ChatMessage {
                role: "assistant".into(),
                content: text.clone(),
                at: now(),
                files: Vec::new(),
                error: false,
            });
        }
        Err(e) => {
            // 失败也要留痕：用户能看到原因，且"对话记录"不会莫名少一轮
            rec.messages.push(ChatMessage {
                role: "assistant".into(),
                content: format!("⚠️ 这次回答失败：{e}"),
                at: now(),
                files: Vec::new(),
                error: true,
            });
        }
    }
}

/// 极简 base64（只给 data URL 用，避免为这一处引依赖）
fn base64_encode(data: &[u8]) -> String {
    const T: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for chunk in data.chunks(3) {
        let b = [
            chunk[0],
            *chunk.get(1).unwrap_or(&0),
            *chunk.get(2).unwrap_or(&0),
        ];
        let n = ((b[0] as u32) << 16) | ((b[1] as u32) << 8) | (b[2] as u32);
        out.push(T[((n >> 18) & 63) as usize] as char);
        out.push(T[((n >> 12) & 63) as usize] as char);
        out.push(if chunk.len() > 1 {
            T[((n >> 6) & 63) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            T[(n & 63) as usize] as char
        } else {
            '='
        });
    }
    out
}

// ---------------------------------------------------------------------------
// 命令
// ---------------------------------------------------------------------------

/// 小工具：Windows 下不要弹出黑窗
///
/// `pub(crate)`：导出（`export.rs`）也要调 Python，同样不能闪黑窗 ——
/// 与其在那边再抄一遍，不如共用这一个实现。
///
/// ⚠️ **这个标志是必须的，别删。** 不加它时 `python.exe` 会弹出一个控制台窗口
/// （表现为用户看到「点击录音/选麦克风时弹出 PowerShell」）。更糟的是那个窗口
/// 属于同一个进程组：用户随手关掉它，系统就会给组内所有进程发 CTRL_CLOSE_EVENT，
/// **Python worker 被一起杀掉**，于是：
///   * `ASR worker stdout 已关闭` → worker 退出 → 重新启动
///   * 录音开始时 worker 正好死掉 → 停止录音写 stdin 报
///     `管道正在被关闭 (os error 232)`
///   * Rust 侧录音状态卡在 active → 再次开始录音报「已经在录音中」
///
/// 即：**弹窗与录音坏掉是同一个根因。**
/// （这段说明原来在 `asr.rs` 里守着一个 `CREATE_NO_WINDOW` 常量；2026-09-26 统一
///   到 `python_command()` 之后搬到这里 —— 常量留在原处会变成没人用的死代码。）
pub(crate) trait NoWindow {
    fn creation_flags_hidden(&mut self) -> &mut Self;
}
impl NoWindow for std::process::Command {
    fn creation_flags_hidden(&mut self) -> &mut Self {
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            self.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        }
        self
    }
}

/// 起一个项目自带的 Python（venv）子进程：**不弹黑窗 + 钉死 UTF-8**。
///
/// 为什么必须钉 UTF-8（用户 2026-09-26 报的「AI 对话上传 txt / md 都失败」）：
/// 解析器/渲染器都用 `json.dumps(..., ensure_ascii=False)` 往 stdout 打中文，
/// 而 Windows 上 Python 的 stdout 默认按**本地代码页**（中文系统 = cp936/gbk）编码。
/// 起 asr worker 时本来就设了 `PYTHONUTF8` / `PYTHONIOENCODING`，但这两处漏了，
/// 于是实测出现两种症状（`scripts\verify_chat_upload_text.py` 可复现）：
/// - 文件里只要有 GBK 编不出来的字符（emoji、∫、✔…）→ `print` 抛
///   UnicodeEncodeError → stdout **一行 JSON 都没有** → 上层只看到
///   "解析器没有返回结果"，用户看到的就是"上传失败"；
/// - 就算编出来了，Rust 按 UTF-8 读 → 中文全成乱码（`文本（utf-8-sig）` 变问号）。
///
/// 结论：所有调用项目 Python 的地方都走这个函数，别再手写 Command::new。
pub(crate) fn python_command(py: &std::path::Path) -> std::process::Command {
    let mut cmd = std::process::Command::new(py);
    cmd.env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .creation_flags_hidden();
    cmd
}

/// 读对话 + 其它对话索引（跨对话可见性的 UI 依据）
#[tauri::command]
pub async fn chat_get(video_id: String) -> Result<serde_json::Value, String> {
    let title = title_of(&video_id);
    // 读完顺手存一次（标题跟上重命名、索引刷新）；存不进去也照样把记录给界面看（原来就是这样）
    let rec = match update_record(&video_id, &title, |_| {}) {
        Ok(r) => r,
        Err(_) => read_record(&video_id, &title)?,
    };
    let others: Vec<ChatIndexEntry> = {
        let _g = record_lock(); // 索引也是存盘时重写的：加锁，免得读到写了一半的
        std::fs::read_to_string(index_path())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    };
    Ok(serde_json::json!({
        "record": rec,
        "others": others.into_iter().filter(|e| e.video_id != video_id).collect::<Vec<_>>(),
        "root": root().to_string_lossy(),
    }))
}

/// 上传文件：拷进对话自己的 files\，抽文本，记一笔（失败也记，让用户看得见原因）
#[tauri::command]
pub async fn chat_upload(video_id: String, path: String) -> Result<serde_json::Value, String> {
    let title = title_of(&video_id);
    let src = PathBuf::from(path.trim());
    if !src.is_file() {
        return Err(format!("文件不存在：{}", src.display()));
    }
    // 记录坏了就先报错（不往磁盘上留一个记录里没有的孤儿文件）；真正接上去在最后（见 update_record）
    read_record(&video_id, &title)?;
    let name = src
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("file")
        .to_string();
    let size = std::fs::metadata(&src).map(|m| m.len()).unwrap_or(0);

    std::fs::create_dir_all(files_dir(&video_id)).map_err(|e| format!("建目录失败：{e}"))?;
    let stored = safe_stored_name(&files_dir(&video_id), &name);
    let dst = files_dir(&video_id).join(&stored);
    std::fs::copy(&src, &dst).map_err(|e| format!("复制文件失败：{e}"))?;

    // 解析：能抽文本就抽，抽不出来就明确报原因（不静默）
    let (kind, note) = match extract_file_text(&dst) {
        Ok((k, n, text, _chars)) => {
            if k == "text" && !text.is_empty() {
                let _ = write_side_text(&video_id, &stored, &text);
            }
            (k, n)
        }
        Err(e) => ("unsupported".to_string(), e),
    };
    /**
     * 抽不出文字的（**扫描版 PDF**）和图片 → 自动走**云端视觉**（用户 2026-10-09 要求接上 ✅）。
     *
     * 为什么：扫描件没有文字层，`extract_text.py` 必然抽不出 → 以前只能报"解析失败"，
     * 让用户自己去截图/转文本 ❌。现在自动识别并把文字落到**同一个 `.txt`**，
     * 后面的提问 / AI 分析流程一行都不用改 ✅。
     *
     * 文案只写「**云端视觉**」，**不显示花费**（用户明确要求 ✅）。
     * 失败时保留原来的原因，并把视觉识别的失败原因附在后面（不静默）✅。
     */
    let (kind, note) = if kind == "unsupported" || kind == "image" {
        match doc_ocr_text(&dst) {
            Ok((text, note2)) => {
                let _ = write_side_text(&video_id, &stored, &text);
                // 说明文字来自识别器（本地 / 自动升级云端），界面原样显示 ✅
                ("text".to_string(), note2)
            }
            Err(e) => (kind, format!("{note}（也没认出来：{e}）")),
        }
    } else {
        (kind, note)
    };
    let chars = read_side_text(&video_id, &stored)
        .map(|t| t.chars().count())
        .unwrap_or(0);

    // 上传/失败都记进对话（用户要求"记录里能看到"）
    let stamp = now();
    let msg = if kind == "unsupported" {
        ChatMessage {
            role: "assistant".into(),
            content: format!("⚠️ 文件「{name}」已保存，但**解析失败**：{note}"),
            at: stamp,
            files: vec![name.clone()],
            error: true,
        }
    } else {
        ChatMessage {
            role: "assistant".into(),
            content: format!(
                "📎 已上传「{name}」（{}，{}）。现在可以就它提问。",
                human_size(size),
                if kind == "image" { "图片".to_string() } else { note.clone() }
            ),
            at: stamp,
            files: vec![name.clone()],
            error: false,
        }
    };
    let file = UploadedFile {
        name,
        stored,
        size,
        kind,
        note,
        chars,
        added_at: now_iso(),
        // 刚上传、还没发给模型 → 下一轮提问时会带上它（"只发当轮"策略）
        sent_to_model: false,
    };
    // 复制、抽文字、识别扫描件（可能几十秒）都在上面锁外做完了；这里才读盘上最新的记录接上去 ——
    // 原来是开头读一份、最后整份存回去，这期间刚好答完的一问会被冲掉（见 update_record）
    let rec = update_record(&video_id, &title, |rec| {
        rec.files.push(file);
        rec.messages.push(msg);
    })?;
    Ok(serde_json::json!({ "record": rec }))
}

/// 删除上传文件（原文 + 抽取文本一起删，并在对话里留一条记录）
#[tauri::command]
pub async fn chat_delete_file(video_id: String, stored: String) -> Result<serde_json::Value, String> {
    let title = title_of(&video_id);
    delete_file(&video_id, &stored)?;
    // 删完盘上的文件，再读最新的记录把它从列表里拿掉（见 update_record）
    let rec = update_record(&video_id, &title, |rec| {
        let name = rec
            .files
            .iter()
            .find(|f| f.stored == stored)
            .map(|f| f.name.clone())
            .unwrap_or_else(|| stored.clone());
        rec.files.retain(|f| f.stored != stored);
        rec.messages.push(ChatMessage {
            role: "assistant".into(),
            content: format!("🗑 已移除上传的文件「{name}」。"),
            at: now(),
            files: vec![name],
            error: false,
        });
    })?;
    Ok(serde_json::json!({ "record": rec }))
}

/// 提问：拼上下文 → 调模型 → 落库（一问一答都进同一份记录）
#[tauri::command]
pub async fn chat_ask(
    app: tauri::AppHandle,
    video_id: String,
    question: String,
    web: Option<bool>,
) -> Result<serde_json::Value, String> {
    let q = question.trim().to_string();
    if q.is_empty() {
        return Err("问题不能为空".to_string());
    }
    tauri::async_runtime::spawn_blocking(move || -> Result<serde_json::Value, String> {
        let paths = app_paths();
        let cfg = crate::settings::ai_config(&paths.db).ok_or_else(|| {
            "还没有配置 AI：请到「设置 → AI 分析」填入 API Key，并打开「启用 AI 分析」".to_string()
        })?;
        let title = title_of(&video_id);
        // 提问这一刻的记录：模型看到的上下文、这一问引用了哪些附件、该给哪些图片打「已发」，都以它为准。
        // 回答完**不再**把这份旧的整份存回去（可能要想好几分钟，这期间记录可能被别处改过）
        let snapshot = read_record(&video_id, &title)?;
        let asked_at = now(); // 问题的时间 = 发出的时间（界面上"正在问"显示的也是它）
        let asked_files: Vec<String> = snapshot.files.iter().map(|f| f.name.clone()).collect();
        let sent_images = unsent_images(&snapshot);
        // 联网开关：界面传了就用界面的（输入框左边的「联网」按钮），没传就读设置（默认开）
        let web = web.unwrap_or_else(|| crate::settings::chat_web_enabled(&paths.db));
        let (reply, usage) = answer(&cfg, &video_id, &snapshot, &q, web);
        // 对话也归属成本（用户要求"成本可见"）：以前这条路径整段不记账，
        // 界面/日志里的"本条录音累计"只统计分析，对话花掉的钱完全看不见。
        // 联网时一轮会发好几次请求：answer 已经把它们的用量加总了
        crate::ai::note_call(&video_id, 0, usage, true);
        // 记了还要**看得见**：把累计成本行（含命中率）发到界面日志。
        // 只在 note_call 之后取，这样这一轮的花费已经计进去了。
        {
            use tauri::Emitter;
            let _ = app.emit("extract://log", crate::ai::cost_line(&video_id));
        }
        // 读盘上**最新**的记录，把这一问一答接上去（思考期间上传 / 删掉的附件都保留下来）。
        // 标题重新取一次：思考期间录音可能被改过名，别拿旧名字把新名字改回去
        let rec = update_record(&video_id, &title_of(&video_id), |r| {
            apply_turn(r, &q, &asked_at, asked_files, &sent_images, &reply)
        })?;
        match reply {
            Ok(_) => Ok(serde_json::json!({ "record": rec, "ok": true })),
            Err(e) => Ok(serde_json::json!({ "record": rec, "ok": false, "error": e })),
        }
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 导出：只用录制名做文件名，格式只有 md / txt，位置交给用户选
#[tauri::command]
pub async fn chat_export(
    app: tauri::AppHandle,
    video_id: String,
    format: String,
) -> Result<String, String> {
    use tauri_plugin_dialog::DialogExt;

    let fmt = format.trim().to_lowercase();
    if fmt != "md" && fmt != "txt" {
        return Err(format!("只支持 md / txt 两种格式（收到 {format}）"));
    }
    let title = title_of(&video_id);
    let rec = read_record(&video_id, &title)?;
    let file_name = format!("{}.{}", safe_file_stem(&rec.title), fmt);

    // 让用户选保存位置；默认文件名 = 录音名 + 扩展名（用户指定规则）
    let (tx, rx) = std::sync::mpsc::channel::<Option<String>>();
    app.dialog()
        .file()
        .set_title("导出对话记录")
        .set_file_name(&file_name)
        .add_filter(if fmt == "md" { "Markdown" } else { "文本文件" }, &[fmt.as_str()])
        .save_file(move |picked| {
            let _ = tx.send(picked.map(|p| p.to_string()));
        });
    let dest = match rx.recv_timeout(std::time::Duration::from_secs(600)) {
        Ok(Some(p)) => p,
        Ok(None) => return Ok(String::new()), // 用户取消
        Err(_) => return Err("选择保存位置超时".to_string()),
    };

    let body = render_export(&rec, &fmt);
    std::fs::write(&dest, body).map_err(|e| format!("写文件失败：{e}"))?;
    Ok(dest)
}

/// 导出**一类**分析产物成复习文档（2026-10-25 用户：摘要和精讲不要合在一份文件里）。
///
/// `kind` = 界面当前标签（chapters / glossary / concepts / summary / structure / qa），
/// `lang` = 「内容版本」开关（"orig" = 原文版，其余 = 目标语言版；知识点 / 答疑没有原文版）。
/// 与 `chat_export` 同一套规矩（同一套对话框、用户取消返回空串）；默认文件名 =「录音名 - 精讲」这样。
/// 内容由 `export` 模块组装、渲染交给 Python（三种格式共用一份文档模型）。
#[tauri::command]
pub async fn export_analysis(
    app: tauri::AppHandle,
    video_id: String,
    format: String,
    kind: String,
    lang: String,
) -> Result<String, String> {
    use tauri_plugin_dialog::DialogExt;

    let fmt = crate::export::Format::parse(&format)
        .ok_or_else(|| format!("只支持 md / docx / pdf 三种格式（收到 {format}）"))?;
    if crate::export::label_of(&kind).is_none() {
        return Err(format!("不能导出这一类内容：{kind}"));
    }
    let orig = lang == "orig";
    let title = title_of(&video_id);
    let file_name = format!(
        "{} - {}.{}",
        safe_file_stem(&title),
        safe_file_stem(&crate::export::display_label(&kind, orig)),
        fmt.ext()
    );

    let (tx, rx) = std::sync::mpsc::channel::<Option<String>>();
    app.dialog()
        .file()
        .set_title("导出复习文档")
        .set_file_name(&file_name)
        .add_filter(fmt.filter_name(), &[fmt.ext()])
        .save_file(move |picked| {
            let _ = tx.send(picked.map(|p| p.to_string()));
        });
    let dest = match rx.recv_timeout(std::time::Duration::from_secs(600)) {
        Ok(Some(p)) => p,
        Ok(None) => return Ok(String::new()), // 用户取消
        Err(_) => return Err("选择保存位置超时".to_string()),
    };

    // 渲染要起 Python 进程（几秒），放阻塞线程池，别卡住界面
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        crate::export::render_to(&paths.db, &video_id, &title, &kind, orig, fmt, std::path::Path::new(&dest))?;
        Ok::<String, String>(dest)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 录音名 → 合法文件名（去掉 Windows 非法字符，保留中文与空格）
///
/// `pub(crate)`：导出分析产物也要"文件名＝录音名"，共用同一条规则。
pub(crate) fn safe_file_stem(title: &str) -> String {
    let cleaned: String = title
        .chars()
        .map(|c| if r#"\/:*?"<>|"#.contains(c) { '_' } else { c })
        .collect();
    let t = cleaned.trim().trim_end_matches('.').to_string();
    if t.is_empty() {
        "对话记录".to_string()
    } else {
        t
    }
}

/// 渲染导出正文（按时间顺序：提问 + 回复）
pub fn render_export(rec: &ChatRecord, fmt: &str) -> String {
    let mut out = String::new();
    if fmt == "md" {
        out.push_str(&format!("# {}\n\n", rec.title));
        out.push_str(&format!(
            "- 对话创建：{}\n- 最后更新：{}\n- 消息数：{}\n- 上传文件：{}\n\n",
            rec.created_at,
            rec.updated_at,
            rec.messages.len(),
            if rec.files.is_empty() {
                "无".to_string()
            } else {
                rec.files
                    .iter()
                    .map(|f| f.name.clone())
                    .collect::<Vec<_>>()
                    .join("、")
            }
        ));
        out.push_str("---\n\n");
        for m in &rec.messages {
            let who = if m.role == "user" { "## 我" } else { "## AI 助教" };
            out.push_str(&format!("{who}　`{}`\n\n", m.at));
            out.push_str(m.content.trim());
            out.push_str("\n\n");
        }
    } else {
        out.push_str(&format!("{}\n", rec.title));
        out.push_str(&format!(
            "创建：{}　更新：{}　消息：{}　上传文件：{}\n",
            rec.created_at,
            rec.updated_at,
            rec.messages.len(),
            if rec.files.is_empty() {
                "无".to_string()
            } else {
                rec.files
                    .iter()
                    .map(|f| f.name.clone())
                    .collect::<Vec<_>>()
                    .join("、")
            }
        ));
        out.push_str(&"=".repeat(60));
        out.push_str("\n\n");
        for m in &rec.messages {
            let who = if m.role == "user" { "我" } else { "AI 助教" };
            out.push_str(&format!("[{}] {}\n", m.at, who));
            out.push_str(m.content.trim());
            out.push_str("\n\n");
        }
    }
    out
}

fn human_size(n: u64) -> String {
    if n < 1024 {
        format!("{n} B")
    } else if n < 1048576 {
        format!("{:.0} KB", n as f64 / 1024.0)
    } else {
        format!("{:.1} MB", n as f64 / 1048576.0)
    }
}


/// 扫描件 PDF / 图片 → 文字：调运行时里的 **`doc_ocr.py`（自动路由）**。
///
/// 路由规则（用户 2026-10-09 定的 ✅）：PDF 有文字层就直抽 → 否则**先本地识别**
/// （RapidOCR，免费离线 ✅）→ 质量分**低于阈值**才**自动升级云端视觉** ✅。
/// 阈值默认 95%（用户要求"95% 以上走本地、低于 95% 走云端"），存在设置
/// `setting:ocr_threshold` 里、界面可调 ✅。
///
/// 返回 `(文本, 说明)`：说明文字由 Python 侧给（如「已用本地识别（质量 96%，免费离线）」
/// 或「本地识别质量不足（70% < 95%），已用云端视觉识别 4 页」），界面**原样显示** ✅；
/// **不含花费**（用户明确要求 ✅）。
pub fn doc_ocr_text(path: &Path) -> Result<(String, String), String> {
    let py = crate::asr::python_exe()?;
    let script = app_paths().runtime.join("doc_ocr.py");
    if !py.is_file() || !script.is_file() {
        return Err(format!(
            "找不到识别器（缺 {} 或 {}）",
            py.display(),
            script.display()
        ));
    }
    let tmp = std::env::temp_dir().join(format!(
        "tn-doc-ocr-{}-{}.txt",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0)
    ));
    let mut cmd = python_command(&py);
    cmd.arg(&script).arg(path).arg("--out").arg(&tmp);
    let out = cmd.output().map_err(|e| format!("启动识别失败：{e}"))?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        let last = err
            .lines()
            .rev()
            .find(|l| !l.trim().is_empty())
            .unwrap_or("未知原因");
        let _ = std::fs::remove_file(&tmp);
        let _ = std::fs::remove_file(tmp.with_extension("txt.note"));
        return Err(last.trim().to_string());
    }
    let text = std::fs::read_to_string(&tmp).unwrap_or_default();
    // 说明文字来自 Python 写的旁注文件（不靠解析 stdout ✅）
    let note_path = std::path::PathBuf::from(format!("{}.note", tmp.display()));
    let note = std::fs::read_to_string(&note_path).unwrap_or_default();
    let _ = std::fs::remove_file(&tmp);
    let _ = std::fs::remove_file(&note_path);
    if text.trim().is_empty() {
        return Err("识别没有返回任何文字".into());
    }
    let note = if note.trim().is_empty() {
        // 极端情况下旁注丢了：退回一句中性说明（界面照样能显示 ✅）
        let pages = text.matches("--- 第 ").count().max(1);
        format!("已用云端视觉识别 {pages} 页")
    } else {
        note.trim().to_string()
    };
    Ok((text, note))
}

#[cfg(test)]
mod tests {
    //! 用户 2026-12-12 报「对话页发了问题，一换页面就消失」时一起查出来的写丢问题。
    //! 这里证明：回答完接到**最新**记录上，思考期间上传 / 删除的附件不会被冲掉；
    //! 图片「已发」只打给提问那一刻还没发过的图；多个线程同时改同一份记录不丢任何一笔。
    use super::*;

    /// 测试专用的根目录（每个测试用自己的 video_id，互不干扰）
    fn test_root() -> PathBuf {
        TEST_ROOT
            .get_or_init(|| {
                std::env::temp_dir().join(format!("tn-chat-test-{}", std::process::id()))
            })
            .clone()
    }

    fn img(stored: &str, sent: bool) -> UploadedFile {
        UploadedFile {
            name: format!("{stored}.png"),
            stored: stored.to_string(),
            size: 1000,
            kind: "image".into(),
            note: String::new(),
            chars: 0,
            added_at: String::new(),
            sent_to_model: sent,
        }
    }

    fn note(text: &str) -> ChatMessage {
        ChatMessage {
            role: "assistant".into(),
            content: text.to_string(),
            at: String::new(),
            files: Vec::new(),
            error: false,
        }
    }

    #[test]
    fn apply_turn_marks_only_images_unsent_at_ask_time() {
        let mut rec = ChatRecord::default();
        rec.files.push(img("a", false)); // 提问时还没发过 → 这一问发出去了
        rec.files.push(img("b", true)); // 以前已经发过
        let mut pdf = img("doc", false);
        pdf.kind = "pdf".into();
        rec.files.push(pdf); // 不是图片：不参与「已发」
        let sent = unsent_images(&rec);
        assert_eq!(sent, vec!["a".to_string()]);
        let asked_files: Vec<String> = rec.files.iter().map(|f| f.name.clone()).collect();

        // 思考期间又传了一张：这一问没发它，要留到下一轮
        rec.files.push(img("c", false));
        apply_turn(&mut rec, "图里讲了什么？", "2026-12-12 10:00", asked_files.clone(), &sent, &Ok("讲了收益矩阵".into()));

        let sent_of = |s: &str| rec.files.iter().find(|f| f.stored == s).unwrap().sent_to_model;
        assert!(sent_of("a"), "提问时没发过的图：答完打上「已发」");
        assert!(sent_of("b"), "以前发过的图：保持");
        assert!(!sent_of("doc"), "非图片：不动");
        assert!(!sent_of("c"), "思考期间新传的图：这一问没发它，必须留到下一轮");

        assert_eq!(rec.messages.len(), 2);
        let q = &rec.messages[0];
        assert_eq!((q.role.as_str(), q.content.as_str(), q.at.as_str()), ("user", "图里讲了什么？", "2026-12-12 10:00"));
        assert_eq!(q.files, asked_files, "这一问引用的是提问那一刻的附件");
        let a = &rec.messages[1];
        assert_eq!((a.role.as_str(), a.content.as_str(), a.error), ("assistant", "讲了收益矩阵", false));
    }

    #[test]
    fn apply_turn_failure_keeps_images_unsent() {
        let mut rec = ChatRecord::default();
        rec.files.push(img("a", false));
        let sent = unsent_images(&rec);
        apply_turn(&mut rec, "图里讲了什么？", "2026-12-12 10:00", vec!["a.png".into()], &sent, &Err("连接超时".into()));
        assert!(!rec.files[0].sent_to_model, "回答失败：图片留到下一轮再发");
        assert_eq!(rec.messages.len(), 2, "失败也留痕：问题 + 失败说明");
        assert_eq!(rec.messages[0].role, "user");
        let a = &rec.messages[1];
        assert!(a.error && a.content.starts_with("⚠️ 这次回答失败") && a.content.contains("连接超时"), "{a:?}");
    }

    /// 重现原来的写丢：提问时读了一份 → 思考期间上传了文件 → 回答完存盘。
    /// 原来存回去的是提问时那份旧的，刚传的文件和「已上传」那条消息被冲掉。
    #[test]
    fn answer_lands_on_latest_record_and_keeps_upload_made_while_thinking() {
        let _ = test_root();
        let vid = "t-latest";
        let _ = delete_all(vid);

        let snapshot = read_record(vid, "博弈论").unwrap(); // 提问那一刻（新建的空记录）
        let asked_files: Vec<String> = snapshot.files.iter().map(|f| f.name.clone()).collect();
        let sent = unsent_images(&snapshot);

        // 模型思考期间：用户上传了一张图（另一条命令，先存盘）
        update_record(vid, "博弈论", |r| {
            r.files.push(img("x", false));
            r.messages.push(note("📎 已上传「x.png」"));
        })
        .unwrap();

        // 回答到了：接到最新的记录上
        let rec = update_record(vid, "博弈论", |r| {
            apply_turn(r, "纳什均衡是什么？", "2026-12-12 10:00", asked_files, &sent, &Ok("……".into()))
        })
        .unwrap();

        let on_disk = read_record(vid, "博弈论").unwrap();
        for r in [&rec, &on_disk] {
            assert_eq!(r.files.len(), 1, "思考期间传的文件还在");
            assert!(!r.files[0].sent_to_model, "它没随这一问发出去：下一轮还会发");
            let contents: Vec<&str> = r.messages.iter().map(|m| m.content.as_str()).collect();
            assert_eq!(contents, vec!["📎 已上传「x.png」", "纳什均衡是什么？", "……"]);
        }
        delete_all(vid).unwrap();
    }

    /// 多个线程同时改同一份记录（比如答完存盘时刚好在上传）：每一笔都要留下
    #[test]
    fn concurrent_updates_do_not_lose_writes() {
        let _ = test_root();
        let vid = "t-concurrent";
        let _ = delete_all(vid);
        read_record(vid, "并发").unwrap();
        let handles: Vec<_> = (0..8)
            .map(|t| {
                std::thread::spawn(move || {
                    for i in 0..5 {
                        update_record(vid, "并发", |r| r.messages.push(note(&format!("{t}-{i}")))).unwrap();
                    }
                })
            })
            .collect();
        for h in handles {
            h.join().unwrap();
        }
        let rec = read_record(vid, "并发").unwrap();
        assert_eq!(rec.messages.len(), 40, "8 个线程 × 5 笔，一笔都不能丢");
        delete_all(vid).unwrap();
    }
}
