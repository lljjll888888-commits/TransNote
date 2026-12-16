//! P3：本地翻译（意大利语/英语 → 中文）
//!
//! 为什么用同一个 M2M100 模型覆盖 it→zh 和 en→zh
//! ------------------------------------------------
//! 1. 一个模型、一条工具链（都是 CTranslate2），部署简单
//! 2. **直译**，避免「it→en→zh」两跳的误差叠加
//! 3. `facebook/m2m100_418M` 是 MIT 许可，最干净
//!
//! 与缓存的关系
//! -------------
//! 译文写回数据库的 `translation` 列。已翻译的内容再次打开**不会重译**，
//! 与转写遵守同一条铁律（见 `transcribe.rs` ）。

use tauri::{AppHandle, Emitter};

use crate::models::TranslatedCue;
use crate::{app_paths, asr, db};

/// 一次翻译请求的结果
#[derive(Debug, Clone, serde::Serialize)]
pub struct TranslateResult {
    pub video_id: String,
    /// "caption" | "transcript"
    pub source_kind: String,
    pub source_lang: String,
    pub target_lang: String,
    pub count: usize,
    pub from_cache: bool,
    pub elapsed_sec: f64,
    /// 带译文的完整段落
    pub cues: Vec<TranslatedCue>,
}

/// 把内部语种代码映射成 M2M100 认识的代码。
///
/// whisper / YouTube 给出来的可能是 `zh-Hans`、`en-US` 这类带地区的形式，
/// M2M100 只认两位主语言码。
fn normalize_lang(raw: &str) -> String {
    let lower = raw.to_ascii_lowercase();
    let primary = lower
        .split(['-', '_'])
        .next()
        .unwrap_or(&lower)
        .to_string();

    match primary.as_str() {
        // 中文的各种写法统一成 zh
        "zh" | "cmn" | "yue" | "wuu" => "zh".to_string(),
        "iw" => "he".to_string(),   // 希伯来语旧码
        "in" => "id".to_string(),   // 印尼语旧码
        "ji" => "yi".to_string(),   // 意第绪语旧码
        other => other.to_string(),
    }
}

/// 猜测源语言：优先用转写/字幕检测到的语种。
fn detect_source_lang(video_id: &str, source_kind: &str) -> Result<String, String> {
    let paths = app_paths();
    let state = db::cache_state(&paths.db, video_id)?;

    // 本地转写检测到的语种最可靠
    if let Some(l) = state.transcript_lang.as_deref() {
        if !l.is_empty() {
            return Ok(normalize_lang(l));
        }
    }

    let row = db::get_videometa(&paths.db, video_id)?;
    if let Some(r) = row {
        if let Some(l) = r.detected_lang.as_deref() {
            if !l.is_empty() {
                return Ok(normalize_lang(l));
            }
        }
    }

    let _ = source_kind;
    // 兜底：用户的课程主要是意大利语和英语，英语更常见
    Ok("en".to_string())
}

/// 读取某个内容的原文段落。
///
/// 转写那一路用**界面显示的那一份**（精校优先、否则实时）：译文就是写给这一份的，
/// 读错来源会让"翻译了却看不见"。字幕只有一套，传什么都一样。
fn load_source_cues(
    video_id: &str,
    source_kind: &str,
) -> Result<Vec<crate::models::SubtitleCue>, String> {
    let paths = app_paths();
    if source_kind == "caption" {
        db::load_caption_cues(&paths.db, video_id)
    } else {
        let src = db::display_transcript_source(&paths.db, video_id);
        db::load_transcript(&paths.db, video_id, &src)
    }
}

/// 翻译入口：把某个内容的字幕或转写翻成中文，并把结果落库。
///
/// `force = true` 时忽略已有译文重新翻译。
pub async fn translate_article(
    app: AppHandle,
    video_id: String,
    source_kind: String,
    force: bool,
) -> Result<TranslateResult, String> {
    let paths = app_paths();
    let source_kind = if source_kind == "caption" {
        "caption".to_string()
    } else {
        "transcript".to_string()
    };

    // 目标语言来自设置（录音页 / 文件分析页 / 内容页共用同一份配置）
    let target = crate::settings::get(&paths.db, crate::settings::KEY_TARGET_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| crate::settings::TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| crate::settings::DEFAULT_TARGET_LANG.to_string());
    let target_label = crate::settings::target_lang_label(&target);

    // ---------- 1. 查已有译文（铁律：不重复翻译）----------
    // 注意来源：转写有"精校/实时"两套行，必须读**界面正在显示的那一份**，
    // 否则（老 bug）会把两套混起来数，出现 764 段译文对上 563 段原文的错位。
    let display_source = if source_kind == "caption" {
        String::new()
    } else {
        db::display_transcript_source(&paths.db, &video_id)
    };
    if !force {
        let existing =
            db::load_with_translation(&paths.db, &video_id, &source_kind, &display_source)?;
        if !existing.is_empty() && existing.iter().all(|(_, t)| t.is_some()) {
            let source_lang = detect_source_lang(&video_id, &source_kind)?;
            emit_log(
                &app,
                &format!("译文命中缓存：{} 段（未重新翻译）", existing.len()),
            );
            return Ok(TranslateResult {
                video_id,
                source_kind,
                source_lang,
                target_lang: target.clone(),
                count: existing.len(),
                from_cache: true,
                elapsed_sec: 0.0,
                cues: to_translated(existing),
            });
        }
    }

    // ---------- 2. 取原文 ----------
    let cues = load_source_cues(&video_id, &source_kind)?;
    if cues.is_empty() {
        return Err(format!(
            "没有可翻译的内容（{source_kind} 为空）。请先转写或提取字幕。"
        ));
    }

    let source_lang = detect_source_lang(&video_id, &source_kind)?;
    emit_log(
        &app,
        &format!(
            "开始翻译：{} 段，{} → {}（本地 NLLB-200）",
            cues.len(),
            source_lang,
            target_label
        ),
    );

    // 如果原本就是目标语言，不用翻
    if source_lang == target {
        let identity: Vec<String> = cues.iter().map(|c| c.text.clone()).collect();
        db::save_cue_translations(
            &paths.db,
            &video_id,
            &source_kind,
            &display_source,
            &identity,
        )?;
        let t0 = std::time::Instant::now();
        emit_log(&app, &format!("原文已是{target_label}，跳过翻译"));
        return Ok(TranslateResult {
            video_id: video_id.clone(),
            source_kind: source_kind.clone(),
            source_lang,
            target_lang: target.clone(),
            count: cues.len(),
            from_cache: false,
            elapsed_sec: t0.elapsed().as_secs_f64(),
            cues: cues
                .into_iter()
                .zip(identity)
                .enumerate()
                .map(|(i, (c, t))| TranslatedCue {
                    index: i,
                    start_ms: c.start_ms,
                    end_ms: c.end_ms,
                    text: c.text,
                    translation: Some(t),
                })
                .collect(),
        });
    }

    // ---------- 3. 调用 worker 翻译 ----------
    let texts: Vec<String> = cues.iter().map(|c| c.text.clone()).collect();
    let t0 = std::time::Instant::now();
    let translations =
        asr::translate_blocking(app.clone(), texts, source_lang.clone(), target.clone()).await?;
    let elapsed = t0.elapsed().as_secs_f64();

    if translations.len() != cues.len() {
        emit_log(
            &app,
            &format!(
                "⚠️ 译文数量与原文不一致（{} vs {}），按较短的截断",
                translations.len(),
                cues.len()
            ),
        );
    }

    // ---------- 4. 落库（下次打开直接读，不重译）----------
    // 写到**界面显示的那一份**稿子上（见上面的 display_source）
    db::save_cue_translations(
        &paths.db,
        &video_id,
        &source_kind,
        &display_source,
        &translations,
    )?;

    emit_log(
        &app,
        &format!(
            "翻译完成：{} 段，耗时 {:.1}s（已存入数据库，下次打开瞬时载入）",
            translations.len(),
            elapsed
        ),
    );

    // 组装返回
    let merged: Vec<(crate::models::SubtitleCue, Option<String>)> = cues
        .into_iter()
        .zip(translations.into_iter().map(Some))
        .collect();
    let count = merged.len();

    Ok(TranslateResult {
        video_id,
        source_kind,
        source_lang,
        target_lang: target,
        count,
        from_cache: false,
        elapsed_sec: elapsed,
        cues: to_translated(merged),
    })
}

fn to_translated(
    rows: Vec<(crate::models::SubtitleCue, Option<String>)>,
) -> Vec<TranslatedCue> {
    rows.into_iter()
        .enumerate()
        .map(|(i, (c, t))| TranslatedCue {
            index: i,
            start_ms: c.start_ms,
            end_ms: c.end_ms,
            text: c.text,
            translation: t,
        })
        .collect()
}

/// 查询翻译相关状态，前端用来决定按钮是否可用
pub fn translation_status(video_id: &str) -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let cap_total = db::load_caption_cues(&paths.db, video_id).map(|v| v.len()).unwrap_or(0);
    // 原文与译文都按**界面显示的那一份稿子**来数（精校优先、否则实时：
    // 这是 `load_cached_all` 读原文时的同一判据）。以前这里读的是"精校"
    // 却在译文那边读了全部来源，于是按钮显示「重新翻译（764/563）」——
    // 764 是精校 563 + 实时 201，用户一眼就看出不对。
    let tr_source = db::display_transcript_source(&paths.db, video_id);
    let tr_total = db::load_transcript(&paths.db, video_id, &tr_source)
        .map(|v| v.len())
        .unwrap_or(0);

    let cap_translated = db::load_with_translation(&paths.db, video_id, "caption", "")
        .map(|v| v.iter().filter(|(_, t)| t.is_some()).count())
        .unwrap_or(0);
    let tr_translated = db::load_with_translation(&paths.db, video_id, "transcript", &tr_source)
        .map(|v| v.iter().filter(|(_, t)| t.is_some()).count())
        .unwrap_or(0);

    // ⚠️ 2026-10-03 用户两次看到"翻译模型未安装"，其实模型装得好好的：
    // 这里原来**写死检查 NLLB 目录**，而界面早已只提供 m2m100（NLLB 是禁商用的，不发了）
    // → `modelInstalled` 永远是 false → 一直误报。改成按**当前设置的模型**检查，
    // 并把另一个目录当备选，两者都没有才提示用户。
    let active = crate::settings::mt_model(&paths.db);
    let mt_root = paths.models.join("translate");
    let model_dir = mt_root.join(crate::settings::mt_model_dir(&active));
    let other = if active == "m2m100" { "nllb" } else { "m2m100" };
    let fallback_dir = mt_root.join(crate::settings::mt_model_dir(other));

    Ok(serde_json::json!({
        "captionTotal": cap_total,
        "captionTranslated": cap_translated,
        "transcriptTotal": tr_total,
        "transcriptTranslated": tr_translated,
        "modelInstalled": model_dir.join("model.bin").exists(),
        "modelDir": model_dir.to_string_lossy(),
        // 另一个模型在不在；两个都没有界面才提示
        "fallbackInstalled": fallback_dir.join("model.bin").exists(),
    }))
}

fn emit_log(app: &AppHandle, msg: &str) {
    let _ = app.emit("extract://log", msg.to_string());
}
