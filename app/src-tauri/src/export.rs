//! 导出复习文档（Markdown / DOCX / PDF）。
//!
//! 分工
//! ----
//! * **Rust 负责"内容"**：从 `analyses` 表读出**一类**分析产物（2026-10-25 起一次导出一类：界面当前标签 + 当前内容版本），
//!   翻译成一串和界面阅读版式一一对应的**排版元素**（见 `doc_elems`），组装成文档模型；
//! * **Python 负责"排版"**（`runtime/export_doc.py`）：三种格式从**同一份模型**渲染。
//!
//! 为什么不让 Rust 自己拼 markdown：那样同一份内容的排版规则会存在两处
//! （Rust 一份给 md、Python 一份给 docx/pdf），改一处忘一处就会三种格式长得不一样。
//! 这个项目已经在别处吃过"两处各写一份"的亏，所以这里宁可多一次进程调用。
//!
//! 为什么用 Python 而不是 Rust 库：中文 PDF **必须嵌入中文字体**才算真 PDF
//! （否则就是一排方块，或者退回"整页截图"那种不可搜索的假 PDF）。
//! `reportlab` + 系统中文字体能做**子集化嵌入**（实测 72KB），
//! 而它恰好是运行时里已有的 Python 生态 —— 引 Rust 的 PDF/docx 库要重得多。

use std::path::Path;

use crate::analysis;

/// 导出格式
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Format {
    Md,
    Docx,
    Pdf,
}

impl Format {
    pub fn parse(s: &str) -> Option<Self> {
        match s.trim().to_lowercase().as_str() {
            "md" | "markdown" => Some(Self::Md),
            "docx" | "word" => Some(Self::Docx),
            "pdf" => Some(Self::Pdf),
            _ => None,
        }
    }

    pub fn ext(self) -> &'static str {
        match self {
            Self::Md => "md",
            Self::Docx => "docx",
            Self::Pdf => "pdf",
        }
    }

    /// 保存对话框里的文件类型名
    pub fn filter_name(self) -> &'static str {
        match self {
            Self::Md => "Markdown",
            Self::Docx => "Word 文档",
            Self::Pdf => "PDF",
        }
    }
}

/// 能导出的分析产物（一次导出**一类**，2026-10-25 用户：摘要和精讲不要合在一份文件里）。
///
/// 界面上「导出」跟着当前标签走：在「摘要」标签导出就只有摘要；中文还是原文跟着「内容版本」开关。
/// 术语表 / 知识点 / 答疑本来就只有目标语言版（生成时不写 `@orig` 键），要原文版时也用目标版。
const KINDS: [(&str, &str); 6] = [
    ("chapters", "章节"),
    ("glossary", "术语表"),
    ("concepts", "知识点"),
    ("summary", "摘要"),
    ("structure", "精讲"),
    ("qa", "答疑"),
];

/// 类别 → 给用户看的名字（未知类别返回 None）
pub fn label_of(kind: &str) -> Option<&'static str> {
    KINDS.iter().find(|(k, _)| *k == kind).map(|(_, l)| *l)
}

/// 这一类有没有原文版（术语表 / 知识点 / 答疑没有 —— 同界面的 singleVersion + 答疑只按目标语言生成）
fn has_orig(kind: &str) -> bool {
    !matches!(kind, "glossary" | "concepts" | "qa")
}

/// 导出文件名里 / 文档眉题里的叫法："精讲" 或 "精讲（原文）"
pub fn display_label(kind: &str, orig: bool) -> String {
    let base = label_of(kind).unwrap_or("分析");
    if orig && has_orig(kind) {
        format!("{base}（原文）")
    } else {
        base.to_string()
    }
}

fn fmt(ms: u64) -> String {
    analysis::format_ms(ms)
}

use serde_json::{json, Value};

/// 字符串字段（去首尾空白；没有就空串）
fn s(x: &Value, k: &str) -> String {
    x.get(k).and_then(|y| y.as_str()).unwrap_or("").trim().to_string()
}

/// 数组字段（没有就空）
fn arr(x: &Value, k: &str) -> Vec<Value> {
    x.get(k).and_then(|y| y.as_array()).cloned().unwrap_or_default()
}

/// 从 payload 里取出条目数组。
///
/// ⚠️ 这里必须同时兼容**两种形状**，是踩过才写的：
///   * 章节与术语表在库里存的是**裸数组**（`save_analysis` 存的是
///     `serde_json::to_value(Vec<Chapter>)`，没有外层对象）；
///   * 而模型当初返回的是 `{"chapters":[...]}` / `{"terms":[...]}`。
///
/// 只认一种的话，另一类会被**静默整段丢掉** —— 导出看着"成功"，
/// 但文档里少了术语表和章节（端到端脚本 verify_export_chain.py 抓到的就是这个）。
fn items_array<'a>(v: &'a Value, key: &str) -> Option<&'a Vec<Value>> {
    if let Some(a) = v.as_array() {
        return Some(a);
    }
    v.get(key).and_then(|x| x.as_array())
}

/// 是不是 v2 讲义（有节 / 核心概念 / 回顾之一）
fn is_lesson(v: &Value) -> bool {
    ["sections", "key_concepts", "recap"]
        .iter()
        .any(|k| v.get(*k).and_then(|x| x.as_array()).is_some_and(|a| !a.is_empty()))
}

/// `[{text, refs_ms}]` → 非空文本列表（界面不显示时间点，导出也不带）
fn texts_of(v: &Value, k: &str) -> Vec<String> {
    arr(v, k).iter().map(|p| s(p, "text")).filter(|t| !t.is_empty()).collect()
}

/// `[{title, text}]` 条目（讲义里的列表 / 步骤 / 提示框条目）
fn title_text_items(items: &[Value]) -> Vec<Value> {
    items
        .iter()
        .map(|i| json!({"title": s(i, "title"), "text": s(i, "text")}))
        .filter(|i| i["title"] != "" || i["text"] != "")
        .collect()
}

/// 一类分析产物 → 一串排版元素。
///
/// 元素词汇表与 `runtime/export_doc.py` 约定好，**一一对应界面的阅读版式**（AnalysisPanel）：
///   title（大标题 + 副标题）· card（本节概览 / 导读）· toc（本讲结构）· h（小节标题，可带 01 编号 / 条数）
///   · p（正文，句首"小标题："加粗由渲染器做，同界面的 splitLead）· callout（提示框：key / warn / tip / example 四种语气）
///   · points（编号要点）· bullets · steps · timeline · cards（概念卡）· table · code · questions（思考题）
///   · chapters · glossary · kp（知识点）· qa（答疑：标记原句 + 讲解）
/// 空产物返回空数组（调用方据此报"这一项没有可导出的内容"）。
pub fn doc_elems(kind: &str, v: &Value, record_title: &str) -> Vec<Value> {
    let mut el: Vec<Value> = Vec::new();
    match kind {
        "chapters" => {
            let items: Vec<Value> = items_array(v, "chapters")
                .map(|a| {
                    a.iter()
                        .filter(|c| !s(c, "title").is_empty())
                        .map(|c| {
                            json!({
                                "time": fmt(c.get("start_ms").and_then(|x| x.as_u64()).unwrap_or(0)),
                                "title": s(c, "title"),
                                "note": s(c, "note"),
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            if !items.is_empty() {
                el.push(json!({"t": "title", "text": record_title, "sub": ""}));
                el.push(json!({"t": "chapters", "items": items}));
            }
        }
        "glossary" => {
            let items: Vec<Value> = items_array(v, "terms")
                .map(|a| {
                    a.iter()
                        .filter(|t| !s(t, "term").is_empty() || !s(t, "zh").is_empty())
                        .map(|t| json!({"term": s(t, "term"), "zh": s(t, "zh"), "note": s(t, "note")}))
                        .collect()
                })
                .unwrap_or_default();
            if !items.is_empty() {
                el.push(json!({"t": "title", "text": record_title, "sub": ""}));
                el.push(json!({"t": "glossary", "items": items}));
            }
        }
        "summary" => {
            let overview = s(v, "overview");
            let emphasis = texts_of(v, "emphasis");
            let points = texts_of(v, "points");
            if overview.is_empty() && emphasis.is_empty() && points.is_empty() {
                return el;
            }
            el.push(json!({"t": "title", "text": record_title, "sub": ""}));
            if !overview.is_empty() {
                el.push(json!({"t": "card", "label": "本节概览", "text": overview}));
            }
            if !emphasis.is_empty() {
                let items: Vec<Value> = emphasis.iter().map(|t| json!({"title": "", "text": t})).collect();
                el.push(json!({"t": "callout", "tone": "warn", "label": "老师强调 / 可能考到", "text": "", "items": items}));
            }
            if !points.is_empty() {
                el.push(json!({"t": "h", "no": "", "text": "要点", "count": points.len().to_string()}));
                let items: Vec<Value> = points.iter().map(|t| json!({"title": "", "text": t})).collect();
                el.push(json!({"t": "points", "items": items}));
            }
        }
        "structure" if is_lesson(v) => lesson_elems(v, &mut el, record_title),
        "structure" => old_structure_elems(v, &mut el, record_title),
        "concepts" => {
            let items: Vec<Value> = arr(v, "items")
                .iter()
                .filter(|it| !s(it, "name").is_empty())
                .map(|it| json!({"name": s(it, "name"), "note": s(it, "note"), "level": s(it, "level")}))
                .collect();
            if !items.is_empty() {
                el.push(json!({"t": "title", "text": record_title, "sub": ""}));
                el.push(json!({"t": "kp", "items": items}));
            }
        }
        "qa" => {
            let items: Vec<Value> = arr(v, "items")
                .iter()
                .filter(|it| !s(it, "explain").is_empty())
                .map(|it| json!({"point": s(it, "point"), "explain": s(it, "explain")}))
                .collect();
            if !items.is_empty() {
                el.push(json!({"t": "title", "text": record_title, "sub": "我标记没听懂的地方"}));
                el.push(json!({"t": "qa", "items": items}));
                let advice = s(v, "advice");
                if !advice.is_empty() {
                    el.push(json!({"t": "callout", "tone": "key", "label": "复习建议", "text": advice, "items": []}));
                }
            }
        }
        _ => {}
    }
    el
}

/// 精讲 v2（讲义）：标题 / 副标题 → 导读 → 本讲结构 → 各节（01 编号 + 内容块）→ 核心概念 → 思考题 → 回顾要点。
/// 与界面 LessonView 同序、同块型。
fn lesson_elems(v: &Value, el: &mut Vec<Value>, record_title: &str) {
    let title = s(v, "title");
    // 讲义有自己的大标题（排版规范：大标题 32px）；别的类别用录音名当页面标题（24px）
    el.push(json!({"t": "title", "text": if title.is_empty() { record_title.to_string() } else { title }, "sub": s(v, "subtitle"), "big": true}));
    let intro = s(v, "intro");
    if !intro.is_empty() {
        el.push(json!({"t": "card", "label": "导读", "text": intro}));
    }
    let sections = arr(v, "sections");
    if sections.len() > 1 {
        let names: Vec<String> = sections.iter().map(|sec| s(sec, "heading")).collect();
        el.push(json!({"t": "toc", "items": names}));
    }
    for (i, sec) in sections.iter().enumerate() {
        el.push(json!({"t": "h", "no": format!("{:02}", i + 1), "text": s(sec, "heading"), "count": ""}));
        for b in arr(sec, "blocks") {
            let items = arr(&b, "items");
            match s(&b, "type").as_str() {
                "callout" => {
                    let tone = match s(&b, "tone").as_str() {
                        t @ ("warn" | "tip" | "example") => t.to_string(),
                        _ => "key".to_string(),
                    };
                    let label = match s(&b, "label") {
                        l if !l.is_empty() => l,
                        _ => match tone.as_str() {
                            "warn" => "注意",
                            "tip" => "提示",
                            "example" => "例子",
                            _ => "重点",
                        }
                        .to_string(),
                    };
                    el.push(json!({"t": "callout", "tone": tone, "label": label, "text": s(&b, "text"), "items": title_text_items(&items)}));
                }
                "steps" => el.push(json!({"t": "steps", "items": title_text_items(&items)})),
                "timeline" => {
                    let list: Vec<Value> = items
                        .iter()
                        .map(|i| json!({"time": s(i, "time"), "title": s(i, "title"), "text": s(i, "text")}))
                        .collect();
                    el.push(json!({"t": "timeline", "items": list}));
                }
                "concepts" => {
                    let list: Vec<Value> = items
                        .iter()
                        .map(|i| json!({"term": s(i, "title"), "def": s(i, "text"), "example": s(i, "example")}))
                        .collect();
                    el.push(json!({"t": "cards", "items": list}));
                }
                "list" => el.push(json!({"t": "bullets", "items": title_text_items(&items)})),
                "table" => {
                    let rows_v = arr(&b, "rows");
                    let width = rows_v.iter().filter_map(|r| r.as_array().map(|a| a.len())).max().unwrap_or(0);
                    let mut headers: Vec<String> =
                        arr(&b, "headers").iter().map(|h| h.as_str().unwrap_or("").to_string()).collect();
                    let cols = width.max(headers.len());
                    if !headers.is_empty() {
                        headers.resize(cols, String::new());
                    }
                    let rows: Vec<Vec<String>> = rows_v
                        .iter()
                        .filter_map(|r| r.as_array())
                        .map(|r| {
                            let mut cells: Vec<String> = r.iter().map(|c| c.as_str().unwrap_or("").to_string()).collect();
                            cells.resize(cols, String::new());
                            cells
                        })
                        .collect();
                    if !rows.is_empty() && cols > 0 {
                        el.push(json!({"t": "table", "label": s(&b, "label"), "headers": headers, "rows": rows, "note": s(&b, "note")}));
                    }
                }
                "formula" => el.push(json!({"t": "code", "label": s(&b, "label"), "text": s(&b, "text"), "note": s(&b, "note")})),
                _ => {
                    let text = s(&b, "text");
                    if !text.is_empty() {
                        el.push(json!({"t": "p", "text": text}));
                    }
                }
            }
        }
    }
    let concepts: Vec<Value> = arr(v, "key_concepts")
        .iter()
        .filter(|c| !s(c, "term").is_empty())
        .map(|c| json!({"term": s(c, "term"), "def": s(c, "def"), "example": s(c, "example")}))
        .collect();
    if !concepts.is_empty() {
        el.push(json!({"t": "h", "no": "", "text": "核心概念", "count": ""}));
        el.push(json!({"t": "cards", "items": concepts}));
    }
    let questions: Vec<Value> = arr(v, "questions")
        .iter()
        .filter(|q| !s(q, "q").is_empty())
        .map(|q| json!({"q": s(q, "q"), "hint": s(q, "hint"), "answer": s(q, "answer")}))
        .collect();
    if !questions.is_empty() {
        el.push(json!({"t": "h", "no": "", "text": "思考题", "count": ""}));
        el.push(json!({"t": "questions", "items": questions}));
    }
    let recap = title_text_items(&arr(v, "recap"));
    if !recap.is_empty() {
        el.push(json!({"t": "h", "no": "", "text": "回顾要点", "count": ""}));
        el.push(json!({"t": "points", "items": recap}));
    }
    // 只有一个标题、别的什么都没有 = 空讲义
    if el.len() == 1 {
        el.clear();
    }
}

/// 旧版精讲（2026-10-15 之前生成的"流程 + 对照 + 重点"）：同界面 —— 流程 = 步骤卡，对照 = 三列表，重点 = 提示框
fn old_structure_elems(v: &Value, el: &mut Vec<Value>, record_title: &str) {
    el.push(json!({"t": "title", "text": record_title, "sub": "旧版精讲（只有步骤 / 对照）"}));
    for f in arr(v, "flows") {
        let steps: Vec<Value> = texts_of(&f, "steps").into_iter().map(|t| json!({"title": "", "text": t})).collect();
        if steps.is_empty() {
            continue;
        }
        let title = match s(&f, "title") {
            t if t.is_empty() => "流程".to_string(),
            t => t,
        };
        el.push(json!({"t": "h", "no": "", "text": format!("流程 · {title}"), "count": ""}));
        el.push(json!({"t": "steps", "items": steps}));
    }
    for c in arr(v, "comparisons") {
        let rows: Vec<Vec<String>> = arr(&c, "rows")
            .iter()
            .filter(|r| !s(r, "left").is_empty() || !s(r, "right").is_empty())
            .map(|r| {
                let aspect = match s(r, "aspect") {
                    a if a.is_empty() => "—".to_string(),
                    a => a,
                };
                vec![aspect, s(r, "left"), s(r, "right")]
            })
            .collect();
        if rows.is_empty() {
            continue;
        }
        let or = |t: String, d: &str| if t.is_empty() { d.to_string() } else { t };
        el.push(json!({"t": "h", "no": "", "text": format!("对照 · {}", or(s(&c, "title"), "对照")), "count": ""}));
        el.push(json!({"t": "table", "label": "", "headers": ["对比项", or(s(&c, "left_title"), "左"), or(s(&c, "right_title"), "右")], "rows": rows, "note": ""}));
    }
    let hl: Vec<Value> = texts_of(v, "highlights").into_iter().map(|t| json!({"title": "", "text": t})).collect();
    if !hl.is_empty() {
        el.push(json!({"t": "callout", "tone": "key", "label": "重点", "text": "", "items": hl}));
    }
    if el.len() == 1 {
        el.clear();
    }
}

/// 转写来源 → 文档里给用户看的说法
fn based_on_label(s: &str) -> &'static str {
    match s {
        "refined" => "精校转写稿",
        "realtime" => "实时缓存稿（未精校）",
        "caption" => "平台字幕",
        _ => "转写稿",
    }
}

/// 组装**一类**的文档模型。
///
/// `kind` 是界面当前标签对应的类别；`orig` = 「内容版本」选了原文（知识点 / 答疑没有原文版，忽略）。
pub fn build_model(db: &Path, video_id: &str, title: &str, kind: &str, orig: bool) -> Result<Value, String> {
    label_of(kind).ok_or_else(|| format!("不能导出这一类内容：{kind}"))?;
    let orig = orig && has_orig(kind);
    let key = if orig { format!("{kind}@orig") } else { kind.to_string() };
    let shown = display_label(kind, orig);
    let Some((payload, model, _created, based)) = crate::db::load_analysis(db, video_id, &key)? else {
        return Err(format!("「{shown}」还没有生成，先在「分析」页生成它再导出。"));
    };
    let v: Value = serde_json::from_str(&payload).map_err(|e| format!("「{shown}」的内容读不出来：{e}"))?;
    let elems = doc_elems(kind, &v, title);
    if elems.is_empty() {
        return Err(format!("「{shown}」里没有可导出的内容。"));
    }

    let stamp = crate::record::chrono_like_now();
    let mut bits = vec![format!("录音：{title}"), format!("导出时间 {stamp}")];
    if !model.trim().is_empty() {
        bits.push(format!("模型 {}", model.trim()));
    }
    if let Some(b) = based.filter(|b| !b.trim().is_empty()) {
        bits.push(format!("依据 {}", based_on_label(&b)));
    }
    Ok(json!({
        "title": format!("{title} - {shown}"),
        "eyebrow": shown,
        "meta": bits.join(" · "),
        "elems": elems,
    }))
}

/// 调 Python 渲染器，返回产物字节数。
pub fn render_to(
    db: &Path,
    video_id: &str,
    title: &str,
    kind: &str,
    orig: bool,
    fmt_: Format,
    dest: &Path,
) -> Result<u64, String> {
    let paths = crate::app_paths();
    let py = crate::asr::python_exe()?;
    let script = paths.runtime.join("export_doc.py");
    if !py.is_file() || !script.is_file() {
        return Err(format!(
            "找不到导出渲染器（{} 或 {}）。请运行 app\\scripts\\setup-python.ps1",
            py.display(),
            script.display()
        ));
    }

    let model = build_model(db, video_id, title, kind, orig)?;
    let tmp_dir = paths.work.join("export");
    std::fs::create_dir_all(&tmp_dir).map_err(|e| format!("建临时目录失败：{e}"))?;
    let model_path = tmp_dir.join(format!("model-{}.json", std::process::id()));
    std::fs::write(
        &model_path,
        serde_json::to_string(&model).map_err(|e| format!("序列化文档模型失败：{e}"))?,
    )
    .map_err(|e| format!("写文档模型失败：{e}"))?;

    // 同 chat.rs：走共用入口，保证 UTF-8（否则打印的中文路径会变乱码）
    let out = crate::chat::python_command(&py)
        .arg(&script)
        .arg("--model")
        .arg(&model_path)
        .arg("--out")
        .arg(dest)
        .arg("--format")
        .arg(fmt_.ext())
        .output()
        .map_err(|e| format!("启动导出渲染器失败：{e}"))?;

    let stdout = String::from_utf8_lossy(&out.stdout);
    let stderr = String::from_utf8_lossy(&out.stderr);
    // 渲染器把结果作为**最后一行 JSON** 打出来（前面可能有库的警告）
    let line = stdout
        .lines()
        .rev()
        .find(|l| l.trim_start().starts_with('{'))
        .unwrap_or("");

    let v: serde_json::Value = serde_json::from_str(line)
        .map_err(|_| format!("导出渲染器没有返回结果：{}", stderr.trim()))?;
    if v.get("ok").and_then(|b| b.as_bool()) != Some(true) {
        let err = v.get("error").and_then(|s| s.as_str()).unwrap_or("导出失败");
        let hint = v.get("hint").and_then(|s| s.as_str()).unwrap_or("");
        return Err(if hint.is_empty() {
            err.to_string()
        } else {
            format!("{err}（建议：{hint}）")
        });
    }
    let _ = std::fs::remove_file(&model_path);
    Ok(v.get("bytes").and_then(|b| b.as_u64()).unwrap_or(0))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn types(el: &[Value]) -> Vec<&str> {
        el.iter().map(|e| e["t"].as_str().unwrap()).collect()
    }

    /// 章节/术语表在库里是**裸数组**，而模型当初返回的是 `{"chapters":[…]}` ——
    /// 两种形状都必须认。只认一种会让整类内容**静默消失**在导出文档里
    /// （端到端脚本抓到过：文档"导出成功"但少了术语表和章节）。
    #[test]
    fn payload_accepts_both_bare_array_and_wrapped_object() {
        let bare = json!([{"start_ms": 3000, "title": "第一章"}]);
        let wrapped = json!({"chapters": [{"start_ms": 3000, "title": "第一章"}]});
        for v in [&bare, &wrapped] {
            assert_eq!(items_array(v, "chapters").map(|a| a.len()), Some(1));
            let el = doc_elems("chapters", v, "录音");
            assert_eq!(types(&el), ["title", "chapters"]);
            assert_eq!(el[1]["items"][0]["time"], "00:03");
        }
        let terms = json!({"terms": [{"term": "comes", "zh": "伯爵"}]});
        assert_eq!(items_array(&terms, "terms").map(|a| a.len()), Some(1));
        assert!(items_array(&terms, "chapters").is_none());
        let el = doc_elems("glossary", &json!([{"term": "comes", "zh": "伯爵", "start_ms": 12_400}]), "录音");
        assert_eq!(el[1]["items"][0]["zh"], "伯爵");
    }

    /// 空产物不产生任何元素（调用方据此报"没有可导出的内容"，不导出一份只有标题的空文件）
    #[test]
    fn empty_payload_yields_nothing() {
        assert!(doc_elems("chapters", &json!([]), "录音").is_empty());
        assert!(doc_elems("glossary", &json!({"terms": []}), "录音").is_empty());
        assert!(doc_elems("structure", &json!({}), "录音").is_empty());
        assert!(doc_elems("summary", &json!({"overview": "", "points": [], "emphasis": []}), "录音").is_empty());
        assert!(doc_elems("qa", &json!({"items": []}), "录音").is_empty());
        assert!(doc_elems("nope", &json!({"x": 1}), "录音").is_empty());
    }

    /// 摘要 = 本节概览卡片 + 老师强调（橙色提示框）+ 要点（编号，带条数）—— 同界面的顺序；不带时间点（界面也不显示）
    #[test]
    fn summary_matches_reading_layout() {
        let v = json!({"overview": "概览", "points": [{"text": "要点一", "refs_ms": [3000]}, {"text": "要点二", "refs_ms": []}],
                       "emphasis": [{"text": "会考", "refs_ms": [5000]}]});
        let el = doc_elems("summary", &v, "录音名");
        assert_eq!(types(&el), ["title", "card", "callout", "h", "points"]);
        assert_eq!(el[0]["text"], "录音名");
        assert_eq!(el[1]["label"], "本节概览");
        assert_eq!(el[2]["tone"], "warn");
        assert_eq!(el[2]["label"], "老师强调 / 可能考到");
        assert_eq!(el[3]["count"], "2");
        assert_eq!(el[4]["items"][1]["text"], "要点二");
        assert!(!serde_json::to_string(&el).unwrap().contains("00:03"), "摘要不带时间点");
    }

    /// 精讲 v2（讲义）：同界面 LessonView 的顺序与块型；小节标题带 01 编号、不带时间点
    #[test]
    fn lesson_matches_reading_layout() {
        let v = json!({
            "title": "电信系统", "subtitle": "副标题", "intro": "导读",
            "sections": [
                {"heading": "介质", "refs_ms": [65_000], "blocks": [
                    {"type": "para", "text": "讲解"},
                    {"type": "callout", "tone": "warn", "text": "易错"},
                    {"type": "table", "headers": ["项", "值"], "rows": [["铜缆", "电信号"]]},
                    {"type": "timeline", "items": [{"time": "1054", "title": "分裂", "text": "影响"}]}]},
                {"heading": "协议", "blocks": [
                    {"type": "steps", "items": [{"title": "握手", "text": "三次"}]},
                    {"type": "concepts", "items": [{"title": "TCP", "text": "可靠", "example": "网页"}]},
                    {"type": "list", "items": [{"title": "", "text": "一条"}]},
                    {"type": "formula", "label": "公式", "text": "a=b", "note": "说明"}]}],
            "key_concepts": [{"term": "信道", "def": "通道"}],
            "questions": [{"q": "为什么", "hint": "想", "answer": "因为"}],
            "recap": [{"title": "要点", "text": "说明"}]
        });
        let el = doc_elems("structure", &v, "录音");
        assert_eq!(
            types(&el),
            ["title", "card", "toc", "h", "p", "callout", "table", "timeline", "h", "steps", "cards", "bullets", "code",
             "h", "cards", "h", "questions", "h", "points"]
        );
        assert_eq!(el[0]["text"], "电信系统");
        assert_eq!(el[0]["sub"], "副标题");
        assert_eq!(el[0]["big"], true, "讲义标题用大标题字号");
        assert_eq!(el[1]["label"], "导读");
        assert_eq!(el[2]["items"][1], "协议");
        assert_eq!(el[3]["no"], "01");
        assert_eq!(el[3]["text"], "介质", "小节标题不带时间点（界面不显示）");
        assert_eq!(el[5]["tone"], "warn");
        assert_eq!(el[5]["label"], "注意", "没写小标题的提示框按语气给默认标题");
        assert_eq!(el[8]["no"], "02");
        assert_eq!(el[10]["items"][0]["example"], "网页");
        assert_eq!(el[13]["text"], "核心概念");
        assert_eq!(el[18]["items"][0]["title"], "要点");
    }

    /// 旧版精讲：流程 = 步骤，对照 = 三列表（对比项 / 左 / 右），重点 = 提示框
    #[test]
    fn old_structure_still_exports() {
        let v = json!({"flows": [{"title": "流程A", "steps": [{"text": "一", "refs_ms": []}]}],
                       "comparisons": [{"title": "对照B", "left_title": "左边", "right_title": "",
                                        "rows": [{"aspect": "", "left": "x", "right": "y"}]}],
                       "highlights": [{"text": "重点C", "refs_ms": [1000]}]});
        let el = doc_elems("structure", &v, "录音");
        assert_eq!(types(&el), ["title", "h", "steps", "h", "table", "callout"]);
        assert_eq!(el[4]["headers"], json!(["对比项", "左边", "右"]));
        assert_eq!(el[4]["rows"][0][0], "—");
        assert_eq!(el[5]["items"][0]["text"], "重点C");
    }

    /// 知识点 / 答疑：没有原文版，要原文时也用目标版；文件名 / 眉题不加"（原文）"
    #[test]
    fn single_version_kinds_ignore_orig() {
        assert_eq!(display_label("structure", true), "精讲（原文）");
        assert_eq!(display_label("summary", false), "摘要");
        assert_eq!(display_label("concepts", true), "知识点");
        assert_eq!(display_label("glossary", true), "术语表");
        assert_eq!(display_label("qa", true), "答疑");
        assert!(label_of("chat").is_none());
        let el = doc_elems("qa", &json!({"items": [{"point": "原句", "explain": "讲解"}], "advice": "多复习"}), "录音");
        assert_eq!(types(&el), ["title", "qa", "callout"]);
        assert_eq!(el[2]["label"], "复习建议");
    }

    /// 格式解析只放行三种，且扩展名/类型名对得上
    #[test]
    fn format_parsing_is_strict() {
        assert_eq!(Format::parse("MD").map(|f| f.ext()), Some("md"));
        assert_eq!(Format::parse("docx").map(|f| f.ext()), Some("docx"));
        assert_eq!(Format::parse("pdf").map(|f| f.ext()), Some("pdf"));
        assert!(Format::parse("txt").is_none());
        assert!(Format::parse("").is_none());
    }
}
