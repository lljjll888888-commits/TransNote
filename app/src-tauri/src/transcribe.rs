//! 「字幕优先 + whisper 兜底」并行调度 —— P2 增强的核心
//!
//! 设计目标（来自实测的用户痛点）
//! --------------------------------
//! 1. **绝不重复转写。** 重新转写又慢又费电，
//!    用户实测一次分析烧掉 40+ 积分。本项目只要有过结果，第二次打开**零成本**。
//! 2. **有字幕就秒出。** 平台字幕是一次网络请求，秒级；whisper 是分钟级。
//!    两者并行，用户立刻能看到内容。
//! 3. **没字幕也有东西看。** whisper 边转边推，不是黑屏等 3 分钟。
//!
//! 时序
//! ----
//! ```text
//! 粘贴链接
//!   │
//!   ├─ 解析 video_id ──→ 查缓存
//!   │                      ├─ 全有  → 直接返回（0 网络 0 推理）
//!   │                      └─ 缺东西 → 继续
//!   │
//!   ├─ 分支 A（async，秒级）：yt-dlp 取元数据+字幕
//!   │        └─ 有字幕 → save_caption_cues → emit transcribe://captions
//!   │
//!   └─ 分支 B（后台线程，分钟级）：下音频 → whisper → save_transcript
//!            └─ 边转边 emit asr://message
//!                 └─ 完成 → emit transcribe://transcript
//! ```

use std::sync::atomic::Ordering;

use tauri::{AppHandle, Emitter};

use crate::models::SubtitleCue;
use crate::{app_paths, asr, busy_flag, db, download};

/// 返回给前端的初始快照
#[derive(Debug, Clone, serde::Serialize)]
pub struct StartResult {
    pub video_id: String,
    pub title: Option<String>,
    pub duration_sec: Option<f64>,
    pub webpage_url: String,

    /// 平台字幕
    pub caption_lang: Option<String>,
    pub caption_kind: Option<String>,
    pub captions: Vec<SubtitleCue>,
    /// 平台字幕的中文译文（与 captions 一一对应，未翻译时为 None）
    pub caption_translations: Vec<Option<String>>,
    pub caption_from_cache: bool,

    /// 本地转写
    pub transcript_lang: Option<String>,
    pub transcript: Vec<SubtitleCue>,
    /// 本地转写的中文译文
    pub transcript_translations: Vec<Option<String>>,
    pub transcript_from_cache: bool,
    /// 是否存在精校稿（refined）。false=当前是实时缓存稿，界面显示「未精校」
    pub transcript_refined: bool,
    pub transcript_done: bool,

    /// 说明这次到底做了什么，方便前端提示和排查
    pub actions: Vec<String>,
}

/// 从数据库读取某个来源的译文列表（与原文等长，缺失为 None）
///
/// ⚠️ 转写（transcript）必须带上**界面上正在显示的那一份稿子**的来源：
/// 精校与实时是同一张表的两套行（下标都从 0 开始），混着读会让译文串到别的句子上
/// （2026-09-30 用户截图：意大利语原文下面是完全无关的中文）。
fn load_translations(video_id: &str, source_kind: &str) -> Vec<Option<String>> {
    let paths = app_paths();
    let source = if source_kind == "caption" {
        String::new()
    } else {
        db::display_transcript_source(&paths.db, video_id)
    };
    db::load_with_translation(&paths.db, video_id, source_kind, &source)
        .map(|rows| rows.into_iter().map(|(_, t)| t).collect())
        .unwrap_or_default()
}

/// 同上，供 library_cmd.rs 的 open_cached 使用
pub fn load_translations_pub(video_id: &str, source_kind: &str) -> Vec<Option<String>> {
    load_translations(video_id, source_kind)
}

/// 入口：智能处理一个链接。
pub async fn start(app: AppHandle, url: String) -> Result<StartResult, String> {
    let url = url.trim().to_string();
    if url.is_empty() {
        return Err("链接为空".to_string());
    }
    if !url.starts_with("http://") && !url.starts_with("https://") {
        return Err("请输入以 http:// 或 https:// 开头的完整链接".to_string());
    }

    let busy = busy_flag();
    if busy.swap(true, Ordering::SeqCst) {
        return Err("已有任务正在进行，请等待完成".to_string());
    }

    let result = start_inner(&app, &url).await;
    if result.is_err() {
        busy.store(false, Ordering::SeqCst);
    }
    result
}

async fn start_inner(app: &AppHandle, url: &str) -> Result<StartResult, String> {
    let paths = app_paths();
    let mut actions: Vec<String> = Vec::new();

    // ---------- 0. 先查缓存 ----------
    let known_id = download::parse_video_id(url);

    let mut cached_captions: Vec<SubtitleCue> = Vec::new();
    let mut cached_transcript: Vec<SubtitleCue> = Vec::new();
    let mut title: Option<String> = None;
    let mut duration: Option<f64> = None;
    let mut webpage_url = url.to_string();
    let mut caption_lang: Option<String> = None;
    let mut caption_kind: Option<String> = None;
    let mut transcript_lang: Option<String> = None;
    let mut caption_from_cache = false;
    let mut transcript_from_cache = false;

    if let Some(id) = known_id.as_deref() {
        let (st, caps, tr) = download::load_cached_all(id)?;
        if st.exists {
            title = st.title.clone();
            duration = st.duration_sec;
            cached_captions = caps;
            cached_transcript = tr;
            caption_from_cache = st.has_caption;
            transcript_from_cache = st.has_transcript;
            transcript_lang = st.transcript_lang.clone();

            // ⚠️ webpage_url 必须从库里取回来。
            // CacheState 不含该字段，若不补，从缓存命中时它是用户输入的原始链接
            // （可能带额外参数），更糟的是「纯缓存命中」分支会把它当空值，
            // 导致后续「下载视频」拿不到地址。
            if let Some(u) = db::get_webpage_url(&paths.db, id) {
                if !u.is_empty() {
                    webpage_url = u;
                }
            }
            if caption_from_cache {
                actions.push(format!(
                    "平台字幕：命中缓存（{} 条，未联网）",
                    cached_captions.len()
                ));
            }
            if transcript_from_cache {
                actions.push(format!(
                    "本地转写：命中缓存（{} 段，未重新转写）",
                    cached_transcript.len()
                ));
            }
        }
    }

    // ---------- 1. 缓存全命中 → 直接返回 ----------
    let need_caption = !caption_from_cache;
    let need_transcript = !transcript_from_cache;

    if !need_caption && !need_transcript {
        busy_flag().store(false, Ordering::SeqCst);
        db::bump_updated_at(&paths.db, known_id.as_deref().unwrap_or("")).ok();
        return Ok(StartResult {
            video_id: known_id.clone().unwrap_or_default(),
            title,
            duration_sec: duration,
            webpage_url,
            caption_lang,
            caption_kind,
            caption_translations: load_translations(
                known_id.as_deref().unwrap_or(""),
                "caption",
            ),
            captions: cached_captions,
            caption_from_cache: true,
            transcript_lang,
            transcript_translations: load_translations(
                known_id.as_deref().unwrap_or(""),
                "transcript",
            ),
            transcript: cached_transcript,
            transcript_from_cache: true,
            transcript_done: true,
            // 缓存命中也要如实反映"是不是精校稿"：界面据此显示（缓存）/（精校），
            // 以及生成分析前要不要弹"基于未精校文本"的确认框。
            transcript_refined: crate::db::transcript_sources(
                &crate::app_paths().db,
                known_id.as_deref().unwrap_or(""),
            )
            .map(|v| v.iter().any(|(s, _)| s == "refined"))
            .unwrap_or(false),
            actions,
        });
    }

    // ---------- 2. 快路径：取元数据 + 平台字幕 ----------
    let mut video_id = known_id.clone().unwrap_or_default();

    if need_caption {
        emit_log(app, "① 正在获取视频信息与平台字幕（快路径）…");
        match download::fetch_captions(app, url).await {
            Ok((meta, cues, lang, kind)) => {
                video_id = meta.video_id.clone();
                title = meta.title.clone();
                duration = meta.duration_sec;
                webpage_url = meta.webpage_url.clone();
                caption_lang = lang.clone();
                caption_kind = kind.clone();

                if cues.is_empty() {
                    actions.push("平台字幕：无（详见日志）".to_string());
                    emit_log(app, "① 没有拿到平台字幕，将完全依赖本地 whisper");
                    // 记录一次「查过但没有」，避免下次重复请求网络
                    // ⚠️ webpage_url 必须存 —— 否则从缓存打开时无法下载视频
                    let _ = db::upsert_videometa(
                        &paths.db,
                        &video_id,
                        &db::MetaUpdate {
                            title: meta.title.clone(),
                            uploader: meta.uploader.clone(),
                            duration_sec: meta.duration_sec,
                            thumbnail: meta.thumbnail.clone(),
                            webpage_url: meta.webpage_url.clone(),
                            ..Default::default()
                        },
                    );
                } else {
                    let kind_label = match kind.as_deref() {
                        Some("manual") => "人工字幕",
                        Some("auto") => "自动生成字幕",
                        _ => "字幕",
                    };
                    actions.push(format!(
                        "平台字幕：{kind_label}，{} 条（{}）",
                        cues.len(),
                        lang.as_deref().unwrap_or("未知语种")
                    ));
                    emit_log(
                        app,
                        &format!(
                            "① 拿到平台字幕：{} 条（{kind_label}，{}）",
                            cues.len(),
                            lang.as_deref().unwrap_or("?")
                        ),
                    );

                    let _ = db::save_caption_cues(&paths.db, &video_id, &cues);
                    let _ = db::upsert_videometa(
                        &paths.db,
                        &video_id,
                        &db::MetaUpdate {
                            title: meta.title.clone(),
                            uploader: meta.uploader.clone(),
                            duration_sec: meta.duration_sec,
                            thumbnail: meta.thumbnail.clone(),
                            webpage_url: meta.webpage_url.clone(),
                            detected_lang: lang.clone(),
                            lang_kind: kind.clone(),
                            cue_count: cues.len(),
                            has_caption: true,
                            ..Default::default()
                        },
                    );

                    cached_captions = cues;
                    caption_from_cache = true;

                    // 立刻推给前端，用户此刻已经能读内容了
                    let _ = app.emit(
                        "transcribe://captions",
                        serde_json::json!({
                            "videoId": video_id,
                            "lang": caption_lang,
                            "kind": caption_kind,
                            "count": cached_captions.len(),
                        }),
                    );
                }
            }
            Err(e) => {
                emit_log(app, &format!("① 取字幕失败（不影响转写）：{e}"));
                actions.push(format!("平台字幕：获取失败（{e}）"));
            }
        }
    }

    // 如果快路径没拿到 video_id，就从链接里再取一次
    if video_id.is_empty() {
        if let Some(id) = download::parse_video_id(url) {
            video_id = id;
        }
    }
    if video_id.is_empty() {
        busy_flag().store(false, Ordering::SeqCst);
        return Err("无法从链接中识别视频 ID，无法继续".to_string());
    }

    // ---------- 3. 慢路径：后台转写 ----------
    let transcript_done = transcript_from_cache;

    if need_transcript {
        emit_log(app, "② 后台开始本地 whisper 转写（可以先去读字幕）…");
        actions.push("本地转写：已启动（后台进行中）".to_string());

        let app_bg = app.clone();
        let vid = video_id.clone();
        let url_owned = url.to_string();
        let db_path = paths.db.clone();

        tauri::async_runtime::spawn(async move {
            let outcome = run_transcription(&app_bg, &vid, &url_owned, &db_path).await;
            busy_flag().store(false, Ordering::SeqCst);

            match outcome {
                Ok((lang, count)) => {
                    let _ = app_bg.emit(
                        "transcribe://transcript",
                        serde_json::json!({
                            "videoId": vid,
                            "lang": lang,
                            "count": count,
                            "ok": true,
                        }),
                    );
                }
                Err(e) => {
                    let _ = app_bg.emit(
                        "transcribe://transcript",
                        serde_json::json!({
                            "videoId": vid,
                            "ok": false,
                            "error": e,
                        }),
                    );
                }
            }
        });
    } else {
        busy_flag().store(false, Ordering::SeqCst);
    }

    Ok(StartResult {
        video_id: video_id.clone(),
        title,
        duration_sec: duration,
        webpage_url,
        caption_lang,
        caption_kind,
        caption_translations: load_translations(&video_id, "caption"),
        captions: cached_captions,
        caption_from_cache,
        transcript_lang,
        transcript_translations: load_translations(&video_id, "transcript"),
        transcript: cached_transcript,
        transcript_from_cache,
        transcript_done,
        // 「字幕优先、转写随后」这条路径上，精校状态按库里实际有没有 refined 判断：
        // 界面据此显示（缓存）/（精校），生成分析前也可能弹"基于未精校文本"的确认框。
        transcript_refined: crate::db::transcript_sources(&crate::app_paths().db, &video_id)
            .map(|v| v.iter().any(|(s, _)| s == "refined"))
            .unwrap_or(false),
        actions,
    })
}

/// 后台任务：下音频 → whisper → 落库。返回 (语种, 段数)
async fn run_transcription(
    app: &AppHandle,
    video_id: &str,
    url: &str,
    db_path: &std::path::Path,
) -> Result<(Option<String>, usize), String> {
    // 复用已下载的音频，避免重复下载
    let paths = app_paths();
    let existing = paths.media.join(video_id);
    let audio_path = if let Ok(rd) = std::fs::read_dir(&existing) {
        rd.filter_map(|e| e.ok())
            .map(|e| e.path())
            .find(|p| {
                p.is_file()
                    && p.extension()
                        .and_then(|s| s.to_str())
                        .map(|e| {
                            matches!(
                                e.to_ascii_lowercase().as_str(),
                                "m4a" | "webm" | "mp3" | "opus" | "ogg" | "wav" | "aac" | "mp4"
                            )
                        })
                        .unwrap_or(false)
            })
    } else {
        None
    };

    let audio_path = match audio_path {
        Some(p) => {
            emit_log(app, &format!("② 复用已下载的音频：{}", p.display()));
            p.to_string_lossy().to_string()
        }
        None => {
            let dl = download::download_audio(app, url).await?;
            dl.audio_path
        }
    };

    // 同步调用转写（asr 模块内部已有互斥），并把结果收回来
    let (lang, segs, lang_prob) = asr::transcribe_blocking(app.clone(), audio_path.clone()).await?;

    // 落库前先把"连续一模一样的段"并掉（2026-09-30 用户截图：同一句连着 11 行）。
    // 为什么放在这里而不是 Python 那边：一是这一份才是界面显示的"精校稿"，
    // 二是合并要跟"下标连续"一起做（界面的跳转与标记都按 seg_index 走）。
    let segs = {
        let merged = crate::models::merge_identical_neighbors(&segs);
        if merged.len() != segs.len() {
            emit_log(
                app,
                &format!(
                    "⑤ 合并了 {} 条完全重复的段（{} → {} 段，whisper 在没听清的片段上会成串重复同一句）",
                    segs.len() - merged.len(),
                    segs.len(),
                    merged.len()
                ),
            );
        }
        merged
    };

    // 落库 —— 这是「永不重复转写」的关键一步
    db::save_transcript(db_path, video_id, "refined", &segs)?;
    // 语言置信度：分析页据此判断能否认定"源语言 == 目标语言"（见 record_cmd.rs 同款注释）
    if let Some(p) = lang_prob {
        let _ = crate::settings::set(
            db_path,
            &format!("langprob:{video_id}"),
            &format!("{p:.4}"),
        );
    }
    let _ = db::upsert_videometa(
        db_path,
        video_id,
        &db::MetaUpdate {
            webpage_url: url.to_string(),
            has_transcript: true,
            transcript_lang: lang.clone(),
            transcript_segs: segs.len(),
            asr_engine: Some("faster-whisper large-v3-turbo (int8)".to_string()),
            audio_path: Some(audio_path),
            ..Default::default()
        },
    );

    emit_log(
        app,
        &format!("② 转写完成并已存入数据库：{} 段（下次打开瞬时载入）", segs.len()),
    );

    // 转写后自动生成章节 / 自动翻译：都放在这一条公共路径上，
    // 这样"录音 / 文件分析 / 视频"三种入口的行为完全一致。
    crate::auto_chapters_after_transcribe(app, video_id);
    crate::auto_translate_after_transcribe(app, video_id, "transcript");

    Ok((lang, segs.len()))
}

fn emit_log(app: &AppHandle, msg: &str) {
    let _ = app.emit("extract://log", msg.to_string());
}
