//! 存储管理

use crate::media_paths::all_media_roots;
use crate::{app_paths, db, procjob};

/// 单个内容的磁盘占用
#[derive(Debug, Clone, serde::Serialize)]
pub struct MediaUsage {
    pub video_id: String,
    pub title: Option<String>,
    pub video_bytes: u64,
    pub audio_bytes: u64,
    pub has_video: bool,
    pub has_audio: bool,
    /// 转写与译文在数据库里，通常只有几十 KB
    pub has_content: bool,
}

/// 存储总览。
///
/// **为什么要这个**：视频下载是本项目唯一的"会不断增长"的占用
/// （字幕和译文都在 SQLite 里，可以忽略不计）。
/// 用户实测反馈："万一以后视频多了我内存不就没了吗" —— 这个担忧是对的，
/// 所以提供明确的用量视图与一键清理。
#[tauri::command]
pub async fn storage_overview() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();

        let mut items: Vec<MediaUsage> = Vec::new();
        let mut total_video: u64 = 0;
        let mut total_audio: u64 = 0;
        let mut seen: std::collections::HashSet<String> = std::collections::HashSet::new();

        // 扫描两个根：data/media（下载的音视频）与用户自定义的录音目录
        for root in all_media_roots() {
        if let Ok(rd) = std::fs::read_dir(&root) {
            for e in rd.filter_map(|e| e.ok()) {
                let dir = e.path();
                if !dir.is_dir() {
                    continue;
                }
                let video_id = match dir.file_name().and_then(|n| n.to_str()) {
                    Some(n) => n.to_string(),
                    None => continue,
                };
                if !seen.insert(video_id.clone()) {
                    continue;
                }

                let mut video_bytes = 0u64;
                let mut audio_bytes = 0u64;
                let mut has_video = false;
                let mut has_audio = false;

                if let Ok(files) = std::fs::read_dir(&dir) {
                    for f in files.filter_map(|f| f.ok()) {
                        let p = f.path();
                        let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                        let size = f.metadata().map(|m| m.len()).unwrap_or(0);
                        if name.starts_with("video.") {
                            video_bytes += size;
                            has_video = true;
                        } else if name.starts_with("audio.") {
                            audio_bytes += size;
                            has_audio = true;
                        } else if name.eq_ignore_ascii_case("recording.wav") {
                            // 录音：在"音频"这一类里统计，这样"清理音频"能反映出来
                            audio_bytes += size;
                            has_audio = true;
                        }
                    }
                }

                let state = db::cache_state(&paths.db, &video_id).unwrap_or_default();
                let has_content = state.has_caption || state.has_transcript;

                total_video += video_bytes;
                total_audio += audio_bytes;

                items.push(MediaUsage {
                    video_id,
                    title: state.title,
                    video_bytes,
                    audio_bytes,
                    has_video,
                    has_audio,
                    has_content,
                });
            }
        }
        }

        // 按占用从大到小
        items.sort_by(|a, b| {
            (b.video_bytes + b.audio_bytes).cmp(&(a.video_bytes + a.audio_bytes))
        });

        // 模型占用
        let models_bytes = dir_size(&paths.models);
        let subtitles_bytes = dir_size(&paths.subtitles);
        let db_bytes = std::fs::metadata(&paths.db).map(|m| m.len()).unwrap_or(0);

        Ok(serde_json::json!({
            "items": items,
            "totalVideoBytes": total_video,
            "totalAudioBytes": total_audio,
            "modelsBytes": models_bytes,
            "subtitlesBytes": subtitles_bytes,
            "dbBytes": db_bytes,
            "mediaDir": paths.media.to_string_lossy(),
        }))
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

fn dir_size(p: &std::path::Path) -> u64 {
    let mut total = 0u64;
    if let Ok(rd) = std::fs::read_dir(p) {
        for e in rd.filter_map(|e| e.ok()) {
            let path = e.path();
            if path.is_dir() {
                total += dir_size(&path);
            } else {
                total += e.metadata().map(|m| m.len()).unwrap_or(0);
            }
        }
    }
    total
}

/// 清理音频文件（转写结果已入库，音频不再需要）。
///
/// `keep_ids` 里的内容保留；其余清理。传空数组表示全部清理。
///
/// 覆盖用户自定义录音目录：录音的 `recording.wav` 与下载的 `audio.*` 一样，
/// 转写完成后就不再需要，应该能被一键清掉。
#[tauri::command]
pub async fn cleanup_audio(keep_ids: Option<Vec<String>>) -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let paths = app_paths();
        let keep: Vec<String> = keep_ids.unwrap_or_default();
        let mut freed = 0u64;
        let mut removed = 0usize;

        for root in all_media_roots() {
            let Ok(rd) = std::fs::read_dir(&root) else {
                continue;
            };
            for e in rd.filter_map(|e| e.ok()) {
                let dir = e.path();
                if !dir.is_dir() {
                    continue;
                }
                let video_id = match dir.file_name().and_then(|n| n.to_str()) {
                    Some(n) => n.to_string(),
                    None => continue,
                };
                if keep.contains(&video_id) {
                    continue;
                }
                // 只清理已经转写过内容的（否则音频还是唯一副本）
                let state = db::cache_state(&paths.db, &video_id).unwrap_or_default();
                if !state.has_transcript {
                    continue;
                }
                if let Ok(files) = std::fs::read_dir(&dir) {
                    for f in files.filter_map(|f| f.ok()) {
                        let p = f.path();
                        if !p.is_file() {
                            continue;
                        }
                        let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
                        // audio.*  = 下载的音频轨
                        // recording.wav = 录音（转写稿已入库，同样可清）
                        let cleanable = name.starts_with("audio.")
                            || name.eq_ignore_ascii_case("recording.wav");
                        if cleanable {
                            let size = f.metadata().map(|m| m.len()).unwrap_or(0);
                            if std::fs::remove_file(&p).is_ok() {
                                freed += size;
                                removed += 1;
                            }
                        }
                    }
                }
            }
        }

        Ok(serde_json::json!({
            "removedFiles": removed,
            "freedBytes": freed,
        }))
    })
    .await
    .map_err(|e| format!("任务执行失败：{e}"))?
}

/// 打开媒体目录
#[tauri::command]
pub async fn open_media_dir() -> Result<String, String> {
    let dir = app_paths().media.clone();
    std::fs::create_dir_all(&dir).map_err(|e| format!("建目录失败：{e}"))?;
    open_in_explorer(&dir)
}

/// 打开数据目录，方便用户自己看文件
#[tauri::command]
pub async fn open_data_dir() -> Result<String, String> {
    open_in_explorer(&app_paths().data)
}

/// 打开模型目录（whisper 模型在这里，首次转写会下载 ~1.6 GB）
#[tauri::command]
pub async fn open_models_dir() -> Result<String, String> {
    let dir = app_paths().models.clone();
    std::fs::create_dir_all(&dir).map_err(|e| format!("建模型目录失败：{e}"))?;
    open_in_explorer(&dir)
}

/// 打开 Windows 的「声音 → 输入」设置页（蓝牙耳机麦克风要在这里切到"免提"才有）。
///
/// 为什么是"打开设置页"而不是"程序自动切"（用户 2026-10-03 要求自动切，实测做不到）：
/// 本机把两条路都试过了 ——
///   · 直接打开蓝牙免提采集端点：`Activate(IAudioClient)` 返回
///     `AUDCLNT_E_DEVICE_INVALIDATED (0x88890004)`（A2DP 模式下该端点根本没就绪）；
///   · 把它设为"默认通信设备"（IPolicyConfig::SetDefaultEndpoint，SoundSwitch 那套）：
///     调用本身成功，但端点状态仍是"未插入"，PortAudio 里也依旧只有内置麦克风。
/// 也就是说**切换动作只能由 Windows/蓝牙栈发起**，程序没有可用的接口。
/// 能做的是把"用户要手动走的那几层菜单"变成**一次点击**直达。
#[tauri::command]
pub async fn open_sound_settings() -> Result<String, String> {
    #[cfg(windows)]
    {
        // ms-settings:sound 直达"声音"页（输入设备选择就在这里）
        procjob::spawn_detached(std::process::Command::new("cmd").args(["/C", "start", "", "ms-settings:sound"]))
            .map_err(|e| format!("打开声音设置失败：{e}"))?;
        Ok("已打开 Windows 声音设置：把「输入」选成你的耳机麦克风（或先用「录音机」录一句触发免提），回来点「刷新」".into())
    }
    #[cfg(not(windows))]
    {
        Err("只有 Windows 需要这一步".into())
    }
}

/// DeepSeek 开放平台（申请 / 查看 API Key、查余额、充值）。
///
/// 2026-10-19 AI 分析用"用户自己的 Key"，分析页没填 Key 时给一个
/// 一键跳转的按钮。**网址写死在这里、不接受前端传参**——这个命令只能打开这一个页面，不会变成"打开任意网址"的口子。
pub const DEEPSEEK_PLATFORM_URL: &str = "https://platform.deepseek.com/";

#[tauri::command]
pub async fn open_deepseek_platform() -> Result<String, String> {
    #[cfg(windows)]
    {
        // explorer 打开 https 链接 = 用默认浏览器打开；不会弹命令行窗口
        procjob::spawn_detached(std::process::Command::new("explorer").arg(DEEPSEEK_PLATFORM_URL))
            .map_err(|e| format!("打开 DeepSeek 开放平台失败：{e}"))?;
    }
    #[cfg(not(windows))]
    {
        let opener = if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
        std::process::Command::new(opener)
            .arg(DEEPSEEK_PLATFORM_URL)
            .spawn()
            .map_err(|e| format!("打开 DeepSeek 开放平台失败：{e}"))?;
    }
    Ok(format!("已在浏览器打开 {DEEPSEEK_PLATFORM_URL}"))
}

/// 图文使用说明。
///
/// 文件由 `app/scripts/build_user_guide.py` 生成。按顺序找（都相对 runtime 目录推，路径写死、不接受前端传参）：
///   1. 安装版：`<安装目录>\TransNote\使用说明.html`
///   2. 开发时：仓库里的原稿 `app\docs\使用说明\使用说明.src.html`（图片是相对路径，浏览器能显示）
/// 用默认浏览器打开（explorer 打开 .html = 默认浏览器）。
#[tauri::command]
pub async fn open_user_guide() -> Result<String, String> {
    let runtime = app_paths().runtime.clone();
    let app_dir = runtime.parent().map(|p| p.to_path_buf()).unwrap_or_default(); // …\TransNote\app
    let inner = app_dir.parent().map(|p| p.to_path_buf()).unwrap_or_default(); // …\TransNote
    let mut candidates = vec![inner.join("使用说明.html")];
    candidates.push(app_dir.join("docs").join("使用说明").join("使用说明.src.html"));
    match candidates.iter().find(|p| p.is_file()) {
        Some(file) => {
            open_in_explorer(file)?;
            Ok(format!("已在浏览器打开使用说明：{}", file.display()))
        }
        None => Err(format!(
            "找不到使用说明（找过：{}）",
            candidates.iter().map(|p| p.display().to_string()).collect::<Vec<_>>().join("；")
        )),
    }
}

/// 用默认浏览器打开一个网址（AI 对话里的「联网来源」链接，2026-10-28）。
///
/// 只放行 http / https：链接文字来自模型输出（不可信），不能让它变成"打开本机文件 / 运行程序"的口子
/// （explorer 收到 `file:` 或本地路径会直接打开 / 执行）。网址里有空白、引号也拒绝。
#[tauri::command]
pub async fn open_external_url(url: String) -> Result<String, String> {
    let u = url.trim();
    let lower = u.to_ascii_lowercase();
    if !(lower.starts_with("https://") || lower.starts_with("http://"))
        || u.chars().any(|c| c.is_whitespace() || c == '"' || c == '\'' || c == '<' || c == '>')
        || u.len() > 2048
    {
        return Err("只能打开 http / https 网址".to_string());
    }
    #[cfg(windows)]
    {
        procjob::spawn_detached(std::process::Command::new("explorer").arg(u))
            .map_err(|e| format!("打开网址失败：{e}"))?;
    }
    #[cfg(not(windows))]
    {
        let opener = if cfg!(target_os = "macos") { "open" } else { "xdg-open" };
        std::process::Command::new(opener).arg(u).spawn().map_err(|e| format!("打开网址失败：{e}"))?;
    }
    Ok(format!("已在浏览器打开 {u}"))
}

pub(crate) fn open_in_explorer(dir: &std::path::Path) -> Result<String, String> {
    let dir_str = dir.to_string_lossy().to_string();
    #[cfg(windows)]
    {
        procjob::spawn_detached(std::process::Command::new("explorer").arg(&dir_str))
            .map_err(|e| format!("打开目录失败：{e}"))?;
    }
    #[cfg(not(windows))]
    {
        let opener = if cfg!(target_os = "macos") {
            "open"
        } else {
            "xdg-open"
        };
        std::process::Command::new(opener)
            .arg(&dir_str)
            .spawn()
            .map_err(|e| format!("打开目录失败：{e}"))?;
    }
    Ok(dir_str)
}

/// 后端自检信息
#[tauri::command]
pub async fn backend_info() -> Result<serde_json::Value, String> {
    let paths = app_paths();
    Ok(serde_json::json!({
        "version": env!("CARGO_PKG_VERSION"),
        "dataDir": paths.data.to_string_lossy(),
        "dbPath": paths.db.to_string_lossy(),
        "subtitlesDir": paths.subtitles.to_string_lossy(),
        "mediaDir": paths.media.to_string_lossy(),
        "modelsDir": paths.models.to_string_lossy(),
        "runtimeDir": paths.runtime.to_string_lossy(),
    }))
}

/// 写一行日志到 stderr（前端布局自检用）
#[tauri::command]
pub async fn report_layout(line: String) -> Result<(), String> {
    eprintln!("[layout] {line}");
    Ok(())
}
