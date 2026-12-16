//! 媒体文件在哪：录音保存根目录、导入根目录、按 video_id 找音频、改保存位置时搬已有录音。

use crate::{app_paths, settings};

/// 录音文件实际落盘根目录：用户设了就用用户的，否则 data/media
pub fn record_save_dir(db: &std::path::Path, fallback_media: &std::path::Path) -> std::path::PathBuf {
    match settings::get(db, settings::KEY_SAVE_DIR) {
        Ok(Some(v)) if !v.trim().is_empty() => {
            let p = std::path::PathBuf::from(v.trim());
            if p.is_dir() {
                p
            } else {
                fallback_media.to_path_buf()
            }
        }
        _ => fallback_media.to_path_buf(),
    }
}

/// 某个录音会话的目录。
///
/// ⚠️ 录音目录**不一定**在 `data/media` 下：用户可以改保存路径。
/// 所有涉及录音文件读/写/删/统计的地方都必须走这个函数，
/// 否则改了路径之后会出现"录得到但看不到 / 删不掉"的鬼故事。
pub fn record_session_dir(session_id: &str) -> std::path::PathBuf {
    let paths = app_paths();
    record_save_dir(&paths.db, &paths.media).join(session_id)
}

/// 「文件分析」导入文件的根目录：`<项目根>\媒体库\`。
///
/// 为什么要单独一棵目录（用户 2026-09 指定）：
///   文件分析是"把课堂录音/视频**移动**进项目里再处理"，和"录音"是两件事 ——
///   用户希望在资源管理器里一眼看到"哪些是我导入的材料"。
/// 项目根 = `runtime` 的上两级（`<项目根>\app\runtime`）。
pub fn import_root() -> std::path::PathBuf {
    let paths = app_paths();
    let project = paths
        .runtime
        .parent()
        .and_then(|p| p.parent())
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| paths.data.clone());
    project.join("媒体库")
}

/// 列出所有需要被"扫描磁盘"功能覆盖的根目录：
/// 固定的 data/media（下载的音视频）+ 用户自定义的录音目录 + 文件分析导入目录。
pub fn all_media_roots() -> Vec<std::path::PathBuf> {
    let paths = app_paths();
    let rec = record_save_dir(&paths.db, &paths.media);
    let imp = import_root();
    let mut out = vec![paths.media.clone()];
    if rec != paths.media {
        out.push(rec);
    }
    if !out.contains(&imp) {
        out.push(imp);
    }
    out
}

/// 找出某个内容对应的**可转写媒体文件**（重新转写要用）。
///
/// 顺序：先看录音（`recording.wav`），否则在该条目的目录里挑体积最大的
/// 音视频文件（导入的原始文件、下载的视频都走这条）。
/// 目录可能存在于三个根下（data/media、自定义录音目录、媒体库），所以逐个找。
pub fn find_media_for(video_id: &str) -> Option<std::path::PathBuf> {
    const EXTS: [&str; 12] = [
        "wav", "mp3", "m4a", "aac", "flac", "ogg", "opus", "wma", "mp4", "mov", "mkv", "webm",
    ];
    for root in all_media_roots() {
        let dir = root.join(video_id);
        if !dir.is_dir() {
            continue;
        }
        let rec = dir.join("recording.wav");
        if rec.is_file() {
            return Some(rec);
        }
        let mut best: Option<(u64, std::path::PathBuf)> = None;
        if let Ok(rd) = std::fs::read_dir(&dir) {
            for e in rd.filter_map(|e| e.ok()) {
                let p = e.path();
                if !p.is_file() {
                    continue;
                }
                let ok = p
                    .extension()
                    .and_then(|s| s.to_str())
                    .map(|s| EXTS.contains(&s.to_ascii_lowercase().as_str()))
                    .unwrap_or(false);
                if !ok {
                    continue;
                }
                let sz = std::fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
                if best.as_ref().map(|(b, _)| sz > *b).unwrap_or(true) {
                    best = Some((sz, p));
                }
            }
        }
        if let Some((_, p)) = best {
            return Some(p);
        }
    }
    None
}

/// 把已有录音搬到当前的保存目录。
///
/// ⚠️ **必须扫所有可能的根，不能只看 data/media**（这里踩过一次、丢了数据）：
///   最初只把 `data/media` 当来源，于是"改回默认路径"时一个都搬不回来 ——
///   录音留在旧的自定义目录里变成孤儿，界面上还在、文件却不在预期位置。
///   现在：来源 = 所有媒体根（去掉目标根），目标 = 当前保存目录。
///
/// 只搬录音（目录里有 `recording.wav`），下载的音视频不动。
/// 返回搬走的个数。
pub(crate) fn move_existing_recordings(db: &std::path::Path, media: &std::path::Path) -> Result<usize, String> {
    let dest_root = record_save_dir(db, media);

    // 来源：data/media + 用户可能用过的旧目录。旧目录从设置里已经读不到了，
    // 所以额外记住「上一次用过的目录」——否则搬回去之后又改新路径时，
    // 中间那批录音同样会找不到。
    let mut sources: Vec<std::path::PathBuf> = Vec::new();
    if media.is_dir() {
        sources.push(media.to_path_buf());
    }
    if let Ok(Some(prev)) = settings::get(db, settings::KEY_SAVE_DIR_PREV) {
        let p = std::path::PathBuf::from(prev.trim());
        if p.is_dir() && p != dest_root {
            sources.push(p);
        }
    }

    let mut moved = 0usize;
    for src_root in sources {
        if src_root == dest_root {
            continue;
        }
        let Ok(rd) = std::fs::read_dir(&src_root) else {
            continue;
        };
        for e in rd.filter_map(|e| e.ok()) {
            let src = e.path();
            if !src.is_dir() {
                continue;
            }
            // 只搬录音：必须有 recording.wav
            if !src.join("recording.wav").is_file() {
                continue;
            }
            let name = match src.file_name().and_then(|n| n.to_str()) {
                Some(n) => n.to_string(),
                None => continue,
            };
            let dst = dest_root.join(&name);
            if dst.exists() {
                continue; // 目标已有，别覆盖
            }
            if std::fs::create_dir_all(&dest_root).is_err() {
                continue;
            }
            match std::fs::rename(&src, &dst) {
                Ok(_) => moved += 1,
                Err(_) => {
                    // 跨盘 rename 会失败，退回复制 + 删除
                    if copy_dir(&src, &dst).is_ok() {
                        let _ = std::fs::remove_dir_all(&src);
                        moved += 1;
                    }
                }
            }
        }
    }
    Ok(moved)
}

/// 递归复制目录（跨盘搬移时用）
fn copy_dir(src: &std::path::Path, dst: &std::path::Path) -> std::io::Result<()> {
    std::fs::create_dir_all(dst)?;
    for e in std::fs::read_dir(src)? {
        let e = e?;
        let from = e.path();
        let to = dst.join(e.file_name());
        if from.is_dir() {
            copy_dir(&from, &to)?;
        } else {
            std::fs::copy(&from, &to)?;
        }
    }
    Ok(())
}
