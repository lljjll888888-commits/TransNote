//! 精校控制：精校状态机、暂停 / 继续、导入音频时的冻结 / 恢复、实时稿保存、精校重试。
//!
//! 精校的暂停 / 继续（用户 2026-09-30 的 ③）
//!
//! 导入音频 ↔ 精校的资源协调（2026-10-03 用户 bug②）
//!
//! 背景：转写与精校**共用同一个工作进程**，导入音频时精校拿不到算力 → 表现为"冻住"，
//! 而以前什么都不写、界面也不显示，用户根本不知道那些任务还在不在跑。
//! 现在：导入开始 → 明确冻结（写状态 + 说明，界面显示「因导入音频已冻结」+ 按钮）；
//!      导入结束（**成功或失败都**）→ 释放；只自动恢复"还冻着"的那些，
//!      用户在导入期间手动暂停/继续过的一律尊重用户的选择。
//!
//! 实时字幕就地化 + 精校（用户 2026-09 要求）
//!
//! 背景（原实现的问题）：
//!   * 实时字幕只活在内存里（前端 LiveSubs），停止录音即丢，从不落库；
//!   * 录音结束后前端直接跑 turbo 整段转写，落 source='refined' —— 全项目**没有**
//!     任何地方写 'realtime'，所以"缓存版 → 精校版"这条链其实不存在；
//!   * 界面徽标里的"（缓存）"实际含义是"本次从库里读、没有重新转写"，
//!     会被误读成"还没精校"。
//!
//! 现在的分工：
//!   realtime = 录音过程中实时字幕产出的稿子（小模型，快但糙）——录音结束时落库一次
//!   refined  = turbo 整段转写（精校）—— 落库后按既有规则**整体覆盖** realtime
//!   两者在 transcript_segments 里按 source 区分，load_transcript 永远优先 refined，
//!   所以不存在"半缓存半精校"的混排。

use std::sync::OnceLock;

use tauri::{AppHandle, Emitter};

use crate::applog::emit_log_pub;
use crate::media_paths::find_media_for;
use crate::record_cmd::transcribe_into_session;
use crate::{app_paths, auto_translate_after_transcribe, db, models, record, refine};

/// 暂停精校。
///
/// 2026-10-03 按用户要求重写（原实现有三个问题）：
///   * **点完没反应**：原来只置了一个进程内标志，什么状态都不写、也不告诉界面；
///   * **精校已完成还能点**：没有"已完成"判断，点了就只是默默置标志；
///   * **没有活任务时假装暂停**：App 重启后库里可能残留 `running`，点暂停毫无效果。
///
/// 现在的行为（按状态机）：
///   `done`                → 直接返回"精校已完成"，不启动任何任务、不改状态；
///   `paused`              → 幂等返回（重复点击不会重复触发）；
///   有活任务              → 置暂停标志 + **立刻写 `pausing`**（界面 1 秒内显示「正在暂停…」），
///                          并挂一个看门狗：30 秒还没停住就写 `failed` + 原因；
///   没有活任务            → 直接判定为 `paused`（可继续），并明确告诉用户"没有任务在跑"。
#[tauri::command]
pub async fn pause_refine(app: AppHandle, video_id: String) -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let (done_ms, state, _note, _at) =
        db::refine_progress_full(&paths.db, &video_id).unwrap_or((0, String::new(), String::new(), String::new()));

    // 决策逻辑在 refine::pause_action（纯函数，有单测）：已完成→明确拒绝、已暂停→幂等、
    // 有活任务→pausing、没活任务→直接判为可继续的 paused。
    match refine::pause_action(&state, refine::is_live(&video_id)) {
        refine::PauseAction::RefuseDone => {
            emit_log_pub(&app, "这条内容的精校已经完成了，不需要暂停");
            return Ok(serde_json::json!({
                "ok": false, "state": state, "doneMs": done_ms,
                "reason": "精校已完成"
            }));
        }
        refine::PauseAction::AlreadyPaused => {
            return Ok(serde_json::json!({
                "ok": true, "state": state, "doneMs": done_ms, "alreadyPaused": true
            }));
        }
        _ => {}
    }

    if refine::is_live(&video_id) {
        refine::request_pause();
        db::set_refine_state(&paths.db, &video_id, db::REFINE_PAUSING, "正在暂停：当前这一块跑完就停")
            .map_err(|e| format!("写暂停状态失败：{e}"))?;
        emit_log_pub(
            &app,
            &format!(
                "正在暂停精校：当前这一块跑完就停（已处理 {:.1} 分钟，进度会存下来）",
                done_ms as f64 / 60_000.0
            ),
        );
        // 看门狗：界面不能永远停在「正在暂停…」——超时就明确报失败 + 原因
        {
            let db_path = paths.db.clone();
            let vid = video_id.clone();
            let app2 = app.clone();
            std::thread::spawn(move || {
                std::thread::sleep(std::time::Duration::from_secs(30));
                if let Ok((_, st, _, _)) = db::refine_progress_full(&db_path, &vid) {
                    if st == db::REFINE_PAUSING {
                        let msg = "暂停超时：当前这一块超过 30 秒还没停住（可能卡在模型推理上）。进度已存，可点「重新精校」或稍后再试。";
                        let _ = db::set_refine_state(&db_path, &vid, db::REFINE_FAILED, msg);
                        emit_log_pub(&app2, msg);
                        let _ = app2.emit("refine://progress", serde_json::json!({
                            "videoId": vid, "state": db::REFINE_FAILED, "note": msg
                        }));
                    }
                }
            });
        }
        return Ok(serde_json::json!({
            "ok": true, "state": db::REFINE_PAUSING, "doneMs": done_ms, "pausing": true
        }));
    }

    // 没有活任务：库里可能残留 running（App 被杀过）。直接判定为"已暂停、可继续"，
    // 并说清原因 —— 绝不能像以前那样"点了没反应"。
    db::set_refine_state(
        &paths.db,
        &video_id,
        db::REFINE_PAUSED,
        "已暂停（当时没有任务在跑；进度已存，点「继续」从断点接着跑）",
    )
    .map_err(|e| format!("写暂停状态失败：{e}"))?;
    emit_log_pub(
        &app,
        "这个内容当前没有任务在跑（可能程序重启过）；已标记为「已暂停」，点「继续」可从断点接着跑",
    );
    Ok(serde_json::json!({
        "ok": true, "state": db::REFINE_PAUSED, "doneMs": done_ms, "stale": true
    }))
}

/// 继续精校：从库里记着的进度接着跑（已完成的段不重复处理）。
#[tauri::command]
pub async fn resume_refine(app: AppHandle, video_id: String) -> Result<serde_json::Value, String> {
    spawn_resume_refine(app, video_id)
}

/// 「继续/恢复精校」的实际实现（IPC 与"导入结束自动恢复"共用这一条链路）。
///
/// 抽出来是为了两处调用行为必须完全一致：用户点「继续」，和导入结束后自动恢复，
/// 都要走同一套状态写入 + 同一套错误处理（否则又会出现"某条路径没写状态"的漏）。
fn spawn_resume_refine(app: AppHandle, video_id: String) -> Result<serde_json::Value, String> {
    let media = find_media_for(&video_id).ok_or_else(|| {
        "找不到这个条目对应的音频/视频文件（可能被移动或删除了），无法继续精校".to_string()
    })?;
    let paths = app_paths();
    let (done_ms, state) = db::refine_progress(&paths.db, &video_id).unwrap_or((0, String::new()));
    emit_log_pub(
        &app,
        &format!(
            "继续精校：从 {:.1} 分钟处接着跑（状态 {state}）",
            done_ms as f64 / 60_000.0
        ),
    );
    refine_begin(&video_id);
    db::set_refine_state(&paths.db, &video_id, db::REFINE_RESUMING, "继续中：正在起任务")
        .map_err(|e| format!("写继续状态失败：{e}"))?;
    let app2 = app.clone();
    let vid = video_id.clone();
    let media_path = media.to_string_lossy().to_string();
    // 后台跑，命令立刻返回，界面不会卡住
    std::thread::spawn(move || {
        let rt = tauri::async_runtime::handle();
        let _ = rt.block_on(async move {
            match refine::refine_chunked(app2.clone(), vid.clone(), media_path, false).await {
                Ok((n, state, _lang, _prob)) => {
                    if state == db::REFINE_PAUSED {
                        emit_log_pub(&app2, &format!("精校已暂停（{n} 段已存）"));
                    } else {
                        refine_done(&vid, n);
                        emit_log_pub(&app2, &format!("精校完成：{n} 段"));
                        auto_translate_after_transcribe(&app2, &vid, "transcript");
                    }
                }
                Err(e) => {
                    // 内存槽给"本轮错误原因"，数据库给"界面状态"（两者都要，界面才既能显示
                    // 失败原因、又不会在完成后残留暂停按钮）
                    refine_failed(&vid, &e);
                    refine::mark_failed(&vid, &e);
                    emit_log_pub(&app2, &format!("继续精校失败：{e}"));
                }
            }
        });
    });
    Ok(serde_json::json!({ "resumed": true, "doneMs": done_ms }))
}

/// 导入开始：冻结正在跑的精校，返回被冻结的 video_id（**只返回真正冻着的**，
/// 因为用户可能在导入期间自己改过状态）。
pub(crate) fn freeze_refine_for_import(app: &AppHandle) -> Vec<String> {
    let paths = app_paths();
    match db::freeze_running_refines(&paths.db, "因导入音频已冻结（导入结束会自动继续，也可点「继续精校」）") {
        Ok(ids) => {
            if !ids.is_empty() {
                emit_log_pub(
                    app,
                    &format!(
                        "导入音频要占用转写进程：已冻结 {} 个正在精校的任务（可在内容页点「继续精校」）",
                        ids.len()
                    ),
                );
                for id in &ids {
                    let _ = app.emit(
                        "refine://progress",
                        serde_json::json!({ "videoId": id, "state": db::REFINE_FROZEN_IMPORT,
                                            "note": "因导入音频已冻结" }),
                    );
                }
            }
            ids
        }
        Err(e) => {
            eprintln!("[refine] 冻结正在精校的任务失败：{e}");
            Vec::new()
        }
    }
}

/// 导入结束：把**仍然冻结**的任务自动接着跑起来（用户手动暂停的不动）。
pub(crate) fn resume_after_import(app: &AppHandle, frozen: Vec<String>) {
    if frozen.is_empty() {
        return;
    }
    let paths = app_paths();
    let still = db::take_still_frozen(&paths.db).unwrap_or_default();
    if still.is_empty() {
        emit_log_pub(app, "导入结束：被冻结的精校任务已被手动处理过，保持用户的选择");
        return;
    }
    emit_log_pub(
        app,
        &format!("导入结束：{} 个被冻结的精校任务自动继续", still.len()),
    );
    for vid in still {
        if let Err(e) = spawn_resume_refine(app.clone(), vid.clone()) {
            eprintln!("[refine] 导入后自动继续 {vid} 失败：{e}");
            let _ = db::set_refine_state(
                &paths.db,
                &vid,
                db::REFINE_FAILED,
                &format!("导入结束后自动继续失败：{e}"),
            );
        }
    }
}

/// 精校作业的进度状态（内存里只保留最近一次；界面刷新后靠数据库推导兜底）
#[derive(Debug, Clone, Default, serde::Serialize)]
struct RefineState {
    video_id: String,
    /// idle | running | done | failed
    phase: String,
    error: String,
    started_at: String,
    finished_at: String,
    segments: u64,
}

static REFINE: OnceLock<std::sync::Mutex<RefineState>> = OnceLock::new();

fn refine_slot() -> &'static std::sync::Mutex<RefineState> {
    REFINE.get_or_init(|| std::sync::Mutex::new(RefineState::default()))
}

/// 精校开始（录音结束触发，或用户点「重新精校」）
pub(crate) fn refine_begin(video_id: &str) {
    if let Ok(mut s) = refine_slot().lock() {
        *s = RefineState {
            video_id: video_id.to_string(),
            phase: "running".into(),
            error: String::new(),
            started_at: record::chrono_like_now(),
            finished_at: String::new(),
            segments: 0,
        };
    }
}

pub(crate) fn refine_done(video_id: &str, segments: u64) {
    if let Ok(mut s) = refine_slot().lock() {
        if s.video_id == video_id {
            s.phase = "done".into();
            s.segments = segments;
            s.finished_at = record::chrono_like_now();
        }
    }
}

pub(crate) fn refine_failed(video_id: &str, err: &str) {
    if let Ok(mut s) = refine_slot().lock() {
        if s.video_id == video_id {
            s.phase = "failed".into();
            s.error = err.to_string();
            s.finished_at = record::chrono_like_now();
        }
    }
}

/// 精校状态（界面用它渲染进度条 / 「重新精校」按钮，并且**页切/重开都能恢复**）
///
/// 运行中的状态来自内存；否则从数据库推导：
///   * 有 refined  → done（已精校）
///   * 只有 realtime → idle（未精校，界面保持「缓存」）
///   * 都没有 → none
#[tauri::command]
pub async fn refine_status(video_id: String) -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let sources = db::transcript_sources(&paths.db, &video_id).unwrap_or_default();
    let has_refined = sources.iter().any(|(s, _)| s == "refined");
    let realtime: i64 = sources
        .iter()
        .filter(|(s, _)| s == "realtime")
        .map(|(_, n)| *n)
        .sum();
    let refined: i64 = sources
        .iter()
        .filter(|(s, _)| s == "refined")
        .map(|(_, n)| *n)
        .sum();

    let mut v = serde_json::json!({
        "videoId": video_id,
        "phase": if has_refined { "done" } else if realtime > 0 { "idle" } else { "none" },
        "error": "",
        "segments": refined.max(realtime),
        "hasRefined": has_refined,
        "realtimeSegs": realtime,
    });
    // ---- 精校状态：**以数据库里的状态机为唯一权威**（2026-10-03 修 bug ③）----
    //
    // 原来这里先按库推导、再让内存槽覆盖，结果两种错：
    //   · 内存槽说 running（那轮其实已经结束/由别的路径触发），**完成之后界面还挂着「暂停」**；
    //   · 进程重启后库里残留 running，界面显示「精校中」却没有任务。
    // 现在：库里的状态说了算；`running` 只有在**本进程真有活任务**时才叫 running，
    // 否则一律当作"可继续的已暂停"，并顺手把库改对（下次进来也一致）。
    let vid = v["videoId"].as_str().unwrap_or("").to_string();
    if let Ok((done_ms, state, note, updated_at)) = db::refine_progress_full(&paths.db, &vid) {
        let total_ms = db::get_videometa(&paths.db, &vid)
            .ok()
            .flatten()
            .and_then(|r| r.duration_sec)
            .map(|s| (s * 1000.0) as i64)
            .unwrap_or(0);
        let live = refine::is_live(&vid);
        // 状态 → 界面 phase 由纯函数决定（refine::ui_phase，有单测覆盖整张真值表）
        let phase: &str = refine::ui_phase(&state, live, has_refined, realtime);
        // 库里残留的 running/pausing（进程被杀、上一轮结束没写 done）顺手改对，
        // 免得下次进来又显示"精校中"却没人跑。
        let st_fix: Option<&str> = if (state == db::REFINE_RUNNING || state == db::REFINE_PAUSING) && !live {
            Some(db::REFINE_PAUSED)
        } else {
            None
        };
        if let Some(fixed) = st_fix {
            let _ = db::set_refine_state(&paths.db, &vid, fixed, "程序上次被中断或已结束，已改为可继续");
        }
        v["doneMs"] = serde_json::json!(done_ms);
        v["totalMs"] = serde_json::json!(total_ms);
        v["refineState"] = serde_json::json!(state);
        v["note"] = serde_json::json!(note);
        v["updatedAt"] = serde_json::json!(updated_at);
        v["live"] = serde_json::json!(live);
        if !phase.is_empty() {
            v["phase"] = serde_json::json!(phase);
        }
    }
    if let Ok(s) = refine_slot().lock() {
        // 内存槽只提供**本轮的错误原因**；⚠️ 不再用它把 done 覆盖成 running
        // （那正是"精校完成后还显示暂停按钮"的根因）。
        if s.video_id == vid && s.phase == "failed" && v["phase"] != serde_json::json!("done") {
            v["phase"] = serde_json::json!("failed");
            v["error"] = serde_json::json!(s.error);
            v["startedAt"] = serde_json::json!(s.started_at);
        }
    }
    Ok(v)
}

/// 落一版实时稿（录音结束时调用一次，用户选择"只在结束时写"）
///
/// 只在**还没有精校稿**时写入：
///   * 已经有 refined → 直接返回（避免同一份内容两份文本，用户明确要求不允许并存）；
///   * 空稿（一句都没识别出来）→ 不写，免得产生空记录。
#[tauri::command]
pub async fn save_live_transcript(
    video_id: String,
    segments: Vec<serde_json::Value>,
) -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let sources = db::transcript_sources(&paths.db, &video_id).unwrap_or_default();
    if sources.iter().any(|(s, _)| s == "refined") {
        return Ok(serde_json::json!({ "saved": false, "reason": "已有精校稿，实时稿不再写入",
                                      "segments": 0 }));
    }
    let mut cues: Vec<models::SubtitleCue> = Vec::new();
    for (i, seg) in segments.iter().enumerate() {
        let text = seg.get("text").and_then(|v| v.as_str()).unwrap_or("").trim();
        if text.is_empty() {
            continue;
        }
        let start = seg.get("start_ms").and_then(|v| v.as_u64()).unwrap_or(0);
        // 结束时间：优先用下一段的起点，否则按每字 0.35 秒估一个
        let end = seg
            .get("end_ms")
            .and_then(|v| v.as_u64())
            .unwrap_or_else(|| start + ((text.chars().count() as u64) * 350).max(800));
        cues.push(models::SubtitleCue {
            index: i,
            start_ms: start,
            end_ms: end,
            text: text.to_string(),
        });
    }
    if cues.is_empty() {
        return Ok(serde_json::json!({ "saved": false, "reason": "实时稿为空", "segments": 0 }));
    }
    let n = cues.len();
    db::save_transcript(&paths.db, &video_id, "realtime", &cues)?;
    // 让内容库/徽标立刻看到"已有转写稿"
    db::mark_transcript_present(&paths.db, &video_id, n)?;
    eprintln!("[refine] 已落库实时稿 {n} 段（source=realtime，等 turbo 精校覆盖）");
    Ok(serde_json::json!({ "saved": true, "segments": n }))
}

/// 重新精校：找不到精校稿或精校失败时，用户手动再跑一次 turbo 整段转写
#[tauri::command]
pub async fn refine_retry(app: AppHandle, video_id: String) -> Result<serde_json::Value, String> {
    let media = find_media_for(&video_id).ok_or_else(|| {
        "找不到这条内容对应的音频/视频文件（可能被移动或删除了），无法精校".to_string()
    })?;
    let handle = app.clone();
    let vid = video_id.clone();
    // 后台跑，不阻塞界面（用户要求：精校期间不得阻塞查看字幕/切页/看分析）
    tauri::async_runtime::spawn(async move {
        if let Err(e) = transcribe_into_session(
            handle.clone(),
            vid.clone(),
            media.to_string_lossy().to_string(),
        )
        .await
        {
            emit_log_pub(&handle, &format!("重新精校失败：{e}"));
        }
    });
    Ok(serde_json::json!({ "started": true, "videoId": video_id }))
}
