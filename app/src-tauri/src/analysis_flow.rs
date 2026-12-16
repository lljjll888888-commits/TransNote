//! AI 分析主流程（不直接对界面）：读转写稿、选语言、分块 / 整节调 API、缓存指纹、生成并存库。
//!
//! AI 分析（P6-b 章节 / P6-c 术语表 / P6-d 摘要）
//!
//! 三个命令长得很像，所以共用一个内部实现：读转写稿 → 调 API → 存库。
//! 产物存在 analyses 表里，**可以重复生成**（换模型/改提示词后重跑覆盖）。

use tauri::{AppHandle, Emitter};

use crate::{ai, analysis, app_paths, db, settings};

/// 语言置信度低于这个值就不"认定"源语言（用户要求：低于 15% 照常生成原文版）
pub(crate) const LANG_PROB_FLOOR: f64 = 0.15;

/// 把某个内容的转写稿读成 analysis::Cue 列表，并说明"用的是哪一版转写"。
///
/// 选稿顺序**不写死字符串**，而是先问数据库有哪些来源：
///   1. 优先 `refined` —— 这是 turbo 整段转写的精校稿，也是唯一会落库的稿子
///      （实时字幕只是显示用的旁路流，从不写 transcript_segments）
///   2. 否则取段数最多的那个来源，避免因为意外的 source 值而误报"没有转写稿"
///
/// 为什么要返回来源：分析产物要记录自己是基于 `refined`（精校稿）还是 `realtime`
/// （实时缓存稿）生成的 —— 精校完成后界面才能标出"这份分析基于未精校文本"。
///
/// 注：曾经还有一个只返回 cues、丢掉来源的包装函数，后来没有任何调用点
/// （编译器警告 `function is never used`），已删掉，只留这一个入口，
/// 免得下次有人用了它却拿不到"基于哪版"的信息。
fn load_transcript_cues_with_source(video_id: &str) -> Result<(Vec<analysis::Cue>, String), String> {
    let paths = app_paths();

    let sources = db::transcript_sources(&paths.db, video_id)?;
    let chosen: Option<String> = if sources.is_empty() {
        None
    } else if sources.iter().any(|(s, _)| s == "refined") {
        Some("refined".to_string())
    } else {
        // 段数最多的来源
        sources
            .iter()
            .max_by_key(|(_, n)| *n)
            .map(|(s, _)| s.clone())
    };

    let chosen_src = chosen.clone().unwrap_or_default();
    let segs = match chosen {
        Some(src) => {
            eprintln!(
                "[analysis] 使用转写来源 '{src}'（该内容共有 {} 种来源）",
                sources.len()
            );
            db::load_transcript(&paths.db, video_id, &src)?
        }
        None => Vec::new(),
    };

    let cues: Vec<analysis::Cue> = segs
        .into_iter()
        .filter(|c| !c.text.trim().is_empty())
        .map(|c| analysis::Cue {
            index: c.index,
            start_ms: c.start_ms,
            end_ms: c.end_ms,
            text: c.text,
        })
        .collect();
    Ok((cues, chosen_src))
}

/// 「原文版」的 kind 后缀：`chapters@orig` 表示"用原文语言写的章节"。
///
/// 为什么用后缀而不是给表加一列：`analyses` 的主键是 (video_id, kind)，
/// 后缀天然复用它 —— `get_analysis` / 缓存判断 / 覆盖写入全都不用改，
/// 也不会出现"新旧两份并存"（同一个 kind 永远是覆盖）。
const KIND_ORIG_SUFFIX: &str = "@orig";

/// 源语言是否**可以认定**为与目标语言相同（决定要不要藏起"原文版"）。
///
/// 用户 2026-09 指定：识别失败、或置信度 < 15% 时**都不算相同** ——
/// 也就是照常提供原文版，不因为一次不可靠的判断把功能藏起来。
/// 这条内容转写稿语言的中文名（如「意大利语」）：原文版改写时写明给模型，不知道就空串。
/// 为什么要写明：原文版改写关掉思考后，只说"转写稿的语言"时模型会把中文原样抄回（2026-10-15 真机）。
fn source_lang_name(db: &std::path::Path, video_id: &str) -> String {
    let Ok(Some(meta)) = crate::db::get_videometa(db, video_id) else {
        return String::new();
    };
    let Some(code) = meta
        .transcript_lang
        .filter(|s| !s.trim().is_empty())
        .or(meta.detected_lang.filter(|s| !s.trim().is_empty()))
    else {
        return String::new();
    };
    let code = code.trim().to_lowercase();
    let name = settings::target_lang_label(&code);
    // target_lang_label 不认识的代码会回落成「中文」—— 那不是真的中文，宁可不写
    if name == "中文" && code != "zh" {
        String::new()
    } else {
        name.to_string()
    }
}

fn same_language_confidence(db: &std::path::Path, video_id: &str) -> bool {
    let target = settings::get(db, settings::KEY_TARGET_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| settings::TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| settings::DEFAULT_TARGET_LANG.to_string());

    let Ok(Some(meta)) = crate::db::get_videometa(db, video_id) else {
        return false;
    };
    let Some(src) = meta
        .transcript_lang
        .clone()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| meta.detected_lang.clone().filter(|s| !s.trim().is_empty()))
    else {
        return false; // 识别失败 → 不算相同
    };
    let prob = settings::get(db, &format!("langprob:{video_id}"))
        .ok()
        .flatten()
        .and_then(|v| v.trim().parse::<f64>().ok());
    if matches!(prob, Some(p) if p < LANG_PROB_FLOOR) {
        return false; // 置信度过低 → 不算相同
    }
    src.trim().to_lowercase() == target
}

/// 真正调用模型的地方（带"第 N 次调用"日志）。
///
/// 为什么要包一层：**摘要是唯一"多次调用"的分类**（长稿要先分块提炼再合并，
/// 886 段 ≈ 3 块 + 1 次合并 = 4 次请求，每次几十秒）。用户看到"摘要一直在生成中"
/// 会以为卡死了 —— 日志里能看到第几次调用就知道它还在动。
fn run_kind_build(
    app: &AppHandle,
    video_id: &str,
    kind: analysis::AnalysisKind,
    cfg: &settings::AiConfig,
    cues: &[analysis::Cue],
    out_lang: &str,
    // 答疑专用：由「用户标记的段落 + 上下文」拼好的文稿（其它类型为 None）
    qa_doc: Option<&str>,
    // 原文版专用：目标语言版的结果。给了就**不独立生成**，而是逐条改写它（见 analysis::merge_texts）
    orig_from: Option<&serde_json::Value>,
) -> Result<(serde_json::Value, String), String> {
    let label = match kind {
        analysis::AnalysisKind::Chapters => "章节",
        analysis::AnalysisKind::Glossary => "术语表",
        analysis::AnalysisKind::Summary => "摘要",
        analysis::AnalysisKind::Structure => "精讲",
        analysis::AnalysisKind::Qa => "答疑",
        analysis::AnalysisKind::Concepts => "知识点清单",
    };
    // 单次超时（用户 2026-09 确认）：普通分类 60s；精讲与摘要这类长输出 180s。
    // 太短会误杀"本来就慢但能成功"的调用，太长会让失败等太久。
    // 2026-10-15：精讲改成讲义（导读 + 多节讲解 + 概念 + 思考题 + 回顾），输出是原来的好几倍
    // （一节长课约 6–10k token，思考模式还要先想），180s 会把正常的调用误杀 → 放宽到 420s。
    // 它的原文版改写也走这一档（输出一样长）。
    let timeout = match kind {
        analysis::AnalysisKind::Chapters | analysis::AnalysisKind::Glossary => 60,
        analysis::AnalysisKind::Qa => 120,
        analysis::AnalysisKind::Summary | analysis::AnalysisKind::Concepts => 180,
        analysis::AnalysisKind::Structure => 420,
    };
    let calls = std::cell::Cell::new(0usize);
    // 真实尝试次数（首次 + 重试）。⚠️ 必须**每个调用阶段重新计数**：
    // 摘要一次生成会调用这个闭包 N+1 次（N 个分块 + 1 次合并），
    // 如果 attempts 只在整个 kind 里累加，note_call 每次都会把"累计到现在的次数"
    // 记一遍 —— 真机上就出现了"6 次调用（其中重试 10 次）"这种荒唐数字。
    let attempts = std::cell::Cell::new(0u64);
    // 能不能与同批其它调用共享前缀（决定命中率该不该被算进"前缀对齐有没有生效"）。
    // 摘要的分块/合并阶段每次的输入都不一样，它们之间**天生没有共同前缀**，
    // 命中率必然是 0 —— 把那 0% 混进总命中率会把真相盖住（真机日志里就是这么误报的）。
    // 2026-10-15 起一般长度的课摘要是整节一次调用（与精讲同一个前缀），只有超长课才分块。
    let shareable = kind != analysis::AnalysisKind::Summary
        || orig_from.is_some()
        || cues.iter().map(|c| c.text.chars().count()).sum::<usize>() <= analysis::SUMMARY_WHOLE_MAX_CHARS;
    // 原文版是把目标版逐条改写成原文（纯翻译），关掉思考（见 ChatOpts::rewrite 的实测数字）
    let chat_opts = if orig_from.is_some() {
        analysis::ChatOpts::rewrite(kind)
    } else {
        analysis::ChatOpts::new(kind)
    };
    let logged = |sys: &str, user: &str| {
        calls.set(calls.get() + 1);
        attempts.set(0); // 每个调用阶段从 0 开始数，见上方注释
        emit_analysis_log(
            app,
            &format!(
                "{}：第 {} 次调用模型…（单次可能几十秒，思考模式较慢）",
                label,
                calls.get()
            ),
        );
        // 请求内自动重试（用户要求"不要靠用户手点"）：同一分类内最多重试 2 次
        // （共 3 次调用），指数退避 1s→2s→4s；每次失败都写进日志，全部失败才把
        // 可读原因抛给界面。参数/鉴权类错误不会重试，避免白花钱。
        let r = ai::with_retry(
            label,
            2,
            |budget: u32| {
                attempts.set(attempts.get() + 1);
                // budget<100 = 上一次因为"内容超长"失败 → 真的把输入裁短再试
                // （以前这里原样重发，等于明知会失败还再花一次钱）
                let user = if budget >= 100 {
                    std::borrow::Cow::Borrowed(user)
                } else {
                    let limit = user.chars().count() * budget as usize / 100;
                    emit_analysis_log(
                        app,
                        &format!("输入超长：裁到 {budget}%（约 {limit} 字）后重试…"),
                    );
                    std::borrow::Cow::Owned(ai::cap_text(user, limit))
                };
                analysis::chat(cfg, sys, &user, timeout, chat_opts)
            },
            |msg| emit_analysis_log(app, msg),
        );
        // 用量（含缓存命中）归属到这条录音（用户要求"成本可见"）
        let u = ai::take_last_usage();
        ai::note_call(video_id, attempts.get().saturating_sub(1), u, shareable);
        r
    };

    // ---- 「课程词表 + 已确认术语」：用户 2026-10-03 的第四件事（AI 不要照抄听写错误）----
    //
    // 两样东西：① 用户在设置里维护的课程词表 / 专业术语正确写法；
    //          ② 这条内容自己已生成过的术语表（term 列 = 这个内容里已确认的写法）。
    // 都作为"权威写法"交给模型，让它同一个术语全篇统一；
    // 纠错规则本身在 analysis 的 system 铁律里（第 5–8 条），这里只提供"改成什么"。
    let extras = {
        let db_path = app_paths().db.clone();
        let dict = settings::ai_dict(&db_path);
        let mut terms: Vec<String> = Vec::new();
        if let Ok(Some((payload, _, _, _))) = db::load_analysis(&db_path, video_id, "glossary") {
            if let Ok(arr) = serde_json::from_str::<Vec<serde_json::Value>>(&payload) {
                for t in arr {
                    if let Some(x) = t.get("term").and_then(|v| v.as_str()) {
                        terms.push(x.to_string());
                    }
                }
            }
        }
        analysis::extras_block(&dict, &terms)
    };
    if !extras.is_empty() {
        emit_analysis_log(
            app,
            "已把「课程词表 / 已确认术语」交给模型：同一术语会全篇统一，听写错词按上下文纠正",
        );
    }

    // 原文版：按目标版逐条改写（一次调用；结构 / 条目数 / 时间戳由代码保证与目标版一致）
    if let Some(target) = orig_from {
        let lang = source_lang_name(&app_paths().db, video_id);
        let v = analysis::build_orig_rewrite_with(&logged, cues, target, &extras, &lang)?;
        return Ok((v, format!("{label}原文版（与目标语言版逐条对应）")));
    }

    match kind {
        analysis::AnalysisKind::Chapters => {
            let ch = analysis::build_chapters_with(&logged, cues, out_lang, &extras)?;
            Ok((
                serde_json::to_value(&ch).unwrap_or(serde_json::Value::Null),
                if ch.is_empty() {
                    "章节：这类内容里没有可切分的章节".to_string()
                } else {
                    format!("生成了 {} 个章节（模型调用 {} 次）", ch.len(), calls.get())
                },
            ))
        }
        analysis::AnalysisKind::Glossary => {
            let t = analysis::build_glossary_with(&logged, cues, &extras)?;
            Ok((
                serde_json::to_value(&t).unwrap_or(serde_json::Value::Null),
                if t.is_empty() {
                    "术语表：这类内容里没有可抽取的术语".to_string()
                } else {
                    format!("抽出 {} 条术语", t.len())
                },
            ))
        }
        analysis::AnalysisKind::Summary => {
            let s = analysis::build_summary_with(&logged, cues, out_lang, &extras)?;
            Ok((
                serde_json::to_value(&s).unwrap_or(serde_json::Value::Null),
                if s.points.is_empty() && s.overview.trim().is_empty() {
                    "摘要：这类内容里没有可提炼的要点".to_string()
                } else {
                    format!(
                        "摘要 {} 条要点，{} 条重点提示（模型调用 {} 次）",
                        s.points.len(),
                        s.emphasis.len(),
                        calls.get()
                    )
                },
            ))
        }
        analysis::AnalysisKind::Structure => {
            let st = analysis::build_structure_with(&logged, cues, out_lang, &extras)?;
            Ok((
                serde_json::to_value(&st).unwrap_or(serde_json::Value::Null),
                if st.is_empty() {
                    "精讲：这类内容里没有可讲解的课程内容".to_string()
                } else {
                    format!(
                        "精讲讲义「{}」：{} 节、{} 个核心概念、{} 道思考题",
                        st.title,
                        st.sections.len(),
                        st.key_concepts.len(),
                        st.questions.len()
                    )
                },
            ))
        }
        analysis::AnalysisKind::Qa => {
            let doc = qa_doc.unwrap_or("");
            let r = analysis::build_qa_with(&logged, doc, cues, out_lang, &extras)?;
            Ok((
                serde_json::to_value(&r).unwrap_or(serde_json::Value::Null),
                format!(
                    "答疑：讲了 {} 处标记（模型调用 {} 次）",
                    r.items.len(),
                    calls.get()
                ),
            ))
        }
        analysis::AnalysisKind::Concepts => {
            let r = analysis::build_concepts_with(&logged, cues, out_lang, &extras)?;
            Ok((
                serde_json::to_value(&r).unwrap_or(serde_json::Value::Null),
                if r.items.is_empty() {
                    "知识点：这类内容里没有可整理的知识点".to_string()
                } else {
                    format!("知识点清单：{} 条", r.items.len())
                },
            ))
        }
    }
}

/// 同步版本（供命令与"自动章节"共用）。
///
/// 抽出来是因为自动章节要在**后台线程**里跑，不能走 async 命令那条路；
/// 两处共用同一份实现才能保证行为一致。
/// 录音文件指纹：路径 + 大小 + 修改时间。文件换了内容指纹就会变（用户要求"不能只用文件名做 key"）。
fn media_fingerprint(video_id: &str) -> String {
    let paths = app_paths();
    let dir = paths.media.join(video_id);
    let mut best: Option<(String, u64, u64)> = None;
    if let Ok(rd) = std::fs::read_dir(&dir) {
        for e in rd.flatten() {
            let p = e.path();
            if !p.is_file() {
                continue;
            }
            let name = p.file_name().and_then(|s| s.to_str()).unwrap_or("").to_string();
            // 只看音频/视频本体，忽略 sidecar 文本与译文缓存
            if name.ends_with(".txt") || name.ends_with(".json") {
                continue;
            }
            let (size, mtime) = match std::fs::metadata(&p) {
                Ok(m) => (
                    m.len(),
                    m.modified()
                        .ok()
                        .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
                        .map(|d| d.as_secs())
                        .unwrap_or(0),
                ),
                Err(_) => continue,
            };
            match &best {
                Some((_, s, _)) if *s >= size => {}
                _ => best = Some((name, size, mtime)),
            }
        }
    }
    match best {
        Some((n, s, m)) => format!("{n}:{s}:{m}"),
        None => "none".to_string(),
    }
}

/// 转写文本指纹：段数 + 总字数 + 内容哈希（FNV-1a）。精校后文本会变 → 指纹变 → 缓存失效。
fn transcript_fingerprint(cues: &[analysis::Cue]) -> String {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    let mut chars = 0usize;
    for c in cues {
        for b in c.text.as_bytes() {
            h ^= *b as u64;
            h = h.wrapping_mul(0x100_0000_01b3);
        }
        chars += c.text.chars().count();
    }
    format!("{}段{}字{:016x}", cues.len(), chars, h)
}

/// 长文本按上下文预算裁剪：保留开头 + 结尾的段落（中间丢弃），避免整轮超长反复重试。
fn cap_cues(cues: &[analysis::Cue], budget: usize) -> Vec<analysis::Cue> {
    let total: usize = cues.iter().map(|c| c.text.chars().count()).sum();
    if total <= budget || cues.is_empty() {
        return cues.to_vec();
    }
    let head_budget = budget * 3 / 5;
    let tail_budget = budget - head_budget;
    let mut head: Vec<analysis::Cue> = Vec::new();
    let mut acc = 0usize;
    for c in cues {
        if acc >= head_budget {
            break;
        }
        acc += c.text.chars().count();
        head.push(c.clone());
    }
    let mut tail: Vec<analysis::Cue> = Vec::new();
    let mut acc2 = 0usize;
    for c in cues.iter().rev() {
        if acc2 >= tail_budget {
            break;
        }
        acc2 += c.text.chars().count();
        tail.push(c.clone());
    }
    tail.reverse();
    let dropped = cues.len().saturating_sub(head.len() + tail.len());
    eprintln!("[analysis] 转写过长（{total} 字 > 预算 {budget}），中间丢弃 {dropped} 段");
    head.extend(tail);
    head
}

/// 原文版的底稿：目标语言版的结果。
///
/// 走普通的生成入口（有有效缓存就零调用，输入变了才重做）。目标版恰好正在另一个任务里生成时
/// （前端"生成全部"会并发），`generate_analysis_sync` 自己会等它跑完再读结果（见 [`DUP_WAIT_MAX`]），
/// 不重复调用模型 —— 这里不用再循环重试。
///
/// ⚠️ 这里替目标版生成的结果会**落库**：界面上目标版那一格如果停在"失败"，
/// 原文版成功后前端要把它刷新成"已生成"（AnalysisPanel 的 runOne，用户 2026-12-10 报的
/// "有几项显示失败，全部跑完点重试一秒就好"就是这个）。
fn ensure_target_analysis(app: &AppHandle, video_id: &str, base_kind: &str) -> Result<serde_json::Value, String> {
    generate_analysis_sync(app, video_id, base_kind, false)
        .map(|v| v.get("result").cloned().unwrap_or(serde_json::Value::Null))
        .map_err(|e| format!("原文版要以目标语言版为底稿，但目标语言版没能生成：{e}"))
}

/// 同一类已经在跑时，后来的请求最多等它多久（之后告诉用户"还在后台跑"，不报失败、不抢着再调模型）。
///
/// 30 分钟的来历：精讲单次调用上限 420s，正常一节课的精讲 + 原文版改写几分钟就完；
/// 这个数只是兜底，防止某个任务异常久时请求线程永远挂着。
const DUP_WAIT_MAX: std::time::Duration = std::time::Duration::from_secs(30 * 60);

/// 告诉界面这一类现在处在哪一步（`analysis://stage`）：
/// - `base`：原文版在等目标语言版（它的底稿）生成完；
/// - `dup`：同一类已经有一个在跑（刚才点过一次 / 原文版正在替它生成底稿），在等它；
/// - `run`：真的在调模型。
///
/// 用户 2026-12-10：原文版等底稿要两三分钟，界面只显示"生成中"，看着像卡住了，就一直点重试。
fn emit_stage(app: &AppHandle, video_id: &str, kind: &str, stage: &str) {
    let _ = app.emit(
        "analysis://stage",
        serde_json::json!({ "videoId": video_id, "kind": kind, "stage": stage }),
    );
}

/// 库里这一类的结果**正好对应这次的输入**（缓存键一致）就返回它，形状与"命中缓存"时一样。
fn cached_result(
    db_path: &std::path::Path,
    video_id: &str,
    kind: &str,
    cache_key: &str,
) -> Option<serde_json::Value> {
    let (payload, model, created_at, based_on_row) = db::load_analysis(db_path, video_id, kind).ok()??;
    if db::analysis_cache_key(db_path, video_id, kind).as_deref() != Some(cache_key) {
        return None;
    }
    let value: serde_json::Value = serde_json::from_str(&payload).unwrap_or(serde_json::Value::Null);
    Some(serde_json::json!({
        "videoId": video_id,
        "kind": kind,
        "cached": true,
        "cacheHit": true,
        "model": model,
        "createdAt": created_at,
        "basedOn": based_on_row,
        "result": value,
    }))
}

pub(crate) fn generate_analysis_sync(
    app: &AppHandle,
    video_id: &str,
    kind: &str,
    force: bool,
) -> Result<serde_json::Value, String> {
    {
        let paths = app_paths();
        // kind 可能带 `@orig` 后缀（原文版）—— 先拆出来
        let is_orig = kind.ends_with(KIND_ORIG_SUFFIX);
        let base_kind = kind.trim_end_matches(KIND_ORIG_SUFFIX);
        let kind_enum = analysis::AnalysisKind::parse(base_kind)
            .ok_or_else(|| format!("未知的分析类型：{kind}"))?;

        // 原文版：源语言与目标语言相同时**在生成逻辑里直接拒绝**（不只是界面上藏起来），
        // 否则会白产出一份与目标版重复的报告、还多花一倍 token（用户明确要求）。
        if is_orig && same_language_confidence(&paths.db, video_id) {
            return Err(
                "这条内容的语言与目标语言相同，不需要原文版（已自动跳过，不消耗 token）"
                    .to_string(),
            );
        }

        // 原文版的底稿 = 目标语言版（用户 2026-10-15：原文版以前独立生成，内容与中文版对不上）。
        // 没有就先生成（有缓存就零调用）；目标版正在别的任务里生成时等它，不重复花钱。
        let orig_base: Option<serde_json::Value> = if is_orig {
            emit_stage(app, video_id, kind, "base");
            Some(ensure_target_analysis(app, video_id, base_kind)?)
        } else {
            None
        };

        // 提示词要用的"输出语言"：原文版用 source，目标版用设置里的目标语言名
        let out_lang = if is_orig {
            "source".to_string()
        } else {
            let code = settings::get(&paths.db, settings::KEY_TARGET_LANG)
                .ok()
                .flatten()
                .map(|s| s.trim().to_lowercase())
                .filter(|s| settings::TARGET_LANGS.contains(&s.as_str()))
                .unwrap_or_else(|| settings::DEFAULT_TARGET_LANG.to_string());
            settings::target_lang_label(&code).to_string()
        };

        // ---- 先取配置与转写：缓存键需要"转写指纹 + 是否精校 + 语言 + 模型 + 提示词版本" ----
        let cfg = settings::ai_config(&paths.db).ok_or_else(|| {
            "还没有配置 AI：请到「设置 → AI 分析」填入 API Key，并打开「启用 AI 分析」。\
             （转写、翻译和实时字幕不受影响）"
                .to_string()
        })?;

        let (cues, based_on) = load_transcript_cues_with_source(video_id)?;

        // ---- 输入校验：不满足就直接报原因，**绝不先把请求发出去**（用户 2026-09）----
        if cues.is_empty() {
            return Err("这条内容还没有转写稿，无法分析。请先转写。".to_string());
        }
        if cfg.api_key.trim().is_empty() {
            return Err("API Key 是空的：请到「设置 → AI 分析」填写。".to_string());
        }
        if cfg.model.trim().is_empty() {
            return Err("还没选模型：请到「设置 → AI 分析」选择一个模型。".to_string());
        }
        let total_chars: usize = cues.iter().map(|c| c.text.chars().count()).sum();
        if total_chars < 40 {
            return Err(format!(
                "转写稿太短（只有 {total_chars} 字），生成不出有意义的结果。                 请确认这条内容真的转写成功了。"
            ));
        }

        // ---- 答疑专用：把「标记段 + 上下文」拼成文稿（没有标记就直接报错，不花钱）----
        //
        // 注意用**完整**转写稿拼（不能用下面 cap_cues 裁剪过的版本）：
        // 标记存的是数据库里的段号，裁剪会让段号错位。
        let qa_doc: Option<String> = if kind_enum.uses_marks() {
            let marks = db::list_marks(&paths.db, video_id)?;
            if marks.is_empty() {
                return Err(
                    "还没有标记任何段落：先在字幕列表里点每行左边的「☆」标出没听懂的地方，\
                     再回来点「归纳我标记的地方」"
                        .to_string(),
                );
            }
            let idx: Vec<i64> = marks.iter().map(|m| m.seg_index).collect();
            Some(analysis::marks_doc(&cues, &idx, 1))
        } else {
            None
        };

        // ---- 缓存键：覆盖所有会影响结果的输入（用户要求）----
        // 录音文件指纹 + 转写版本与内容指纹 + 语言/目标语言 + 模型 + 提示词版本 + 思考档位。
        // 只用 (video_id, kind) 判缓存会导致"换了目标语言/模型还复用旧结果"，
        // 也会漏掉"精校前后文本不同"这一关键差异。
        //
        // 思考档位放进去的理由：它直接改变产物（同一份稿子，关闭思考会给出错的时间戳），
        // 所以档位变了就必须重做，不能把昂贵的老结果当成新档位的结果返回。
        // 注意存的是**解析后的档位**（tag），不是设置里的原始值 ——
        // 这样"auto → low 但两者解析结果相同"不会白白让缓存失效。
        //
        // 答疑还要多一项：**标记指纹**。答疑的输入就是那些标记，
        // 用户多标/少标一处，结果就该重算（否则他会看到"改了标记结果没变"）。
        //
        // 键的版本从 v1 升到 v2：加了字段就等于换了语义，老键一律视为不匹配。
        // 后果可控 —— 过期只影响"下次点生成时要不要重跑"，读取已存结果不受影响。
        let effort = analysis::resolve_effort(&cfg.thinking, kind_enum).tag();
        let marks_key = if kind_enum.uses_marks() {
            db::marks_fingerprint(&paths.db, video_id)?
        } else {
            "na".to_string()
        };
        let mut cache_key = format!(
            "v3|{video_id}|{kind}|{out_lang}|{based_on}|{}|{}|{}|{}|{}|{marks_key}",
            cfg.model,
            analysis::prompt_version_for(kind_enum),
            effort,
            media_fingerprint(video_id),
            transcript_fingerprint(&cues)
        );
        // 原文版还要带上**底稿指纹**：目标版重新生成了，原文版就该跟着重做（否则又对不上）。
        // 以前独立生成的老原文版没有这一段 → 自然判为不匹配，下次生成时按新方式重做。
        if let Some(base) = &orig_base {
            use sha2::{Digest, Sha256};
            let h = Sha256::digest(base.to_string().as_bytes());
            cache_key.push_str(&format!("|from:{}", &format!("{h:x}")[..16]));
        }

        if !force {
            if let Ok(Some((payload, model, created_at, based_on_row))) =
                db::load_analysis(&paths.db, video_id, kind)
            {
                let stored = db::analysis_cache_key(&paths.db, video_id, kind);
                let hit = stored.as_deref() == Some(cache_key.as_str());
                if hit {
                    emit_analysis_log(
                        app,
                        "命中缓存：输入（转写/语言/模型/提示词/录音文件）都没变，零模型调用",
                    );
                    let value: serde_json::Value =
                        serde_json::from_str(&payload).unwrap_or(serde_json::Value::Null);
                    return Ok(serde_json::json!({
                        "videoId": video_id,
                        "kind": kind,
                        "cached": true,
                        "cacheHit": true,
                        "model": model,
                        "createdAt": created_at,
                        "basedOn": based_on_row,
                        "result": value,
                    }));
                }
                emit_analysis_log(
                    app,
                    "已有结果但输入变了（转写/语言/模型/提示词/思考档位之一），重新生成…",
                );
            }
        }

        // ---- 同一个 (录音, 分类) 只允许一个在跑（用户 2026-09-29：术语表被点了 3 次）----
        //
        // 为什么必须在这里挡：结果落库之前，"补生成/重新分析"点几次就会**真的调几遍模型**，
        // 用户为此付了三遍钱（约 20 万 token）。现在第二个请求会先等一小会儿
        // （很多情况是"刚点过、第一次马上就落库了"），拿到结果就直接返回；
        // 真还在跑就**等它跑完**，再读它落库的结果，并且**不碰 API**。
        //
        // 2026-12-10 改成"等"（原来只等 2.5 秒就报"正在生成中"）：用户在原文精讲等底稿时点了重试，
        // 第二个请求 2.5 秒后报错、界面标成红色的「失败」，可第一个几十秒后就成功落库了 —— 假失败。
        let job_key = format!("{video_id}|{kind}");
        let _job = loop {
            if let Some(g) = crate::ai::begin_job(&job_key) {
                break g;
            }
            emit_stage(app, video_id, kind, "dup");
            emit_analysis_log(
                app,
                &format!(
                    "「{kind}」已经在生成中（刚才点过一次，或原文版正在替它生成底稿）：\
                     等它完成后直接用它的结果，不重复调用模型…"
                ),
            );
            if !crate::ai::wait_job_released(&job_key, DUP_WAIT_MAX) {
                return Err(format!(
                    "「{kind}」已经在后台生成了 {} 分钟还没完成：可以先离开这个页面，\
                     稍后回来看（同一个任务不会重复扣费）",
                    DUP_WAIT_MAX.as_secs() / 60
                ));
            }
            if let Some(v) = cached_result(&paths.db, video_id, kind, &cache_key) {
                emit_analysis_log(app, "同一类刚生成完——直接用它的结果（没有重复调用模型）");
                return Ok(v);
            }
            // 前一个失败了：报**它的**原因，不自己再调一遍（否则用户点一次付两次钱）
            if let Some(e) = crate::ai::job_error(&job_key) {
                return Err(format!("同一类刚才那次生成没有成功：{e}"));
            }
            // 前一个跑完了、也没失败，但结果对应的输入和这次不同（比如中途转写稿变了）：自己来跑
        };
        crate::ai::clear_job_error(&job_key);
        emit_stage(app, video_id, kind, "run");

        // 下面这段失败时要把原因记在任务位上（在任务位释放**之前**），等在后面的请求才读得到
        let r = (|| -> Result<serde_json::Value, String> {
            let cfg = settings::ai_config(&paths.db).ok_or_else(|| {
                "还没有配置 AI：请到「设置 → AI 分析」填入 API Key，并打开「启用 AI 分析」。\
                 （转写、翻译和实时字幕不受影响）"
                    .to_string()
            })?;

            let (cues, based_on) = load_transcript_cues_with_source(video_id)?;
            if cues.is_empty() {
                return Err("这条内容还没有转写稿，无法分析。请先转写。".to_string());
            }

            emit_analysis_log(app, &format!(
                "开始生成{}（{} 段转写，模型 {}）…",
                match kind_enum {
                    analysis::AnalysisKind::Chapters => "章节",
                    analysis::AnalysisKind::Glossary => "术语表",
                    analysis::AnalysisKind::Summary => "摘要",
                    analysis::AnalysisKind::Structure => "精讲（步骤/对照）",
                    analysis::AnalysisKind::Qa => "答疑（只针对你标记的段落）",
                    analysis::AnalysisKind::Concepts => "知识点清单",
                },
                cues.len(),
                cfg.model
            ));

            // 长文本按上下文预算裁剪（用户要求"避免整轮超出长度导致反复重试"）：
            // 摘要与精讲输出长、输入也给得宽；普通分类收紧一些。
            // ⚠️ 答疑**不能裁**：它按段号定位标记，裁掉中间段会让段号错位。
            let budget = match kind_enum {
                analysis::AnalysisKind::Summary
                | analysis::AnalysisKind::Structure
                | analysis::AnalysisKind::Concepts => 120_000,
                _ => 60_000,
            };
            let cues = if kind_enum.uses_marks() {
                cues
            } else {
                cap_cues(&cues, budget)
            };

            let (payload, summary) = run_kind_build(
                app,
                video_id,
                kind_enum,
                &cfg,
                &cues,
                &out_lang,
                qa_doc.as_deref(),
                orig_base.as_ref(),
            )?;

            db::save_analysis(&paths.db, video_id, kind, &payload.to_string(), &cfg.model, &based_on)?;
            // 记下这次生成对应的缓存键：下次输入没变就直接命中（零模型调用）
            let _ = db::set_analysis_cache_key(&paths.db, video_id, kind, &cache_key);
            // 成本可见（用户要求）：本条录音的调用次数与 token
            emit_analysis_log(app, &ai::cost_line(video_id));

            // 记下"这份目标语言版是用哪种语言生成的"：用户切换目标语言后，
            // 旧内容保持不变（用户要求），界面据此提示"要按新语言重做请点重新分析"。
            if !is_orig {
                let code = settings::get(&paths.db, settings::KEY_TARGET_LANG)
                    .ok()
                    .flatten()
                    .map(|s| s.trim().to_lowercase())
                    .filter(|s| settings::TARGET_LANGS.contains(&s.as_str()))
                    .unwrap_or_else(|| settings::DEFAULT_TARGET_LANG.to_string());
                let _ = settings::set(
                    &paths.db,
                    &format!("analysislang:{video_id}"),
                    &code,
                );
            }

            emit_analysis_log(app, &format!("完成：{summary}"));

            Ok(serde_json::json!({
                "videoId": video_id,
                "kind": kind,
                "cached": false,
                "model": cfg.model,
                "result": payload,
            }))
        })();
        if let Err(e) = &r {
            crate::ai::set_job_error(&job_key, e);
        }
        r
    }
}

pub(crate) fn emit_analysis_log(app: &AppHandle, msg: &str) {
    // 同时也写到 stderr。
    //
    // 为什么必须两边都写：界面靠事件，但**无界面入口**（--run-analysis 这类
    // 自检/维护路径）没有窗口接收事件 —— 那些日志以前等于被丢掉了，
    // 于是"成本行（含缓存命中率）"在自检里根本看不到，只能靠猜。
    // stderr 是两条路都能看到的地方，所以在这里补一份。
    eprintln!("[analysis-log] {msg}");
    let _ = app.emit("extract://log", msg.to_string());
}
