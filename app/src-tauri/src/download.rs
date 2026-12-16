use std::path::{Path, PathBuf};
use std::sync::atomic::Ordering;

use tauri::{AppHandle, Emitter};
use tauri_plugin_shell::process::CommandEvent;
use tauri_plugin_shell::ShellExt;

use crate::models::{ExtractResult, SubtitleDoc};
use crate::subtitle;
use crate::{app_paths, busy_flag, db};

/// yt-dlp 输出里带这个前缀的行是元数据 JSON，不外发到前端日志
const JSON_MARKER: &str = "__TN_JSON__";

/// 字幕语言优先级（P1 的加速通道；P2 起主力是本地 ASR）
const SUB_LANGS: &str = "zh-Hans,zh-CN,zh,en,it";

/// 音频下载格式：优先 m4a，退化到任意最佳音频。
/// 不需要 ffmpeg —— faster-whisper 用 PyAV 解码，而 PyAV 自带 FFmpeg 库。
const AUDIO_FORMAT: &str = "bestaudio[ext=m4a]/bestaudio/best";

/// 视频下载格式（P4 播放器用）。
///
/// 封顶 720p：一节课 45 分钟在 720p 下约 300-500 MB，1080p 会翻倍。
/// 优先选已经封装好的 mp4（音视频同一个流），这样**不需要 ffmpeg 合流**。
/// 若只能拿到分离流（DASH），退回单文件 mp4。
const VIDEO_FORMAT: &str =
    "best[ext=mp4][height<=720][acodec!=none][vcodec!=none]/best[height<=720]/best";

/// yt-dlp 需要 JavaScript 运行时才能解析 YouTube。
/// 实测：不加这个参数，很多视频会直接报 "This video is not available"。
///
/// 返回 `--js-runtimes` 参数对（两个元素），找不到 qjs 时返回 None。
fn js_runtime_args() -> Option<[String; 2]> {
    let dir = sidecar_dir()?;
    // qjs.exe 是 QuickJS，yt-dlp 把它列为 quickjs 运行时
    let candidates = [
        dir.join("qjs.exe"),
        dir.join("qjs"),
    ];
    for qjs in candidates {
        if qjs.exists() {
            return Some([
                "--js-runtimes".to_string(),
                format!("quickjs:{}", qjs.display()),
            ]);
        }
    }
    None
}

/// sidecar 二进制所在目录。
///
/// 开发模式下 Tauri 把 externalBin 复制到可执行文件同级，
/// 打包后则在安装目录。两种情况的父目录都一样，所以直接取 exe 所在目录。
fn sidecar_dir() -> Option<PathBuf> {
    let exe = std::env::current_exe().ok()?;
    exe.parent().map(|p| p.to_path_buf())
}

// ---------------------------------------------------------------------------
// yt-dlp 调用（字幕与音频两条路径共用）
// ---------------------------------------------------------------------------

struct YtdlpOutcome {
    info: serde_json::Value,
}

/// 拉起 yt-dlp，流式转发输出到前端，返回它吐出的 info JSON
async fn run_ytdlp(app: &AppHandle, args: Vec<String>, tag: &str) -> Result<YtdlpOutcome, String> {
    let sidecar = app
        .shell()
        .sidecar("yt-dlp")
        .map_err(|e| format!("找不到 yt-dlp sidecar：{e}"))?;

    let (mut rx, child) = sidecar
        .args(args)
        .spawn()
        .map_err(|e| format!("启动 yt-dlp 失败：{e}"))?;

    // yt-dlp 不需要 stdin；子进程 stdin 在 spawn 时已置空，丢掉句柄即可
    // （不要 kill，那会中断下载）
    drop(child);

    let mut json_payload: Option<String> = None;
    let mut exit_code: Option<i32> = None;
    let mut stderr_tail: Vec<String> = Vec::new();

    while let Some(event) = rx.recv().await {
        match event {
            CommandEvent::Stdout(bytes) => {
                for part in decode_line(&bytes).lines() {
                    let part = part.trim();
                    if part.is_empty() {
                        continue;
                    }
                    if let Some(rest) = part.strip_prefix(JSON_MARKER) {
                        json_payload = Some(rest.to_string());
                    } else {
                        emit_log(app, &format!("[{tag}] {part}"));
                    }
                }
            }
            CommandEvent::Stderr(bytes) => {
                for part in decode_line(&bytes).lines() {
                    let part = part.trim();
                    if part.is_empty() {
                        continue;
                    }
                    // yt-dlp 的进度和警告都走 stderr，转发但不标红
                    emit_log(app, &format!("[{tag}] {part}"));
                    stderr_tail.push(part.to_string());
                    if stderr_tail.len() > 25 {
                        stderr_tail.remove(0);
                    }
                }
            }
            CommandEvent::Error(err) => {
                emit_error(app, &format!("[{tag}] yt-dlp 进程错误：{err}"));
            }
            CommandEvent::Terminated(payload) => {
                exit_code = payload.code;
                break;
            }
            _ => {}
        }
    }

    let json = match json_payload {
        Some(j) => j,
        None => {
            let hint = if stderr_tail.is_empty() {
                String::new()
            } else {
                format!("\n最后输出：\n{}", stderr_tail.join("\n"))
            };
            return Err(format!(
                "yt-dlp 未返回元数据（退出码 {exit_code:?}）。可能原因：链接无效、视频需要登录、或该站点不被支持。{hint}"
            ));
        }
    };

    let info: serde_json::Value =
        serde_json::from_str(&json).map_err(|e| format!("解析元数据 JSON 失败：{e}"))?;

    Ok(YtdlpOutcome { info })
}

// ---------------------------------------------------------------------------
// 两个必须记住的 yt-dlp 陷阱（都踩过）
//
// ① JavaScript 运行时
//    YouTube 已弃用无 JS 运行时的提取方式。缺了 qjs 时，很多视频会直接报
//    `ERROR: This video is not available`（实测海绵宝宝官方频道全部失败）。
//
// ② `--print` 隐含 simulate
//    yt-dlp 的规则：`--print` 会**开启模拟模式**，除非显式传 `--no-simulate`。
//    后果极其隐蔽 —— 退出码 0、JSON 正常返回、**但一个文件都不下载**，
//    日志里也没有任何错误。音频下载必须带 `--no-simulate`。
// ---------------------------------------------------------------------------

/// 把 `--js-runtimes` 追加到 yt-dlp 参数里。
fn push_js_runtime(app: &AppHandle, args: &mut Vec<String>) {
    match js_runtime_args() {
        Some(pair) => {
            emit_log(
                app,
                &format!("使用 JavaScript 运行时：{}", pair[1]),
            );
            args.push(pair[0].clone());
            args.push(pair[1].clone());
        }
        None => {
            emit_log(
                app,
                "⚠️ 未找到 qjs.exe（JavaScript 运行时）。部分视频会提取失败，\
                 请运行 scripts\\setup-binaries.ps1 补齐。",
            );
        }
    }
}

/// 从 info JSON 提取常用字段
pub struct MediaMeta {
    pub video_id: String,
    pub title: Option<String>,
    pub uploader: Option<String>,
    pub duration_sec: Option<f64>,
    pub thumbnail: Option<String>,
    pub webpage_url: String,
}

fn read_meta(info: &serde_json::Value, fallback_url: &str) -> MediaMeta {
    MediaMeta {
        video_id: info
            .get("id")
            .and_then(|v| v.as_str())
            .unwrap_or("unknown")
            .to_string(),
        title: info
            .get("title")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string()),
        uploader: info
            .get("uploader")
            .or_else(|| info.get("channel"))
            .and_then(|v| v.as_str())
            .map(|s| s.to_string()),
        duration_sec: info.get("duration").and_then(|v| v.as_f64()),
        thumbnail: info
            .get("thumbnail")
            .and_then(|v| v.as_str())
            .map(|s| s.to_string()),
        webpage_url: info
            .get("webpage_url")
            .and_then(|v| v.as_str())
            .unwrap_or(fallback_url)
            .to_string(),
    }
}

/// 判断视频到底有没有字幕轨。
///
/// 不能只看「有没有下载到文件」——**下载失败（如 HTTP 429 限流）和
/// 视频本来就没字幕是两回事**，混淆会给出误导性提示。
/// 实测遇到过：视频确实有字幕轨，只是被 YouTube 限流，却提示"该视频没有平台字幕"。
fn has_any_subtitle_track(info: &serde_json::Value) -> bool {
    for key in ["subtitles", "automatic_captions"] {
        if let Some(map) = info.get(key).and_then(|v| v.as_object()) {
            if !map.is_empty() {
                return true;
            }
        }
    }
    false
}

// ---------------------------------------------------------------------------
// P1：字幕轨提取
// ---------------------------------------------------------------------------

pub async fn extract(app: &AppHandle, url: &str) -> Result<ExtractResult, String> {
    let url = validate_url(url)?;

    let busy = busy_flag();
    if busy.swap(true, Ordering::SeqCst) {
        return Err("已有任务正在进行，请等待完成".to_string());
    }
    let _guard = BusyGuard;

    let result = extract_inner(app, url).await;
    if let Err(ref e) = result {
        emit_error(app, e);
    }
    result
}

struct BusyGuard;

impl Drop for BusyGuard {
    fn drop(&mut self) {
        busy_flag().store(false, Ordering::SeqCst);
    }
}

async fn extract_inner(app: &AppHandle, url: &str) -> Result<ExtractResult, String> {
    let paths = app_paths();
    let work_dir = fresh_work_dir(&paths.work)?;
    let out_tpl = work_dir.join("media.%(ext)s").to_string_lossy().to_string();

    emit_log(app, &format!("临时目录：{}", work_dir.display()));
    emit_log(app, "正在调用 yt-dlp 抓取元数据与字幕轨…");

    let mut args: Vec<String> = vec![
        "--skip-download".into(),
        "--no-simulate".into(), // 见 push_js_runtime 上方的说明
        "--write-subs".into(),
        "--write-auto-subs".into(),
        "--sub-langs".into(),
        SUB_LANGS.into(),
        "--convert-subs".into(),
        "vtt".into(),
        "--no-playlist".into(),
        "--no-warnings".into(),
        "--newline".into(),
        "--no-cache-dir".into(),
    ];
    push_js_runtime(app, &mut args);
    args.extend([
        "-o".into(),
        out_tpl,
        "--print".into(),
        format!("{JSON_MARKER}%()j"),
        "--".into(),
        url.to_string(),
    ]);

    let outcome = run_ytdlp(app, args, "subs").await?;
    let meta = read_meta(&outcome.info, url);

    // ---- 找字幕文件 ----
    let sub_file = subtitle::find_subtitle_file(&work_dir);
    let (cues, detected_lang, lang_kind) = match sub_file {
        Some(path) => {
            emit_log(app, &format!("找到字幕文件：{}", path.display()));
            let cues = subtitle::parse_file(&path)?;
            let lang = subtitle::lang_from_filename(&path);
            let kind = classify_lang_kind(&outcome.info, lang.as_deref());
            (cues, lang, kind)
        }
        None => {
            let available = list_available_subs(&outcome.info);
            let hint = if !has_any_subtitle_track(&outcome.info) {
                "该视频没有任何字幕轨。请改用「转写」按钮走本地 whisper。".to_string()
            } else if available.is_empty() {
                // 有字幕轨但没匹配到请求的语种
                "该视频有字幕轨，但不含我们请求的语种。".to_string()
            } else {
                // 字幕轨存在却没下到文件 —— 通常是下载失败（限流/网络）
                format!(
                    "⚠️ 该视频有字幕轨（{}）但下载失败，可能是 YouTube 限流（HTTP 429）。\
                     稍后重试，或直接用本地 whisper 转写。",
                    available
                )
            };
            emit_log(app, &hint);
            (Vec::new(), None, None)
        }
    };

    let cue_count = cues.len();
    emit_log(
        app,
        &format!(
            "字幕提取完成：{cue_count} 条，语种 {}",
            detected_lang.as_deref().unwrap_or("未知")
        ),
    );

    let doc = SubtitleDoc {
        video_id: meta.video_id.clone(),
        title: meta.title.clone(),
        uploader: meta.uploader.clone(),
        duration_sec: meta.duration_sec,
        thumbnail: meta.thumbnail.clone(),
        webpage_url: meta.webpage_url.clone(),
        detected_lang: detected_lang.clone(),
        lang_kind: lang_kind.clone(),
        cues,
    };

    let doc_path = paths.subtitles.join(&meta.video_id).join("cues.json");
    subtitle::save_doc(&doc_path, &doc)?;

    // 平台字幕同时写进数据库，便于快速查询与展示
    if cue_count > 0 {
        let _ = db::save_caption_cues(&paths.db, &meta.video_id, &doc.cues);
    }

    db::upsert_videometa(
        &paths.db,
        &meta.video_id,
        &db::MetaUpdate {
            title: meta.title.clone(),
            uploader: meta.uploader.clone(),
            duration_sec: meta.duration_sec,
            thumbnail: meta.thumbnail.clone(),
            webpage_url: meta.webpage_url.clone(),
            detected_lang: detected_lang.clone(),
            lang_kind: lang_kind.clone(),
            cue_count,
            has_caption: cue_count > 0,
            ..Default::default()
        },
    )?;

    let _ = std::fs::remove_dir_all(&work_dir);
    Ok(ExtractResult::from_doc(doc))
}

// ---------------------------------------------------------------------------
// P2：下载音频（供本地 whisper 转写）
// ---------------------------------------------------------------------------

/// 只下载音频轨道。
/// 不转码 —— faster-whisper 能直接读 m4a/webm/mp4。
pub async fn download_audio(app: &AppHandle, url: &str) -> Result<AudioDownload, String> {
    let url = validate_url(url)?;

    let paths = app_paths();
    let work_dir = fresh_work_dir(&paths.work)?;
    let out_tpl = work_dir.join("audio.%(ext)s").to_string_lossy().to_string();

    emit_log(app, "正在下载音频轨（不转码，whisper 可直接读取）…");

    let mut args: Vec<String> = vec![
        "-f".into(),
        AUDIO_FORMAT.into(),
        "--no-simulate".into(), // 见下方说明
        "--no-playlist".into(),
        "--no-warnings".into(),
        "--newline".into(),
        "--no-cache-dir".into(),
    ];
    push_js_runtime(app, &mut args);
    args.extend([
        "-o".into(),
        out_tpl,
        "--print".into(),
        format!("{JSON_MARKER}%()j"),
        "--".into(),
        url.to_string(),
    ]);

    let outcome = run_ytdlp(app, args, "audio").await?;
    let meta = read_meta(&outcome.info, url);

    // 找到下载下来的音频文件
    let audio = find_audio_file(&work_dir)
        .ok_or_else(|| format!("音频下载完成但找不到文件（目录：{}）", work_dir.display()))?;

    // 移到按 video_id 命名的稳定位置，便于复用与排查
    let dest_dir = paths.media.join(&meta.video_id);
    std::fs::create_dir_all(&dest_dir).map_err(|e| format!("建媒体目录失败：{e}"))?;
    let ext = audio
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("m4a")
        .to_string();
    let dest = dest_dir.join(format!("audio.{ext}"));
    std::fs::rename(&audio, &dest).or_else(|_| {
        // 跨盘或占用时退化为复制
        std::fs::copy(&audio, &dest).map(|_| ())
    })
    .map_err(|e| format!("移动音频文件失败：{e}"))?;

    let size_mb = std::fs::metadata(&dest).map(|m| m.len() as f64 / 1_048_576.0).unwrap_or(0.0);
    emit_log(
        app,
        &format!(
            "音频已保存：{}（{:.1} MB，时长 {}）",
            dest.display(),
            size_mb,
            fmt_duration(meta.duration_sec)
        ),
    );

    // 顺手记下元数据，前端列表要用
    db::upsert_videometa(
        &paths.db,
        &meta.video_id,
        &db::MetaUpdate {
            title: meta.title.clone(),
            uploader: meta.uploader.clone(),
            duration_sec: meta.duration_sec,
            thumbnail: meta.thumbnail.clone(),
            webpage_url: meta.webpage_url.clone(),
            audio_path: Some(dest.to_string_lossy().to_string()),
            ..Default::default()
        },
    )?;

    let _ = std::fs::remove_dir_all(&work_dir);
    Ok(AudioDownload {
        video_id: meta.video_id,
        audio_path: dest.to_string_lossy().to_string(),
        title: meta.title,
        duration_sec: meta.duration_sec,
        thumbnail: meta.thumbnail,
        webpage_url: meta.webpage_url,
    })
}

/// 下载音频的结果
#[derive(Debug, Clone, serde::Serialize)]
pub struct AudioDownload {
    pub video_id: String,
    pub audio_path: String,
    pub title: Option<String>,
    pub duration_sec: Option<f64>,
    pub thumbnail: Option<String>,
    pub webpage_url: String,
}

/// 找出目录里符合给定扩展名的第一个文件（按文件名排序，保证稳定）
fn find_first_with_ext(dir: &Path, exts: &[&str]) -> Option<PathBuf> {
    let mut found: Vec<PathBuf> = std::fs::read_dir(dir)
        .ok()?
        .filter_map(|e| e.ok())
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && p.extension()
                    .and_then(|s| s.to_str())
                    .map(|ext| {
                        let lower = ext.to_ascii_lowercase();
                        exts.iter().any(|x| *x == lower)
                    })
                    .unwrap_or(false)
        })
        .collect();
    found.sort();
    found.into_iter().next()
}

/// 找出 yt-dlp 下载的音频文件
fn find_audio_file(dir: &Path) -> Option<PathBuf> {
    find_first_with_ext(dir, &["m4a", "webm", "mp3", "opus", "ogg", "wav", "aac", "mp4"])
}

/// 找出 yt-dlp 下载的视频文件
fn find_video_file(dir: &Path) -> Option<PathBuf> {
    find_first_with_ext(dir, &["mp4", "webm", "mkv"])
}

/// 在某个视频的媒体目录里找已下载的文件（先视频后音频）
pub fn find_existing_media(video_id: &str, want_video: bool) -> Option<PathBuf> {
    let paths = app_paths();
    let dir = paths.media.join(video_id);
    if !dir.is_dir() {
        return None;
    }
    if want_video {
        find_video_file(&dir)
    } else {
        find_audio_file(&dir)
    }
}

// ---------------------------------------------------------------------------
// P4：下载视频（播放器用）
// ---------------------------------------------------------------------------

/// 下载视频（封顶 720p）。已存在则直接复用，不重复下载。
pub async fn download_video(app: &AppHandle, url: &str) -> Result<AudioDownload, String> {
    let url = validate_url(url)?;

    // 先看有没有下载过
    if let Some(id) = parse_video_id(url) {
        if let Some(existing) = find_existing_media(&id, true) {
            let size_mb = std::fs::metadata(&existing)
                .map(|m| m.len() as f64 / 1_048_576.0)
                .unwrap_or(0.0);
            emit_log(
                app,
                &format!("视频已存在，直接复用：{}（{:.1} MB）", existing.display(), size_mb),
            );
            return Ok(AudioDownload {
                video_id: id,
                audio_path: existing.to_string_lossy().to_string(),
                title: None,
                duration_sec: None,
                thumbnail: None,
                webpage_url: url.to_string(),
            });
        }
    }

    let paths = app_paths();
    let work_dir = fresh_work_dir(&paths.work)?;
    let out_tpl = work_dir.join("video.%(ext)s").to_string_lossy().to_string();

    emit_log(app, "正在下载视频（封顶 720p，用于播放器）…");

    let mut args: Vec<String> = vec![
        "-f".into(),
        VIDEO_FORMAT.into(),
        "--no-simulate".into(),
        "--no-playlist".into(),
        "--no-warnings".into(),
        "--newline".into(),
        "--no-cache-dir".into(),
    ];
    push_js_runtime(app, &mut args);
    args.extend([
        "-o".into(),
        out_tpl,
        "--print".into(),
        format!("{JSON_MARKER}%()j"),
        "--".into(),
        url.to_string(),
    ]);

    let outcome = run_ytdlp(app, args, "video").await?;
    let meta = read_meta(&outcome.info, url);

    let video = find_video_file(&work_dir).ok_or_else(|| {
        format!(
            "视频下载完成但找不到文件（目录：{}）。可能该视频没有可用的 mp4 流。",
            work_dir.display()
        )
    })?;

    // 移到稳定位置
    let dest_dir = paths.media.join(&meta.video_id);
    std::fs::create_dir_all(&dest_dir).map_err(|e| format!("建媒体目录失败：{e}"))?;
    let ext = video
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("mp4")
        .to_string();
    let dest = dest_dir.join(format!("video.{ext}"));

    // 先删同目录下旧的 video.*，避免多个版本
    if let Ok(rd) = std::fs::read_dir(&dest_dir) {
        for e in rd.filter_map(|e| e.ok()) {
            let p = e.path();
            if p.file_name()
                .and_then(|n| n.to_str())
                .map(|n| n.starts_with("video."))
                .unwrap_or(false)
                && p != dest
            {
                let _ = std::fs::remove_file(&p);
            }
        }
    }

    std::fs::rename(&video, &dest).or_else(|_| std::fs::copy(&video, &dest).map(|_| ()))
        .map_err(|e| format!("移动视频文件失败：{e}"))?;

    let size_mb = std::fs::metadata(&dest)
        .map(|m| m.len() as f64 / 1_048_576.0)
        .unwrap_or(0.0);
    emit_log(
        app,
        &format!(
            "视频已保存：{}（{:.1} MB，时长 {}）",
            dest.display(),
            size_mb,
            fmt_duration(meta.duration_sec)
        ),
    );

    db::upsert_videometa(
        &paths.db,
        &meta.video_id,
        &db::MetaUpdate {
            title: meta.title.clone(),
            uploader: meta.uploader.clone(),
            duration_sec: meta.duration_sec,
            thumbnail: meta.thumbnail.clone(),
            webpage_url: meta.webpage_url.clone(),
            ..Default::default()
        },
    )?;

    let _ = std::fs::remove_dir_all(&work_dir);
    Ok(AudioDownload {
        video_id: meta.video_id,
        audio_path: dest.to_string_lossy().to_string(),
        title: meta.title,
        duration_sec: meta.duration_sec,
        thumbnail: meta.thumbnail,
        webpage_url: meta.webpage_url,
    })
}

// ---------------------------------------------------------------------------
// 快路径：只取元数据 + 平台字幕（一次网络请求，秒级）
// ---------------------------------------------------------------------------

/// 一次 yt-dlp 请求同时拿到元数据和字幕轨。
///
/// 这是「字幕优先」策略的入口：如果视频有字幕，用户几秒内就能看到内容，
/// 不必等 whisper 跑完（那是分钟级）。
pub async fn fetch_captions(
    app: &AppHandle,
    url: &str,
) -> Result<(MediaMeta, Vec<crate::models::SubtitleCue>, Option<String>, Option<String>), String> {
    let url = validate_url(url)?;
    let paths = app_paths();
    let work_dir = fresh_work_dir(&paths.work)?;
    let out_tpl = work_dir.join("media.%(ext)s").to_string_lossy().to_string();

    let mut args: Vec<String> = vec![
        "--skip-download".into(),
        "--no-simulate".into(),
        "--write-subs".into(),
        "--write-auto-subs".into(),
        "--sub-langs".into(),
        SUB_LANGS.into(),
        "--convert-subs".into(),
        "vtt".into(),
        "--no-playlist".into(),
        "--no-warnings".into(),
        "--newline".into(),
        "--no-cache-dir".into(),
    ];
    push_js_runtime(app, &mut args);
    args.extend([
        "-o".into(),
        out_tpl,
        "--print".into(),
        format!("{JSON_MARKER}%()j"),
        "--".into(),
        url.to_string(),
    ]);

    let outcome = run_ytdlp(app, args, "subs").await?;
    let meta = read_meta(&outcome.info, url);

    let (cues, lang, kind) = match subtitle::find_subtitle_file(&work_dir) {
        Some(path) => {
            let cues = subtitle::parse_file(&path).unwrap_or_default();
            let lang = subtitle::lang_from_filename(&path);
            let kind = classify_lang_kind(&outcome.info, lang.as_deref());
            (cues, lang, kind)
        }
        None => {
            // 区分「本来就没字幕」和「有字幕但下载失败」
            if has_any_subtitle_track(&outcome.info) {
                let avail = list_available_subs(&outcome.info);
                emit_log(
                    app,
                    &format!(
                        "⚠️ 视频有字幕轨（{}）但未下载成功，常见原因是 YouTube 限流（HTTP 429）。\
                         将改用本地 whisper 转写。",
                        avail
                    ),
                );
            } else {
                emit_log(app, "该视频没有字幕轨，将完全依赖本地 whisper");
            }
            (Vec::new(), None, None)
        }
    };

    let _ = std::fs::remove_dir_all(&work_dir);
    Ok((meta, cues, lang, kind))
}

/// 只解析 video_id，不做任何网络请求（用于先查缓存）。
///
/// 覆盖常见形态：
///   youtube.com/watch?v=ID
///   youtu.be/ID
///   youtube.com/shorts/ID
///   youtube.com/embed/ID
///   youtube.com/live/ID
pub fn parse_video_id(url: &str) -> Option<String> {
    let url = url.trim();

    // 常见 query 参数形态
    for key in ["v=", "/shorts/", "/embed/", "/live/", "/v/"] {
        if let Some(pos) = url.find(key) {
            let rest = &url[pos + key.len()..];
            let id: String = rest
                .chars()
                .take_while(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
                .collect();
            if id.len() >= 6 {
                return Some(id);
            }
        }
    }

    // youtu.be/ID
    if let Some(pos) = url.find("youtu.be/") {
        let rest = &url[pos + 9..];
        let id: String = rest
            .chars()
            .take_while(|c| c.is_ascii_alphanumeric() || *c == '-' || *c == '_')
            .collect();
        if id.len() >= 6 {
            return Some(id);
        }
    }

    None
}

// ---------------------------------------------------------------------------
// 读取已缓存内容
// ---------------------------------------------------------------------------

/// 从数据库读回某个内容的全部缓存（字幕 + 转写）。
/// 命中时**不发任何网络请求、不跑任何推理**。
pub fn load_cached_all(
    video_id: &str,
) -> Result<(db::CacheState, Vec<crate::models::SubtitleCue>, Vec<crate::models::SubtitleCue>), String>
{
    let paths = app_paths();
    let state = db::cache_state(&paths.db, video_id)?;

    let captions = if state.has_caption {
        db::load_caption_cues(&paths.db, video_id).unwrap_or_default()
    } else {
        Vec::new()
    };

    let transcript = if state.has_transcript {
        db::load_transcript(&paths.db, video_id, "refined").unwrap_or_default()
    } else {
        Vec::new()
    };

    Ok((state, captions, transcript))
}

/// 读取已经缓存过的字幕（旧接口，保留兼容）
pub fn load_cached(_app: &AppHandle, video_id: &str) -> Result<ExtractResult, String> {
    let paths = app_paths();
    let doc_path = paths.subtitles.join(video_id).join("cues.json");
    if !doc_path.exists() {
        return Err(format!("没有找到 {video_id} 的本地字幕缓存"));
    }
    let doc = subtitle::load_doc(&doc_path)?;
    Ok(ExtractResult::from_doc(doc))
}

// ---------------------------------------------------------------------------
// 工具函数
// ---------------------------------------------------------------------------

fn validate_url(url: &str) -> Result<&str, String> {
    let url = url.trim();
    if url.is_empty() {
        return Err("链接为空".to_string());
    }
    if !url.starts_with("http://") && !url.starts_with("https://") {
        return Err("请输入以 http:// 或 https:// 开头的完整链接".to_string());
    }
    Ok(url)
}

fn fresh_work_dir(work_root: &Path) -> Result<PathBuf, String> {
    let stamp = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0);
    let dir = work_root.join(format!("job-{stamp}"));
    std::fs::create_dir_all(&dir).map_err(|e| format!("建临时目录失败：{e}"))?;
    Ok(dir)
}

fn fmt_duration(sec: Option<f64>) -> String {
    match sec {
        Some(s) if s > 0.0 => {
            let m = (s / 60.0).floor() as i64;
            if m >= 60 {
                format!("{} 小时 {} 分", m / 60, m % 60)
            } else {
                format!("{m} 分钟")
            }
        }
        _ => "未知".to_string(),
    }
}

/// 从 info 里推断字幕是人工还是自动生成
fn classify_lang_kind(info: &serde_json::Value, lang: Option<&str>) -> Option<String> {
    let lang = lang?;
    let manual = info
        .get("subtitles")
        .and_then(|v| v.as_object())
        .map(|m| m.keys().any(|k| k.eq_ignore_ascii_case(lang)))
        .unwrap_or(false);
    if manual {
        Some("manual".to_string())
    } else {
        Some("auto".to_string())
    }
}

/// 列出这个视频实际有哪些字幕语种，用于没匹配到时的提示
fn list_available_subs(info: &serde_json::Value) -> String {
    let mut langs: Vec<String> = Vec::new();
    for key in ["subtitles", "automatic_captions"] {
        if let Some(map) = info.get(key).and_then(|v| v.as_object()) {
            for k in map.keys() {
                if !langs.iter().any(|x| x == k) {
                    langs.push(k.clone());
                }
            }
        }
    }
    langs.sort();
    let total = langs.len();
    let shown: Vec<String> = langs.into_iter().take(25).collect();
    if total > shown.len() {
        format!("{} …（共 {total} 种）", shown.join(", "))
    } else {
        shown.join(", ")
    }
}

/// sidecar 输出的字节流解码：先按 UTF-8，失败再按**这台电脑的系统代码页**（ANSI code page）。
///
/// 2026-10-18 以前失败时写死按 GBK 解：中文系统没问题，但意大利语 / 英语系统的本地编码是 Windows-1252，
/// 视频标题里的 è / à / ò 会被当成 GBK 解成乱码（非中文 Windows）。
fn decode_line(bytes: &[u8]) -> String {
    decode_line_with_acp(bytes, system_acp())
}

fn decode_line_with_acp(bytes: &[u8], acp: u32) -> String {
    let trimmed = strip_ansi(bytes);
    match std::str::from_utf8(&trimmed) {
        Ok(s) => s.to_string(),
        Err(_) => {
            let (cow, _, _) = encoding_for_acp(acp).decode(&trimmed);
            cow.into_owned()
        }
    }
}

/// Windows 代码页号 → encoding_rs 编码（只列常见的；认不出来按 Windows-1252，西欧系统最常见）
fn encoding_for_acp(acp: u32) -> &'static encoding_rs::Encoding {
    match acp {
        936 => encoding_rs::GBK,
        950 => encoding_rs::BIG5,
        932 => encoding_rs::SHIFT_JIS,
        949 => encoding_rs::EUC_KR,
        874 => encoding_rs::WINDOWS_874,
        1250..=1258 => encoding_rs::Encoding::for_label(format!("windows-{acp}").as_bytes())
            .unwrap_or(encoding_rs::WINDOWS_1252),
        _ => encoding_rs::WINDOWS_1252,
    }
}

#[cfg(windows)]
fn system_acp() -> u32 {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetACP() -> u32;
    }
    unsafe { GetACP() }
}
#[cfg(not(windows))]
fn system_acp() -> u32 {
    65001
}

#[cfg(test)]
mod decode_tests {
    use super::*;

    #[test]
    fn utf8_passes_through_on_any_system() {
        assert_eq!(decode_line_with_acp("Lezione 3 – Nicolò 中文".as_bytes(), 1252), "Lezione 3 – Nicolò 中文");
        assert_eq!(decode_line_with_acp("Lezione 3 – Nicolò 中文".as_bytes(), 936), "Lezione 3 – Nicolò 中文");
    }

    #[test]
    fn italian_system_decodes_cp1252() {
        // "Nicolò perché" 的 Windows-1252 字节：ò = 0xF2，é = 0xE9（不是合法 UTF-8）
        let bytes = b"Nicol\xf2 perch\xe9";
        assert_eq!(decode_line_with_acp(bytes, 1252), "Nicolò perché");
    }

    #[test]
    fn chinese_system_still_decodes_gbk() {
        let (gbk, _, _) = encoding_rs::GBK.encode("中文课程");
        assert_eq!(decode_line_with_acp(&gbk, 936), "中文课程");
    }

    #[test]
    fn ansi_colors_are_stripped() {
        assert_eq!(decode_line_with_acp(b"\x1b[0;32m[download]\x1b[0m 50%", 1252), "[download] 50%");
    }
}

/// 去掉 ANSI 颜色转义
fn strip_ansi(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == 0x1b && i + 1 < bytes.len() && bytes[i + 1] == b'[' {
            i += 2;
            while i < bytes.len() && !bytes[i].is_ascii_alphabetic() {
                i += 1;
            }
            i += 1;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    out
}

pub fn emit_log(app: &AppHandle, msg: &str) {
    let _ = app.emit("extract://log", msg.to_string());
}

fn emit_error(app: &AppHandle, msg: &str) {
    let _ = app.emit("extract://error", msg.to_string());
}
