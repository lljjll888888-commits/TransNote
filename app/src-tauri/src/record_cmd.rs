//! 录音与转写会话：录音开始 / 停止 / 暂停 / 继续 / 取消，本地文件转写，重新转写。
//!
//! P5：录音

use tauri::AppHandle;

use crate::applog::emit_log_pub;
use crate::media_paths::find_media_for;
use crate::refine_cmd::{freeze_refine_for_import, refine_begin, refine_done, refine_failed, resume_after_import};
use crate::{app_paths, asr, auto_chapters_after_transcribe, auto_translate_after_transcribe, models, record, refine, settings};

/// 列出录音输入设备（麦克风等）
#[tauri::command]
pub async fn record_devices(app: AppHandle) -> Result<serde_json::Value, String> {
    record::list_devices(app).await
}

/// 录音期间被"让路"暂停的精校任务（录音结束后自动继续）。
///
/// 为什么要让路（用户 2026-10-08 的 ④）：精校和录音抢同一颗 CPU/内存 ——
/// 日志里出现过 120 秒的音频跑 **74 分钟**（实时率 37×）❌。
/// 录音是"当下正在发生、错过就没了"的事，精校可以等 ✅。
static FROZEN_BY_RECORD: std::sync::Mutex<Vec<String>> = std::sync::Mutex::new(Vec::new());

/// 开始录音
#[tauri::command]
pub async fn record_start(
    app: AppHandle,
    device: Option<i32>,
    channels: Option<u32>,
) -> Result<record::RecordingState, String> {
    let st = record::start(app.clone(), device, channels, None).await?;
    // ④ 录音优先：把正在跑的精校冻结掉（复用导入那套：进度落盘、录完自动继续 ✅）
    {
        let mut slot = FROZEN_BY_RECORD.lock().unwrap_or_else(|e| e.into_inner());
        if slot.is_empty() {
            *slot = freeze_refine_for_import(&app);
            if !slot.is_empty() {
                emit_log_pub(
                    &app,
                    &format!(
                        "录音优先：已暂停 {} 个正在精校的任务（录音结束会自动继续）",
                        slot.len()
                    ),
                );
            }
        }
    }
    Ok(st)
}

/// 停止录音，返回 { sessionId, path, durationSec }
#[tauri::command]
pub async fn record_stop(app: AppHandle) -> Result<serde_json::Value, String> {
    let v = record::stop(app.clone()).await?;
    // ④ 录音结束：把因录音而暂停的精校自动接着跑（用户手动暂停的不动 ✅）
    let frozen = {
        let mut slot = FROZEN_BY_RECORD.lock().unwrap_or_else(|e| e.into_inner());
        std::mem::take(&mut *slot)
    };
    if !frozen.is_empty() {
        emit_log_pub(
            &app,
            &format!("录音结束：{} 个被暂停的精校任务自动继续", frozen.len()),
        );
    }
    resume_after_import(&app, frozen);
    Ok(v)
}

/// 暂停录音（临时暂停，不结束本次录音）
#[tauri::command]
pub async fn record_pause(app: AppHandle) -> Result<record::RecordingState, String> {
    record::pause(app).await
}

/// 继续录音（写回同一个文件）
#[tauri::command]
pub async fn record_resume(app: AppHandle) -> Result<record::RecordingState, String> {
    record::resume(app).await
}

/// 取消录音：中止并丢弃本次录制内容
#[tauri::command]
pub async fn record_cancel(app: AppHandle) -> Result<serde_json::Value, String> {
    record::cancel(app).await
}

/// 录音状态（前端每秒轮询计时）
#[tauri::command]
pub async fn record_status() -> Result<record::RecordingState, String> {
    Ok(record::status())
}

/// 把本地音频文件（录音或导入）送去转写 + 翻译。
///
/// 这是录音链路的关键入口：**复用 P2 的 whisper 与 P3 的 NLLB**，
/// 只是音频来源不同（本地文件 vs 网络下载）。
#[tauri::command]
pub async fn transcribe_local_file(app: AppHandle, session_id: String, path: String) -> Result<serde_json::Value, String> {
    transcribe_into_session(app, session_id, path).await
}

/// 把某个媒体文件转写进指定条目（录音 / 文件分析 / 重新转写共用这一条实现）。
///
/// ⚠️ 所有失败路径都必须调 `refine_failed`：界面靠精校状态机显示"正在精校/失败可重试"，
/// 而内存状态是**权威**的（页切、重开都读它）。以前只有成功路径记状态，
/// 失败时状态永远停在 `running` —— 界面一直转圈、用户也永远等不到「重新精校」按钮。
/// （2026-09 死代码扫描发现 `refine_failed` 定义了却没人调用，就是这个坑。）
pub(crate) async fn transcribe_into_session(
    app: AppHandle,
    session_id: String,
    path: String,
) -> Result<serde_json::Value, String> {
    // 精校状态机：转写=精校，界面靠它显示进度/失败重试（页切重开也能恢复）
    refine_begin(&session_id);
    match transcribe_into_session_inner(&app, &session_id, &path).await {
        Ok(v) => Ok(v),
        Err(e) => {
            // 记下失败原因（界面据此显示红字 + 「重新精校」），再原样把错误抛上去
            refine_failed(&session_id, &e);
            emit_log_pub(&app, &format!("转写失败：{e}"));
            Err(e)
        }
    }
}

/// `transcribe_into_session` 的实际实现（拆出来是为了让**所有**错误路径都能统一
/// 记进精校状态机，而不用在每个 `?`/`return Err` 前手动补一次）。
async fn transcribe_into_session_inner(
    app: &AppHandle,
    session_id: &str,
    path: &str,
) -> Result<serde_json::Value, String> {
    let p = std::path::PathBuf::from(path);
    if !p.exists() {
        return Err(format!("音频文件不存在：{path}"));
    }

    let paths = app_paths();
    let job_id = {
        asr::ensure_worker_public(app)?;
        asr::next_job_id()?
    };
    let _ = job_id;

    emit_log_pub(app, "开始转写文件（本地 whisper）…");

    // ---- 分块精校（2026-09-30）：支持"暂停 → 去上下一节课 → 回来接着跑" ----
    //
    // 为什么不再一次性 `transcribe_file_blocking`：那是一条跑完才结束的长任务，
    // 期间用户既不能暂停、也不能开新录音（课间 10 分钟就这么没了）。
    // 现在按 `refine::CHUNK_MS` 分块，每块写完就落库并更新进度；
    // 用户点暂停 → 当前块跑完即停、工作进程立刻空出来。
    // 覆盖旧稿的语义不变（restart=true 时先清空 refined 再写）。
    let (n_segs, _state, lang, lang_prob) =
        refine::refine_chunked(app.clone(), session_id.to_string(), path.to_string(), true).await?;
    let cues: Vec<models::SubtitleCue> = crate::db::load_transcript(&paths.db, session_id, "refined")?;
    let _ = n_segs;

    if cues.is_empty() {
        return Err("转写结果为空".to_string());
    }

    refine_done(session_id, cues.len() as u64);
    // 记下语言识别置信度：分析页要靠它判断"能不能认定源语言 == 目标语言"
    // （低于 15% 就不认定，从而照常提供"原文版"）。存 schema_meta，不动表结构。
    if let Some(p) = lang_prob {
        let _ = settings::set(
            &paths.db,
            &format!("langprob:{session_id}"),
            &format!("{p:.4}"),
        );
    }
    crate::db::upsert_videometa(
        &paths.db,
        session_id,
        &crate::db::MetaUpdate {
            has_transcript: true,
            transcript_lang: lang.clone(),
            transcript_segs: cues.len(),
            asr_engine: Some("faster-whisper large-v3-turbo (int8)".to_string()),
            ..Default::default()
        },
    )?;

    emit_log_pub(
        app,
        &format!("录音转写完成：{} 段，语种 {}", cues.len(), lang.clone().unwrap_or_default()),
    );

    // 「转写后自动生成章节」：放在**后端**而不是前端。
    //
    // 原因：转写有多条入口（录音链路 / 视频链路），把开关判断放在前端的某个
    // 回调里会只在其中一条路径生效 —— 这个开关最初就是这么"点了没用"的。
    // 放在这里所有入口都覆盖，而且失败只记日志，不影响录音与转写。
    let chapters = auto_chapters_after_transcribe(app, session_id);
    // 同理：转写后自动翻译也放在后端，覆盖所有转写入口
    let translate = auto_translate_after_transcribe(app, session_id, "transcript");

    Ok(serde_json::json!({
        "sessionId": session_id,
        "segments": cues.len(),
        "language": lang,
        // 后台还要跑哪些（文件分析的总进度条据此决定"什么时候才算 100%"）：
        // 各自完成时分别发 `translate://auto` / `analysis://auto` 的 phase=done
        "followUps": { "translate": translate, "chapters": chapters },
    }))
}

/// 「重新转写」：对已有条目再跑一次本地转写（用户报的漏洞：转写失败后无法恢复）。
///
/// 行为约定（已与用户确认）：
/// - **复用已有音频**：不重新录音，直接读该条目目录里的 wav / 导入的音视频；
/// - **覆盖旧结果**：`save_transcript` 会先删掉同来源旧行再写新行，
///   所以旧译文也随之失效（不会出现"新原文配旧译文"）；
/// - 找不到媒体文件时明确报错，不做任何破坏性操作。
#[tauri::command]
pub async fn retranscribe_content(app: AppHandle, video_id: String) -> Result<serde_json::Value, String> {
    let media = find_media_for(&video_id).ok_or_else(|| {
        "找不到这个条目对应的音频/视频文件（可能被移动或删除了），无法重新转写".to_string()
    })?;
    emit_log_pub(
        &app,
        &format!("重新转写：{}", media.file_name().and_then(|s| s.to_str()).unwrap_or("音频")),
    );
    transcribe_into_session(app, video_id, media.to_string_lossy().to_string()).await
}
