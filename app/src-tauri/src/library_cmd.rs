//! 内容库命令：字幕 / 转写入口、播放器、文件夹与重命名、标记、历史列表。
//!
//! P4：播放器
//!
//! 文件夹与重命名（P5+）
//!
//! 「没听懂」标记（v9，用户 2026-09 要求：自己标记不懂的地方，再让 AI 归纳）

use tauri::AppHandle;

use crate::media_paths::all_media_roots;
use crate::models::{ExtractResult, HistoryRow};
use crate::{app_paths, chat, db, download, transcribe, translate};

#[tauri::command]
pub async fn extract_subtitles(app: AppHandle, url: String) -> Result<ExtractResult, String> {
    download::extract(&app, &url).await
}

/// P2 主入口：粘贴链接 → 字幕优先 + whisper 兜底（并行）。
///
/// 返回初始快照（可能只含字幕，转写在后台继续）；
/// 后续通过 `transcribe://captions` / `transcribe://transcript` 事件推送。
#[tauri::command]
pub async fn smart_transcribe(app: AppHandle, url: String) -> Result<transcribe::StartResult, String> {
    transcribe::start(app, url).await
}

/// 打开历史内容：**只读缓存，绝不重新处理**。
#[tauri::command]
pub async fn open_cached(video_id: String) -> Result<transcribe::StartResult, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let (state, captions, transcript) = download::load_cached_all(&video_id)?;
        if !state.exists {
            return Err(format!("没有找到 {video_id} 的本地记录"));
        }
        let paths = app_paths();
        db::bump_updated_at(&paths.db, &video_id).ok();

        let actions = vec![
            format!("平台字幕：{} 条（缓存）", captions.len()),
            format!("本地转写：{} 段（缓存）", transcript.len()),
        ];

        let has_refined = db::transcript_sources(&paths.db, &video_id)
            .map(|v| v.iter().any(|(s, _)| s == "refined"))
            .unwrap_or(false);
        Ok(transcribe::StartResult {
            caption_translations: transcribe::load_translations_pub(&video_id, "caption"),
            transcript_translations: transcribe::load_translations_pub(&video_id, "transcript"),
            webpage_url: db::get_webpage_url(&paths.db, &video_id).unwrap_or_default(),
            video_id,
            title: state.title,
            duration_sec: state.duration_sec,
            caption_lang: None,
            caption_kind: None,
            captions,
            caption_from_cache: state.has_caption,
            transcript_lang: state.transcript_lang,
            transcript,
            transcript_from_cache: state.has_transcript,
            transcript_done: state.has_transcript,
            // 「精校版」是否存在：界面用它决定徽标显示（缓存）还是（精校）、
            // 以及生成分析前要不要弹"基于未精校文本"的确认框（用户 2026-09 要求）。
            transcript_refined: has_refined,
            actions,
        })
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// P3：翻译某个内容的字幕或转写为中文。
#[tauri::command]
pub async fn translate_article(
    app: AppHandle,
    video_id: String,
    source_kind: String,
    force: Option<bool>,
) -> Result<translate::TranslateResult, String> {
    translate::translate_article(app, video_id, source_kind, force.unwrap_or(false)).await
}

/// P3：翻译状态（前端决定按钮是否可用）
#[tauri::command]
pub async fn translation_status(video_id: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || translate::translation_status(&video_id))
        .await
        .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 查询某个内容是否已经下载了可播放的视频。**不发网络请求。**
#[tauri::command]
pub async fn video_status(video_id: String) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let found = download::find_existing_media(&video_id, true);
        match found {
            Some(p) => {
                let size = std::fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
                Ok(serde_json::json!({
                    "available": true,
                    "path": p.to_string_lossy(),
                    "sizeBytes": size,
                }))
            }
            None => Ok(serde_json::json!({ "available": false })),
        }
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 下载视频用于播放（封顶 720p）。已下载则直接复用。
#[tauri::command]
pub async fn fetch_video(app: AppHandle, video_id: String, url: String) -> Result<serde_json::Value, String> {
    // video_id 目前只用于日志；真正定位靠 url 解析
    let _ = &video_id;
    let dl = download::download_video(&app, &url).await?;
    let size = std::fs::metadata(&dl.audio_path).map(|m| m.len()).unwrap_or(0);
    Ok(serde_json::json!({
        "path": dl.audio_path,
        "sizeBytes": size,
        "title": dl.title,
        "durationSec": dl.duration_sec,
    }))
}

/// 删除某个内容的已下载视频（释放空间）
#[tauri::command]
pub async fn delete_video(video_id: String) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        let dir = paths.media.join(&video_id);
        if !dir.is_dir() {
            return Ok(false);
        }
        let mut removed = false;
        if let Ok(rd) = std::fs::read_dir(&dir) {
            for e in rd.filter_map(|e| e.ok()) {
                let p = e.path();
                let is_video = p
                    .file_name()
                    .and_then(|n| n.to_str())
                    .map(|n| n.starts_with("video."))
                    .unwrap_or(false);
                if is_video {
                    let _ = std::fs::remove_file(&p);
                    removed = true;
                }
            }
        }
        Ok(removed)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 删除某个内容的全部本地文件与数据库记录
#[tauri::command]
pub async fn delete_content(video_id: String) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        // 录音可能落在自定义目录，所以两个根都查一遍
        for root in all_media_roots() {
            let dir = root.join(&video_id);
            if dir.is_dir() {
                std::fs::remove_dir_all(&dir)
                    .map_err(|e| format!("删除媒体目录失败 {}：{e}", dir.display()))?;
            }
        }
        let sub = paths.subtitles.join(&video_id);
        if sub.is_dir() {
            let _ = std::fs::remove_dir_all(&sub);
        }
        // 录音 AI 对话（对话记录 + 上传文件）级联删除 —— 用户要求：
        // 只在删录音时一并删除，且已经走过既有确认流程。
        let _ = chat::delete_all(&video_id);

        // 数据库记录（外键级联会清掉 caption_cues / transcript_segments）
        db::delete_content(&paths.db, &video_id)?;
        Ok(true)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

#[tauri::command]
pub async fn list_folders() -> Result<Vec<db::Folder>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::list_folders(&paths.db)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

#[tauri::command]
pub async fn create_folder(name: String) -> Result<db::Folder, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::create_folder(&paths.db, &name)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

#[tauri::command]
pub async fn rename_folder(id: i64, name: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::rename_folder(&paths.db, id, &name)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 删除文件夹。
///
/// `with_contents = false`：只解散文件夹，里面的内容移出到「未归类」（不丢数据）。
/// `with_contents = true` ：**连文件夹内的全部内容一起永久删除** ——
///   每个内容的媒体目录（录音/下载的视频）、字幕目录、数据库记录（含转写与译文，
///   由外键级联清理）都会删掉，最后删文件夹行。
///
/// ⚠️ 这是一次性、不可撤销的操作。前端必须走三级确认后才可调用
///    （见 `src/ConfirmDialog.tsx` 的 `tripleSpec`）。
#[tauri::command]
pub async fn delete_folder(id: i64, with_contents: Option<bool>) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        let with_contents = with_contents.unwrap_or(false);

        let mut removed = 0usize;

        if with_contents {
            let ids = db::list_folder_items(&paths.db, id)?;
            for vid in &ids {
                // 磁盘：媒体目录（录音 wav / 下载的音视频）—— 两个根都查
                for root in all_media_roots() {
                    let dir = root.join(vid);
                    if dir.is_dir() {
                        std::fs::remove_dir_all(&dir)
                            .map_err(|e| format!("删除媒体目录失败 {}：{e}", dir.display()))?;
                    }
                }
                // 磁盘：平台字幕缓存
                let sub = paths.subtitles.join(vid);
                if sub.is_dir() {
                    let _ = std::fs::remove_dir_all(&sub);
                }
                // 数据库：记录 + 级联清掉 caption_cues / transcript_segments
                db::delete_content(&paths.db, vid)?;
                removed += 1;
            }
        }

        db::delete_folder(&paths.db, id)?;

        Ok(serde_json::json!({
            "removedItems": removed,
            "withContents": with_contents,
        }))
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 把内容移入/移出文件夹（folderId 传 null 表示移出）
#[tauri::command]
pub async fn move_to_folder(video_id: String, folder_id: Option<i64>) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::set_folder(&paths.db, &video_id, folder_id)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 重命名内容（只改显示名称；video_id 是主键与目录名，不动）
#[tauri::command]
pub async fn rename_content(video_id: String, title: String) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::rename_content(&paths.db, &video_id, &title)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 列出某个内容的全部标记（前端渲染高亮与「只看标记」用）
#[tauri::command]
pub async fn list_marks(video_id: String) -> Result<Vec<db::Mark>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::list_marks(&paths.db, &video_id)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 标记 / 取消标记一段。返回**当前是否已标记**，前端不用自己猜状态。
#[tauri::command]
pub async fn set_mark(
    video_id: String,
    seg_index: i64,
    source: String,
    marked: bool,
) -> Result<bool, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::set_mark(&paths.db, &video_id, seg_index, &source, marked)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 清空某个内容的全部标记（返回清掉的条数）
#[tauri::command]
pub async fn clear_marks(video_id: String) -> Result<usize, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::clear_marks(&paths.db, &video_id)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

#[tauri::command]
pub async fn load_subtitles(app: AppHandle, video_id: String) -> Result<ExtractResult, String> {
    tauri::async_runtime::spawn_blocking(move || download::load_cached(&app, &video_id))
        .await
        .map_err(|e| format!("任务执行失败：{e}"))?
}

#[tauri::command]
pub async fn list_history() -> Result<Vec<HistoryRow>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        db::list_history(&paths.db, 200)
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}
