//! AI 分析的界面命令 + 转写完成后的自动后续（自动章节 / 自动翻译）。

use tauri::{AppHandle, Emitter};

use crate::analysis_flow::{emit_analysis_log, generate_analysis_sync, LANG_PROB_FLOOR};
use crate::{analysis, app_paths, db, settings, translate};

/// 给分析页用：这条内容的源语言是什么、和目标语言是否相同。
///
/// 判定规则（用户 2026-09 指定）：
///   * 源语言识别失败（没记录）→ `same = false`（**照常提供原文版**）
///   * 置信度 < 15% → `same = false`（同上，不因为不可靠的识别把功能藏起来）
///   * 否则 源语言 == 目标语言 → `same = true`（原文版整体隐藏 + 禁用生成）
#[tauri::command]
pub async fn content_languages(video_id: String) -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let db = &paths.db;

    let target = settings::get(db, settings::KEY_TARGET_LANG)
        .ok()
        .flatten()
        .map(|s| s.trim().to_lowercase())
        .filter(|s| settings::TARGET_LANGS.contains(&s.as_str()))
        .unwrap_or_else(|| settings::DEFAULT_TARGET_LANG.to_string());

    // 转写稿语言（本地转写）优先，其次平台字幕语言
    let meta = crate::db::get_videometa(db, &video_id).ok().flatten();
    let (src, prob) = match &meta {
        Some(m) => {
            let lang = m
                .transcript_lang
                .clone()
                .filter(|s| !s.trim().is_empty())
                .or_else(|| m.detected_lang.clone().filter(|s| !s.trim().is_empty()));
            let p = settings::get(db, &format!("langprob:{video_id}"))
                .ok()
                .flatten()
                .and_then(|v| v.trim().parse::<f64>().ok());
            (lang, p)
        }
        None => (None, None),
    };

    let low_confidence = matches!(prob, Some(p) if p < LANG_PROB_FLOOR);
    let same = match (&src, low_confidence) {
        (Some(l), false) => l.trim().to_lowercase() == target,
        _ => false,
    };

    // 上一次生成目标语言版时用的是哪种语言（切换目标语言后界面据此提示）
    let last_analysis_lang = settings::get(db, &format!("analysislang:{video_id}"))
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty());

    Ok(serde_json::json!({
        "videoId": video_id,
        "sourceLang": src,
        "sourceLangProb": prob,
        "lowConfidence": low_confidence,
        "targetLang": target,
        "sameLanguage": same,
        "lastAnalysisLang": last_analysis_lang,
    }))
}

/// 生成章节（P6-b）
#[tauri::command]
pub async fn generate_chapters(app: AppHandle, video_id: String, force: Option<bool>) -> Result<serde_json::Value, String> {
    run_analysis_cmd(app, video_id, "chapters".into(), force.unwrap_or(false)).await
}

/// 生成术语表（P6-c）
#[tauri::command]
pub async fn generate_glossary(app: AppHandle, video_id: String, force: Option<bool>) -> Result<serde_json::Value, String> {
    run_analysis_cmd(app, video_id, "glossary".into(), force.unwrap_or(false)).await
}

/// 生成摘要（P6-d）
#[tauri::command]
pub async fn generate_summary(app: AppHandle, video_id: String, force: Option<bool>) -> Result<serde_json::Value, String> {
    run_analysis_cmd(app, video_id, "summary".into(), force.unwrap_or(false)).await
}

/// P6-e：精讲（步骤/流程 + 对照表 + 重点框）
#[tauri::command]
pub async fn generate_structure(app: AppHandle, video_id: String, force: Option<bool>) -> Result<serde_json::Value, String> {
    run_analysis_cmd(app, video_id, "structure".into(), force.unwrap_or(false)).await
}

/// 三个生成命令共用的实现
async fn run_analysis_cmd(
    app: AppHandle,
    video_id: String,
    kind: String,
    force: bool,
) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || generate_analysis_sync(&app, &video_id, &kind, force))
        .await
        .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 通用生成入口：`kind` 可以是 `chapters` / `glossary` / `summary` / `structure`，
/// 也可以带 `@orig` 后缀生成**原文版**（界面上的语言切换用它）。
///
/// 为什么不再只用四个固定命令：原文版让"类型"变成了二维（类型 × 语言），
/// 一个通用的 kind 入口比八个命令更好维护，而且缓存/覆盖语义完全一样。
#[tauri::command]
pub async fn generate_analysis(
    app: AppHandle,
    video_id: String,
    kind: String,
    force: Option<bool>,
) -> Result<serde_json::Value, String> {
    run_analysis_cmd(app, video_id, kind, force.unwrap_or(false)).await
}

/// 读已保存的分析结果（不调 API）
#[tauri::command]
pub async fn get_analysis(video_id: String, kind: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        match db::load_analysis(&paths.db, &video_id, &kind)? {
            Some((payload, model, created_at, based_on)) => {
                let value: serde_json::Value =
                    serde_json::from_str(&payload).unwrap_or(serde_json::Value::Null);
                Ok(serde_json::json!({
                    "exists": true,
                    "model": model,
                    "basedOn": based_on,
                    "createdAt": created_at,
                    "basedOn": based_on,
                    "result": value,
                }))
            }
            None => Ok(serde_json::json!({ "exists": false })),
        }
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 清掉某条内容的分析产物（全部或某一类）
#[tauri::command]
pub async fn clear_analysis(video_id: String, kind: Option<String>) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::delete_analysis(&paths.db, &video_id, kind.as_deref())?;
        Ok(true)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 有哪些分析产物已生成（前端显示"已生成"标记用）
#[tauri::command]
pub async fn analysis_status(video_id: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        let rows = db::list_analyses(&paths.db, &video_id)?;
        let map: serde_json::Map<String, serde_json::Value> = rows
            .into_iter()
            .map(|(k, t)| (k, serde_json::Value::String(t)))
            .collect();
        Ok(serde_json::Value::Object(map))
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 探测 AI 配置是否可用（发一个极小的请求验证 key/模型/base url）
#[tauri::command]
pub async fn test_ai_config() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        let cfg = settings::ai_config(&paths.db).ok_or_else(|| {
            "AI 未启用或没有填 API Key（去「设置 → AI 分析」）".to_string()
        })?;
        let t0 = std::time::Instant::now();
        // 探测请求：走**正常链路**（这样"思考档位"选的参数也会被验证到 ——
        // 服务商不认 reasoning_effort 时，这里就该报错而不是等真分析时才发现）。
        let reply = analysis::chat(
            &cfg,
            "你是测试助手。只输出 JSON。",
            "请只输出 JSON：{\"ok\":true}",
            30,
            analysis::ChatOpts::new(analysis::AnalysisKind::Chapters),
        )?;
        let ms = t0.elapsed().as_millis();
        Ok(serde_json::json!({
            "ok": true,
            "model": cfg.model,
            "baseUrl": cfg.base_url,
            "elapsedMs": ms,
            "reply": reply.chars().take(120).collect::<String>(),
        }))
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 转写完成后按设置决定是否自动生成章节。
///
/// - 开关默认关闭；AI 未启用或没配 key 时什么也不做
/// - 走后台线程 + 不阻塞：章节是"锦上添花"，不能挡住转写结果落库与界面刷新
/// - 任何失败只写日志，绝不影响录音、转写与播放
///
/// 返回值：是否真的在后台启动了（文件分析的总进度条要等它跑完才到 100%）；
/// 跑完会发 `analysis://auto { videoId, kind: "chapters", phase: "done", ok }`。
pub fn auto_chapters_after_transcribe(app: &AppHandle, video_id: &str) -> bool {
    let paths = app_paths();
    if !settings::get_bool(&paths.db, settings::KEY_AI_AUTO_CHAPTERS) {
        return false;
    }
    if settings::ai_config(&paths.db).is_none() {
        eprintln!("[analysis] 自动章节已开启，但 AI 未配置，跳过");
        return false;
    }

    let app2 = app.clone();
    let vid = video_id.to_string();
    std::thread::spawn(move || {
        let app = app2;
        emit_analysis_log(&app, "自动章节已开启：正在调用 AI 生成章节…");
        let ok = match generate_analysis_sync(&app, &vid, "chapters", false) {
            Ok(v) => {
                let n = v
                    .get("result")
                    .and_then(|r| r.as_array())
                    .map(|a| a.len())
                    .unwrap_or(0);
                emit_analysis_log(&app, &format!("自动章节生成完成（{n} 个），可在「分析」里查看"));
                true
            }
            Err(e) => {
                emit_analysis_log(&app, &format!("自动章节失败（不影响录音与转写）：{e}"));
                false
            }
        };
        let _ = app.emit(
            "analysis://auto",
            serde_json::json!({ "videoId": vid, "kind": "chapters", "phase": "done", "ok": ok }),
        );
    });
    true
}

/// 转写完成后按设置**自动翻译**（默认开启，可在设置页关掉）。
///
/// 与自动章节同款设计：
/// - 放在后端 → 录音、文件分析、视频下载三条转写入口全覆盖；
/// - 后台线程 + 只在日志里报错 → 翻译失败绝不影响转写结果与界面；
/// - 翻译结果照常落库并有缓存，重开内容不再翻第二次。
///
/// 返回值：是否真的在后台启动了（同自动章节）。
pub fn auto_translate_after_transcribe(app: &AppHandle, video_id: &str, source_kind: &str) -> bool {
    let paths = app_paths();
    if !settings::get_bool_default_true(&paths.db, settings::KEY_AUTO_TRANSLATE) {
        return false;
    }
    let vid = video_id.to_string();
    let kind = source_kind.to_string();
    let app2 = app.clone();
    std::thread::spawn(move || {
        let app = app2;
        let _ = app.emit(
            "translate://auto",
            serde_json::json!({ "videoId": vid, "phase": "start" }),
        );
        emit_analysis_log(&app, "转写完成，正在自动翻译（可在「设置 → 转写后自动翻译」关闭）…");
        let outcome = tauri::async_runtime::block_on(translate::translate_article(
            app.clone(),
            vid.clone(),
            kind,
            false,
        ));
        match outcome {
            Ok(r) => {
                emit_analysis_log(
                    &app,
                    &format!(
                        "自动翻译完成：{} 段 → {}（{:.1}s，已存库）",
                        r.count, r.target_lang, r.elapsed_sec
                    ),
                );
                let _ = app.emit(
                    "translate://auto",
                    serde_json::json!({
                        "videoId": vid, "phase": "done", "ok": true,
                        "count": r.count, "targetLang": r.target_lang,
                    }),
                );
            }
            Err(e) => {
                emit_analysis_log(&app, &format!("自动翻译失败（不影响转写结果）：{e}"));
                let _ = app.emit(
                    "translate://auto",
                    serde_json::json!({ "videoId": vid, "phase": "done", "ok": false, "error": e }),
                );
            }
        }
    });
    true
}
