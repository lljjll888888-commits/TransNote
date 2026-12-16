//! 文件分析导入：把本机的音频 / 视频复制进项目再处理。
//!
//! 「文件分析」：把本机的音频/视频**移动**进项目再处理
//!
//! 用户 2026-09 指定：
//!   * 文件放到 `<项目根>\媒体库\<条目>\原文件名`
//!   * **移动**而不是复制（原位置不再保留），但必须有安全规则：
//!     同盘 rename；跨盘 复制 → 校验大小 → 才删原文件；任何一步失败都保留原文件。
//!   * 命名沿用录音规则，只把前缀「录音」换成「文件分析」。

use tauri::{AppHandle, Manager};

use crate::applog::emit_log_pub;
use crate::media_paths::import_root;
use crate::refine_cmd::{freeze_refine_for_import, resume_after_import};
use crate::{app_paths};

#[cfg(test)]
mod import_copy_tests {
    use super::*;

    /// 导入音频必须是**复制**，原文件一个字节都不能动。
    ///
    /// 为什么值得测（用户 2026-09-30 的决定）：老实现同盘走 `fs::rename`，
    /// 原文件当场消失；用户实际用了一个月，出过一次意外就再也找不回原始音频。
    /// 这条测试就是那条承诺的守门员：复制完，**原文件必须还在**、内容一致。
    #[test]
    fn copy_leaves_the_original_alone() {
        let dir = std::env::temp_dir().join(format!("tn-copy-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let src = dir.join("原文件.mp3");
        let body = b"fake-audio-bytes".to_vec();
        std::fs::write(&src, &body).unwrap();

        let dst = dir.join("库").join("条目").join("原文件.mp3");
        copy_file_safely(&src, &dst).expect("复制应当成功");

        assert!(src.is_file(), "原文件必须还在（方案 B 的全部意义）");
        assert_eq!(std::fs::read(&src).unwrap(), body, "原文件内容不许被改");
        assert_eq!(std::fs::read(&dst).unwrap(), body, "副本内容要一致");

        // 原文件不存在 → 报错，而且不能留下半个目标文件
        let missing = dir.join("没有这个文件.mp3");
        let dst2 = dir.join("库2").join("x.mp3");
        assert!(copy_file_safely(&missing, &dst2).is_err());
        assert!(!dst2.exists(), "失败时不该留下半成品");

        let _ = std::fs::remove_dir_all(&dir);
    }
}

/// 文件分析支持的扩展名（PyAV/FFmpeg 能解的常见容器）。
/// 真遇到解不开的（DRM、损坏、纯 MIDI），转写时会自动内部转码兜底一次。
pub const IMPORT_EXTS: [&str; 20] = [
    "mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "wma", "aiff", "aif", "amr", "3gp", "caf",
    "mp4", "mov", "mkv", "webm", "avi", "m4v", "ts",
];

/// 看一眼用户选/拖进来的文件（**不移动、不改动任何东西**）。
///
/// 用途：文件分析页在"选定后、开始解析前"要显示 文件名/大小，
/// 并对不认识的扩展名当场给出提示 —— 用户明确要求"选定后不自动开始"，
/// 所以这一步必须是只读的。
#[tauri::command]
pub async fn probe_local_file(path: String) -> Result<serde_json::Value, String> {
    let p = std::path::PathBuf::from(path.trim());
    if !p.is_file() {
        return Err("文件不存在（或被移走了）".to_string());
    }
    let ext = p
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    if !IMPORT_EXTS.contains(&ext.as_str()) {
        return Err(format!(
            "暂不认识这种格式：.{}（支持：{}）",
            if ext.is_empty() { "无扩展名" } else { &ext },
            IMPORT_EXTS.join(" / ")
        ));
    }
    let meta = std::fs::metadata(&p).map_err(|e| format!("读不到文件信息：{e}"))?;
    Ok(serde_json::json!({
        "path": p.to_string_lossy(),
        "name": p.file_name().and_then(|s| s.to_str()).unwrap_or("?"),
        "sizeBytes": meta.len(),
        "ext": ext,
    }))
}

/// 选**多个**文件（录音 AI 对话的上传用；不限定类型 —— 解析不了会在上传时明确报原因）
#[tauri::command]
pub async fn pick_files(app: AppHandle, title: String) -> Result<Vec<String>, String> {
    use tauri_plugin_dialog::DialogExt;

    let (tx, rx) = std::sync::mpsc::channel::<Vec<String>>();
    app.dialog()
        .file()
        .set_title(if title.trim().is_empty() {
            "选择文件".to_string()
        } else {
            title
        })
        .pick_files(move |picked| {
            let list = picked
                .map(|v| v.into_iter().map(|p| p.to_string()).collect())
                .unwrap_or_default();
            let _ = tx.send(list);
        });

    match rx.recv_timeout(std::time::Duration::from_secs(600)) {
        Ok(list) => Ok(list),
        Err(_) => Err("选择文件超时".to_string()),
    }
}

/// 选一个文件（文件分析页的「选择文件」）
#[tauri::command]
pub async fn pick_file(app: AppHandle, title: String) -> Result<String, String> {
    use tauri_plugin_dialog::DialogExt;

    let (tx, rx) = std::sync::mpsc::channel::<Option<String>>();
    app.dialog()
        .file()
        .set_title(if title.trim().is_empty() {
            "选择音频或视频文件".to_string()
        } else {
            title
        })
        .add_filter("音频 / 视频", &IMPORT_EXTS)
        .add_filter("全部文件", &["*"])
        .pick_file(move |picked| {
            let s = picked.map(|p| p.to_string()).unwrap_or_default();
            let _ = tx.send(Some(s));
        });

    match rx.recv_timeout(std::time::Duration::from_secs(600)) {
        Ok(Some(s)) => Ok(s),
        Ok(None) => Ok(String::new()),
        Err(_) => Err("选择文件超时".to_string()),
    }
}

/// 把原文件**复制**到目标目录（复制 → 校验大小；**绝不删除原文件**）。
///
/// 为什么不再"移动"（用户 2026-09-30 的决定，方案 B）：
/// 老实现同盘走 `fs::rename`（原文件立刻消失）、跨盘走"复制+校验+删原文件"。
/// 用户实际用了一个月发现：一旦中途出意外（导入中断、之后又删了 App 里的条目），
/// 原文件已经不在原位置了，**找不回来**。现在改成只复制、原文件原地保留，
/// 由用户自己决定什么时候删。代价是同一份音频占两份空间（98MB 的课 → 196MB），
/// 换来的是"App 里那份没了，你的原始文件还在"。
///
/// 任何失败都保证**原文件仍在**（我们从头到尾不碰它）。
fn copy_file_safely(from: &std::path::Path, to: &std::path::Path) -> Result<(), String> {
    if let Some(parent) = to.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("建目录失败 {}：{e}", parent.display()))?;
    }
    let src_size = std::fs::metadata(from)
        .map_err(|e| format!("读不到原文件信息：{e}"))?
        .len();

    std::fs::copy(from, to).map_err(|e| format!("复制失败（原文件未动）：{e}"))?;
    let dst_size = std::fs::metadata(to)
        .map_err(|e| format!("复制后读不到目标文件：{e}"))?
        .len();
    if dst_size != src_size {
        // 校验不过：删掉半成品（只删我们自己刚建的这一份），原文件本来就没动过
        let _ = std::fs::remove_file(to);
        return Err(format!(
            "复制校验失败（源 {src_size} 字节 / 目标 {dst_size} 字节），已删掉不完整的副本，原文件未动"
        ));
    }
    Ok(())
}

/// 导入一个文件用于「文件分析」：加载条目、**移动**文件、登记到内容库。
///
/// 只做"搬进来 + 登记"，不做转写 —— 转写由前端拿到 `sessionId` 后照常调
/// `transcribe_local_file`（复用同一条链路与同一套进度事件）。
///
/// 2026-10-03（用户 bug②）：导入会跟精校抢**同一个工作进程**，所以进入/退出时
/// 各做一次资源协调 —— 开始时把正在跑的精校**明确冻结**（写状态+说明，界面可见可控），
/// 结束时（成功或失败都）释放并**只自动恢复还冻着的**那些（用户手动暂停的不动）。
#[tauri::command]
pub async fn import_media_file(app: AppHandle, path: String) -> Result<serde_json::Value, String> {
    let frozen = freeze_refine_for_import(&app);
    let r = import_media_file_inner(app.clone(), path).await;
    resume_after_import(&app, frozen);
    r
}

async fn import_media_file_inner(app: AppHandle, path: String) -> Result<serde_json::Value, String> {
    let src = std::path::PathBuf::from(path.trim());
    if !src.is_file() {
        return Err(format!("文件不存在：{}", src.display()));
    }
    let ext = src
        .extension()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase())
        .unwrap_or_default();
    if !IMPORT_EXTS.contains(&ext.as_str()) {
        return Err(format!(
            "暂不认识这种格式：.{ext}。支持的格式：{}",
            IMPORT_EXTS.join(" / ")
        ));
    }

    let paths = app_paths();
    let ts = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let session = format!("imp-{ts}");
    let dir = import_root().join(&session);

    let file_name = src
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or_else(|| "文件名无法识别（含非法字符？）".to_string())?
        .to_string();
    let dst = dir.join(&file_name);

    let size = std::fs::metadata(&src).map(|m| m.len()).unwrap_or(0);
    copy_file_safely(&src, &dst)?;
    emit_log_pub(
        &app,
        &format!(
            "已复制 {}（{:.1} MB）到 {}\n你的原文件仍在原处（{}）——App 不再自动删除它，要不要留由你决定",
            file_name,
            size as f64 / 1_048_576.0,
            dir.display(),
            src.display()
        ),
    );

    // 命名规则与录音一致，只换前缀（用户指定）
    let now = crate::record::chrono_like_now();
    let title = format!("文件分析 {now}");
    crate::db::upsert_videometa(
        &paths.db,
        &session,
        &crate::db::MetaUpdate {
            title: Some(title.clone()),
            webpage_url: format!("local://{session}"),
            has_transcript: false,
            audio_path: Some(dst.to_string_lossy().to_string()),
            ..Default::default()
        },
    )?;

    // 新条目要能播放/被读取：把媒体库加进 asset 白名单（不必重启）
    let _ = app.asset_protocol_scope().allow_directory(import_root(), true);

    Ok(serde_json::json!({
        "sessionId": session,
        "title": title,
        "path": dst.to_string_lossy(),
        "fileName": file_name,
        "sizeBytes": size,
        "dir": dir.to_string_lossy(),
    }))
}
