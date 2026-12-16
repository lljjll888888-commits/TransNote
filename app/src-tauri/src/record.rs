//! P5：录音（麦克风采集 → WAV → 走同一条 whisper 转写 + NLLB 翻译链路）
//!
//! 设计要点
//! --------
//! 1. **复用现有链路**。录音只解决「音频从哪来」，转写、翻译、缓存、
//!    播放器全部沿用 P2–P4 的实现。所以 worker 里只要 start/stop 两个命令。
//! 2. **不重采样**。按设备原生采样率录（本机 WASAPI 只支持 48000），
//!    faster-whisper 用 PyAV 解码时会自动重采样到 16 kHz。
//! 3. **崩溃安全**。录音期间数据持续写入 WAV，进程异常退出也只会丢最后几秒。
//! 4. **录音中的状态单独管理**，不占用 `busy_flag`（那个是给转写/翻译的），
//!    因为录音可以和「翻译已录内容」并行。

use std::sync::atomic::Ordering;
use std::sync::{Mutex, OnceLock};

use tauri::AppHandle;

use crate::asr::{self, JobOutcome};

/// 当前录音会话（进程内单例）
#[derive(Debug, Clone, Default, serde::Serialize)]
pub struct RecordingState {
    pub active: bool,
    pub path: String,
    pub started_at_ms: u128,
    pub samplerate: u32,
    pub device: String,
    /// 录音归属的内容 id（时间戳生成，避免和视频 id 冲突）
    pub session_id: String,
    /// ASR worker 是否还活着。前端据此发现「录音途中后端进程挂了」并提示用户。
    pub worker_alive: bool,
    /// 是否处于暂停（暂停期间不写入音频）
    pub paused: bool,
    /// 已录制时长（毫秒，**不含暂停**）
    pub elapsed_ms: u128,
    /// 累计暂停毫秒数（仅用于展示）
    pub paused_ms: u128,
    /// 实时字幕用的模型别名（small / base / tiny）—— 显示在实时字幕条上，
    /// 让用户知道"现在这份草稿有多糙"。空 = 本轮没开实时字幕。
    pub live_model: String,
}

static RECORDING: OnceLock<Mutex<RecordingState>> = OnceLock::new();

/// 开始录音时那个 worker 的版本号（0 = 当前没有在录）。
///
/// worker 可能在录音途中死掉（用户关掉控制台窗口、Python 崩了……）。
/// 死掉后 `ensure_worker` 会悄悄重启一个新的，但**新 worker 不知道有人在录音**，
/// 于是状态会劈叉：Rust 以为在录、Python 说没录。用版本号比对就能发现这种情况。
static RECORDING_WORKER_VERSION: std::sync::atomic::AtomicU64 =
    std::sync::atomic::AtomicU64::new(0);

/// 是否处于暂停（录音期间有效）
static REC_PAUSED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
/// 暂停开始时刻（Unix ms）；0 = 当前没在暂停计时
static PAUSE_STARTED_MS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);
/// 累计暂停毫秒（已结算的部分）
static PAUSED_ACCUM_MS: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn now_ms() -> u128 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
}

/// 累计暂停毫秒（含正在进行中的那一段）
fn paused_ms_now() -> u128 {
    let accum = PAUSED_ACCUM_MS.load(Ordering::SeqCst) as u128;
    let started = PAUSE_STARTED_MS.load(Ordering::SeqCst) as u128;
    if started > 0 {
        accum + now_ms().saturating_sub(started)
    } else {
        accum
    }
}

fn reset_pause_tracking() {
    REC_PAUSED.store(false, Ordering::SeqCst);
    PAUSE_STARTED_MS.store(0, Ordering::SeqCst);
    PAUSED_ACCUM_MS.store(0, Ordering::SeqCst);
}

/// 结算当前这段暂停（暂停 → 继续，或暂停 → 停止时调用）
fn settle_pause() {
    let started = PAUSE_STARTED_MS.load(Ordering::SeqCst);
    if started > 0 {
        let delta = now_ms().saturating_sub(started as u128) as u64;
        PAUSED_ACCUM_MS.fetch_add(delta, Ordering::SeqCst);
        PAUSE_STARTED_MS.store(0, Ordering::SeqCst);
    }
}

fn slot() -> &'static Mutex<RecordingState> {
    RECORDING.get_or_init(|| Mutex::new(RecordingState::default()))
}

pub fn current() -> RecordingState {
    let mut st = slot().lock().map(|g| g.clone()).unwrap_or_default();
    // 只有正在录音时才关心 worker 死活：空闲时 worker 可能本来就没启动过，
    // 报 false 会让前端误判成「刚刚挂了」。
    st.worker_alive = if st.active { asr::worker_alive() } else { true };

    let paused_ms = paused_ms_now();
    st.paused = st.active && REC_PAUSED.load(Ordering::SeqCst);
    st.paused_ms = paused_ms;
    // 已录制时长 = 挂钟时间 - 累计暂停。暂停期间前端会冻住显示，
    // 所以这里即使继续按墙钟算，也不会跳变。
    st.elapsed_ms = if st.active && st.started_at_ms > 0 {
        now_ms()
            .saturating_sub(st.started_at_ms)
            .saturating_sub(paused_ms)
    } else {
        0
    };
    st
}

/// 清掉录音状态并返回被中断的会话 id（没在录就返回 None）。
fn clear_if_worker_changed() -> Option<String> {
    let started_on = RECORDING_WORKER_VERSION.load(std::sync::atomic::Ordering::SeqCst);
    if started_on == 0 {
        return None;
    }
    // 同一个 worker 还活着 → 正常在录，别动它
    if started_on == asr::worker_version() && asr::worker_alive() {
        return None;
    }

    RECORDING_WORKER_VERSION.store(0, std::sync::atomic::Ordering::SeqCst);
    let mut g = slot().lock().ok()?;
    if !g.active {
        return None;
    }
    let session = g.session_id.clone();
    g.active = false;
    Some(session)
}

/// 给被中断的 WAV 补上正确的头，让它至少能播。
///
/// 录音期间 writer 线程会不断把 data 大小写回文件头，所以正常停止时文件是好的；
/// 进程被杀时最后一块可能没写回，RIFF 头里的 size 会偏小或为 0。
/// 这里按实际文件长度重算两个 size 字段（RIFF 总长、data 块长）。
fn salvage_wav(path: &str) -> bool {
    use std::io::{Seek, SeekFrom, Write};

    let p = std::path::Path::new(path);
    if !p.is_file() {
        return false;
    }
    let Ok(total) = std::fs::metadata(p).map(|m| m.len()) else {
        return false;
    };
    if total <= 44 {
        return false;
    }
    let Ok(mut f) = std::fs::OpenOptions::new().write(true).open(p) else {
        return false;
    };

    let riff_size = (total - 8) as u32;
    let data_size = (total - 44) as u32;
    (|| -> std::io::Result<()> {
        f.seek(SeekFrom::Start(4))?;
        f.write_all(&riff_size.to_le_bytes())?;
        f.seek(SeekFrom::Start(40))?;
        f.write_all(&data_size.to_le_bytes())?;
        f.flush()
    })()
    .is_ok()
}

/// 从 WAV 头里读时长（秒）。抢救出来的文件用得上。
fn wav_duration_sec(path: &str) -> f64 {
    let Ok(bytes) = std::fs::read(path) else {
        return 0.0;
    };
    if bytes.len() < 44 {
        return 0.0;
    }
    let u32_at = |o: usize| -> u32 {
        u32::from_le_bytes([bytes[o], bytes[o + 1], bytes[o + 2], bytes[o + 3]])
    };
    let u16_at = |o: usize| -> u16 { u16::from_le_bytes([bytes[o], bytes[o + 1]]) };

    let channels = u16_at(22) as u32;
    let samplerate = u32_at(24);
    let bits = u16_at(34) as u32;
    let data_size = u32_at(40) as u64;

    let frame_bytes = (channels * bits / 8) as u64;
    if frame_bytes == 0 || samplerate == 0 {
        return 0.0;
    }
    (data_size / frame_bytes) as f64 / samplerate as f64
}

/// 列出录音输入设备（麦克风等）
pub async fn list_devices(app: AppHandle) -> Result<serde_json::Value, String> {
    asr::ensure_worker_public(&app)?;
    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;

    asr::send_job_command(
        &app,
        serde_json::json!({
            "id": job_id.to_string(),
            "cmd": "audio_devices",
        }),
    )?;

    match rx.recv().await {
        Some(JobOutcome::AudioDevices(v)) => Ok(v),
        Some(JobOutcome::Error(e, _)) => Err(e),
        Some(other) => Err(format!("枚举设备收到意外结果：{other:?}")),
        None => Err("设备枚举通道关闭".to_string()),
    }
}

/// 开始录音。返回会话信息。
pub async fn start(
    app: AppHandle,
    device: Option<i32>,
    channels: Option<u32>,
    session_id: Option<String>,
) -> Result<RecordingState, String> {
    // 上一次录音的 worker 死了吗？死了就先善后，不要卡住用户。
    if let Some(dead_session) = clear_if_worker_changed() {
        let wav = crate::record_session_dir(&dead_session)
            .join("recording.wav");
        let path = wav.to_string_lossy().to_string();
        let saved = salvage_wav(&path);
        emit_log(
            &app,
            &format!(
                "⚠️ 上一次录音被中断（worker 进程已退出），状态已重置。{}",
                if saved {
                    format!("已抢救文件：{path}")
                } else {
                    "但没有留下可用的音频文件".to_string()
                }
            ),
        );
    }

    {
        let g = slot().lock().map_err(|e| format!("锁失败：{e}"))?;
        if g.active {
            return Err("已经在录音中，请先停止".to_string());
        }
    }

    asr::ensure_worker_public(&app)?;
    let paths = crate::app_paths();

    // 录音文件放到 <保存目录>/<session_id>/recording.wav
    // 保存目录可以用设置页改（默认还是 data/media）
    let session = session_id.unwrap_or_else(|| {
        let ts = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_millis())
            .unwrap_or(0);
        format!("rec-{ts}")
    });

    let save_root = crate::record_save_dir(&paths.db, &paths.media);
    let dir = save_root.join(&session);
    std::fs::create_dir_all(&dir)
        .map_err(|e| format!("建录音目录失败 {}：{e}", dir.display()))?;
    let wav = dir.join("recording.wav");

    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;

    // 实时字幕模型与麦克风增益都来自设置页（改了下一轮录音就生效，不用重启程序）
    let db = &paths.db;
    let live_model = crate::settings::get(db, crate::settings::KEY_LIVE_MODEL)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| crate::settings::DEFAULT_LIVE_MODEL.to_string());
    let mic_gain = crate::settings::get(db, crate::settings::KEY_MIC_GAIN)
        .ok()
        .flatten()
        .and_then(|s| s.trim().parse::<f64>().ok())
        .unwrap_or(crate::settings::DEFAULT_MIC_GAIN);
    // 语音识别语言（auto 或语言码）：一并交给 worker，实时字幕与事后精校共用。
    // 钉死语言能大幅改善准确率 —— 见 settings.rs 的 KEY_ASR_LANG 注释。
    let asr_lang = crate::settings::asr_lang(db).unwrap_or_else(|| "auto".to_string());
    // 第二语言（可选）：语言课两种语言混着讲时用
    let asr_lang2 = crate::settings::asr_lang2(db).unwrap_or_else(|| "none".to_string());
    // 实时翻译子进程用哪个翻译模型（与批量翻译同一个设置）
    let mt_model = crate::settings::mt_model(db);
    // 「实时字幕频率」档位（用户 2026-10-04 要求）：决定实时那层多久重算一次窗口。
    // 为什么由设置决定而不是写死：实时字幕每轮都要把**整个窗口重听一遍**，
    // 所以"多久算一次"直接决定 CPU 占用（实测窗口约 10 秒时：
    // 每 1 秒一次 → 要 1.3 倍算力，小模型都只是勉强跟上；每 4 秒一次 → 1.0 倍，够跑 turbo）。
    let (live_step, live_model, live_glossary) = crate::settings::live_pace_params(db, &live_model);
    let asr_prompt = crate::settings::asr_prompt(db, "");

    asr::send_job_command(
        &app,
        serde_json::json!({
            "id": job_id.to_string(),
            "cmd": "record_start",
            "path": wav.to_string_lossy(),
            "device": device,
            "channels": channels.unwrap_or(1),
            "live_model": live_model,
            "mic_gain": mic_gain,
            "asr_lang": asr_lang,
            "asr_lang2": asr_lang2,
            "mt_model": mt_model,
            // 实时那层的调度与术语提示
            "live_step": live_step,
            "live_glossary": live_glossary,
            "initial_prompt": asr_prompt,
        }),
    )?;

    match rx.recv().await {
        Some(JobOutcome::RecordStarted { samplerate, device: dev, live_model: lm }) => {
            let started = std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map(|d| d.as_millis())
                .unwrap_or(0);

            let st = RecordingState {
                active: true,
                path: wav.to_string_lossy().to_string(),
                started_at_ms: started,
                samplerate,
                device: dev,
                session_id: session.clone(),
                worker_alive: true,
                paused: false,
                elapsed_ms: 0,
                paused_ms: 0,
                live_model: lm,
            };

            // 新一轮录音：暂停计时清零
            reset_pause_tracking();

            crate::notify::notify(&app, crate::notify::RecEvent::Started, &st.device, None);

            if let Ok(mut g) = slot().lock() {
                *g = st.clone();
            }
            // 记下「这一轮录音挂在哪个 worker 上」，用于识别中途死掉的情况
            RECORDING_WORKER_VERSION.store(asr::worker_version(), std::sync::atomic::Ordering::SeqCst);

            // 在数据库里登记一条记录（标题先占位，转写完成后可改）
            let _ = crate::db::upsert_videometa(
                &paths.db,
                &session,
                &crate::db::MetaUpdate {
                    title: Some(format!(
                        "录音 {}",
                        chrono_like_now()
                    )),
                    webpage_url: format!("local://{session}"),
                    ..Default::default()
                },
            );

            Ok(st)
        }
        Some(JobOutcome::Error(e, _)) => {
            // ⚠️ 2026-09：失败时**把刚建的空目录删掉**。
            // 为什么：worker 是在建好目录之后才去开设备的，一旦开不了（设备被拔、
            // 索引变了、被独占）就只剩一个空目录留在录音库里 —— 用户看到的是
            // "录了但什么都没有"，我们也只能靠这个空目录倒推。
            // 顺带把"目录里为什么没有文件"写进日志，下次有据可查。
            let _ = std::fs::remove_dir_all(&dir);
            emit_log(
                &app,
                &format!("录音启动失败（未产生任何文件，已清理空目录）：{e}"),
            );
            Err(e)
        }
        Some(other) => {
            let _ = std::fs::remove_dir_all(&dir);
            Err(format!("开始录音收到意外结果：{other:?}"))
        }
        None => {
            let _ = std::fs::remove_dir_all(&dir);
            Err("录音启动通道关闭".to_string())
        }
    }
}

/// 暂停录音（临时暂停，**不结束**本次录音，文件保持打开且只有这一个文件）
pub async fn pause(app: AppHandle) -> Result<RecordingState, String> {
    if let Some(dead) = clear_if_worker_changed() {
        let _ = dead;
        return Err("录音已中断：ASR worker 进程意外退出".to_string());
    }
    if !current().active {
        return Err("当前没有在录音".to_string());
    }
    if REC_PAUSED.load(Ordering::SeqCst) {
        // 幂等：已经在暂停就不报错，直接回当前状态
        return Ok(current());
    }

    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;
    asr::send_job_command(
        &app,
        serde_json::json!({ "id": job_id.to_string(), "cmd": "record_pause" }),
    )?;

    match rx.recv().await {
        Some(JobOutcome::RecordPaused(_)) => {}
        Some(JobOutcome::Error(e, _)) => return Err(e),
        Some(other) => return Err(format!("暂停录音收到意外结果：{other:?}")),
        None => return Err("暂停录音通道关闭".to_string()),
    }

    // 先记开始时刻再置标志，保证 elapsed 计算不会把这段算进去
    PAUSE_STARTED_MS.store(now_ms() as u64, Ordering::SeqCst);
    REC_PAUSED.store(true, Ordering::SeqCst);
    emit_log(&app, "录音已暂停（本次录音不会结束，继续后会写入同一个文件）");
    crate::notify::notify(&app, crate::notify::RecEvent::Paused, "", None);
    Ok(current())
}

/// 继续录音（写回同一个文件）
pub async fn resume(app: AppHandle) -> Result<RecordingState, String> {
    if let Some(dead) = clear_if_worker_changed() {
        let _ = dead;
        return Err("录音已中断：ASR worker 进程意外退出".to_string());
    }
    if !current().active {
        return Err("当前没有在录音".to_string());
    }
    if !REC_PAUSED.load(Ordering::SeqCst) {
        return Ok(current());
    }

    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;
    asr::send_job_command(
        &app,
        serde_json::json!({ "id": job_id.to_string(), "cmd": "record_resume" }),
    )?;

    match rx.recv().await {
        Some(JobOutcome::RecordResumed(_)) => {}
        Some(JobOutcome::Error(e, _)) => return Err(e),
        Some(other) => return Err(format!("继续录音收到意外结果：{other:?}")),
        None => return Err("继续录音通道关闭".to_string()),
    }

    settle_pause();
    REC_PAUSED.store(false, Ordering::SeqCst);
    emit_log(&app, "录音已继续");
    crate::notify::notify(&app, crate::notify::RecEvent::Resumed, "", None);
    Ok(current())
}

/// 取消录音：中止本次录音并**丢弃**录制内容。
///
/// 与 `stop` 的区别：stop = 结束并保存 + 自动转写；cancel = 结束并删除文件 + 不留记录。
/// 已经写进数据库的那条占位记录也会一并删掉，避免留下"空的录音"。
pub async fn cancel(app: AppHandle) -> Result<serde_json::Value, String> {
    if let Some(dead_session) = clear_if_worker_changed() {
        // worker 已经死了：录音早断了，直接把残留文件与记录清掉
        let dir = crate::record_session_dir(&dead_session);
        let _ = std::fs::remove_dir_all(&dir);
        let paths = crate::app_paths();
        let _ = crate::db::delete_content(&paths.db, &dead_session);
        return Ok(serde_json::json!({ "sessionId": dead_session, "discarded": true }));
    }

    let session = {
        let g = slot().lock().map_err(|e| format!("锁失败：{e}"))?;
        if !g.active {
            return Err("当前没有在录音".to_string());
        }
        g.session_id.clone()
    };

    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;
    asr::send_job_command(
        &app,
        serde_json::json!({ "id": job_id.to_string(), "cmd": "record_cancel" }),
    )?;

    match rx.recv().await {
        Some(JobOutcome::RecordCancelled(_)) => {}
        Some(JobOutcome::Error(e, _)) => return Err(e),
        Some(other) => return Err(format!("取消录音收到意外结果：{other:?}")),
        None => return Err("取消录音通道关闭".to_string()),
    }

    // worker 已删掉 wav；这里再兜底把整个目录与数据库记录清掉
    let paths = crate::app_paths();
    let dir = crate::record_session_dir(&session);
    if dir.is_dir() {
        let _ = std::fs::remove_dir_all(&dir);
    }
    let _ = crate::db::delete_content(&paths.db, &session);

    reset_pause_tracking();
    RECORDING_WORKER_VERSION.store(0, Ordering::SeqCst);
    if let Ok(mut g) = slot().lock() {
        *g = RecordingState::default();
    }
    emit_log(&app, "已取消本次录音，录制内容已丢弃");
    crate::notify::notify(&app, crate::notify::RecEvent::Cancelled, "", None);

    Ok(serde_json::json!({ "sessionId": session, "discarded": true }))
}

/// 停止录音，返回音频路径与时长
pub async fn stop(app: AppHandle) -> Result<serde_json::Value, String> {
    // 停止（哪怕是暂停状态下直接停）都要把暂停计时结算掉，否则下一轮会带上脏数据
    settle_pause();
    REC_PAUSED.store(false, Ordering::SeqCst);
    // 录音途中 worker 死了 → 别再往坏管道里写，直接善后并把结果告诉用户
    if let Some(dead_session) = clear_if_worker_changed() {
        let wav = crate::record_session_dir(&dead_session)
            .join("recording.wav");
        let path = wav.to_string_lossy().to_string();
        if salvage_wav(&path) {
            let duration = wav_duration_sec(&path);
            emit_log(
                &app,
                &format!("⚠️ 录音过程中 worker 进程退出，已抢救出音频：{path}"),
            );
            return Ok(serde_json::json!({
                "sessionId": dead_session,
                "path": path,
                "durationSec": duration,
                "samplerate": 0,
                "device": "",
                "recovered": true,
            }));
        }
        // 已经 clear_if_worker_changed() 清过状态了，这里只要再确认一次 active 落回 false
        let mut g = slot().lock().map_err(|e| format!("锁失败：{e}"))?;
        g.active = false;
        return Err("录音已中断：ASR worker 进程意外退出，且没有留下可用的音频".to_string());
    }

    {
        let g = slot().lock().map_err(|e| format!("锁失败：{e}"))?;
        if !g.active {
            return Err("当前没有在录音".to_string());
        }
    }

    let job_id = asr::next_job_id()?;
    let mut rx = asr::register_job_waiter(job_id)?;

    // 写命令失败（管道断了）说明 worker 刚死 —— 也走善后逻辑，别把状态留成 active
    if let Err(e) = asr::send_job_command(
        &app,
        serde_json::json!({
            "id": job_id.to_string(),
            "cmd": "record_stop",
        }),
    ) {
        let session = {
            let mut g = slot().lock().map_err(|err| format!("锁失败：{err}"))?;
            let s = g.session_id.clone();
            g.active = false;
            s
        };
        RECORDING_WORKER_VERSION.store(0, std::sync::atomic::Ordering::SeqCst);
        let wav = crate::app_paths()
            .media
            .join(&session)
            .join("recording.wav");
        let path = wav.to_string_lossy().to_string();
        if salvage_wav(&path) {
            emit_log(
                &app,
                &format!("⚠️ 停止录音时 worker 已退出（{e}），已抢救出音频：{path}"),
            );
            return Ok(serde_json::json!({
                "sessionId": session,
                "path": path,
                "durationSec": wav_duration_sec(&path),
                "samplerate": 0,
                "device": "",
                "recovered": true,
            }));
        }
        return Err(format!("停止录音失败（worker 已退出）：{e}"));
    }

    let result = match rx.recv().await {
        Some(JobOutcome::RecordStopped(v)) => v,
        Some(JobOutcome::Error(e, _)) => {
            if let Ok(mut g) = slot().lock() {
                g.active = false;
            }
            RECORDING_WORKER_VERSION.store(0, std::sync::atomic::Ordering::SeqCst);
            return Err(e);
        }
        Some(other) => {
            return Err(format!("停止录音收到意外结果：{other:?}"));
        }
        None => return Err("录音停止通道关闭".to_string()),
    };

    RECORDING_WORKER_VERSION.store(0, std::sync::atomic::Ordering::SeqCst);
    let session = {
        let mut g = slot().lock().map_err(|e| format!("锁失败：{e}"))?;
        g.active = false;
        g.session_id.clone()
    };

    let duration = result
        .get("duration_sec")
        .and_then(|v| v.as_f64())
        .unwrap_or(0.0);

    // 更新数据库里的时长
    let paths = crate::app_paths();
    let _ = crate::db::upsert_videometa(
        &paths.db,
        &session,
        &crate::db::MetaUpdate {
            duration_sec: Some(duration),
            ..Default::default()
        },
    );

    emit_log(&app, &format!("录音已保存：{duration:.1} 秒"));
    crate::notify::notify(&app, crate::notify::RecEvent::Stopped, "", Some(duration));

    Ok(serde_json::json!({
        "sessionId": session,
        "path": result.get("path").and_then(|v| v.as_str()).unwrap_or(""),
        "durationSec": duration,
        "samplerate": result.get("samplerate").and_then(|v| v.as_u64()).unwrap_or(0),
        "device": result.get("device").and_then(|v| v.as_str()).unwrap_or(""),
    }))
}

/// 录音状态（前端轮询计时用）
pub fn status() -> RecordingState {
    current()
}

/// 简易时间戳（不引入 chrono）：YYYY-MM-DD HH:MM
///
/// `pub(crate)`：文件分析的条目命名规则要和录音**完全一致**（只有前缀不同），
/// 所以直接复用这一个实现，避免两处各写一份慢慢跑偏。
pub(crate) fn chrono_like_now() -> String {
    // 用户 2026-10-08：这里以前返回 **UTC**，而所有调用方都当"本地时间"用
    // （导出文件头、界面「更新于」、日志文件名…）—— 用户在 UTC+2，于是处处差 2 小时 ❌。
    // 改成直接问 Windows 要**本地时间**：不引入新依赖（系统自带的 GetLocalTime），
    // 夏令时也自动正确处理 ✅。万一拿不到，退回原来的 UTC 算法，绝不返回空串。
    if let Some(s) = local_time_win() {
        return format!(
            "{:04}-{:02}-{:02} {:02}:{:02}",
            s.year, s.month, s.day, s.hour, s.minute
        );
    }
    let secs = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs() as i64)
        .unwrap_or(0);
    let days = secs.div_euclid(86_400);
    let rem = secs.rem_euclid(86_400);
    let (h, m) = (rem / 3600, (rem % 3600) / 60);
    let (y, mo, d) = civil_from_days(days);
    format!("{y:04}-{mo:02}-{d:02} {h:02}:{m:02}")
}

/// `SYSTEMTIME`（Win32）。字段顺序/类型必须与系统一致，否则读出来是乱的。
#[repr(C)]
#[derive(Default)]
struct WinSystemTime {
    year: u16,
    month: u16,
    day_of_week: u16,
    day: u16,
    hour: u16,
    minute: u16,
    second: u16,
    milliseconds: u16,
}

#[link(name = "kernel32")]
extern "system" {
    fn GetLocalTime(lp_system_time: *mut WinSystemTime);
}

/// 取本机**本地**时间；失败返回 None（调用方退回 UTC 算法）。
fn local_time_win() -> Option<WinSystemTime> {
    let mut st = WinSystemTime::default();
    unsafe {
        GetLocalTime(&mut st);
    }
    if st.year == 0 {
        None
    } else {
        Some(st)
    }
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719_468;
    let era = if z >= 0 { z } else { z - 146_096 } / 146_097;
    let doe = z - era * 146_097;
    let yoe = (doe - doe / 1460 + doe / 36_524 - doe / 146_096) / 365;
    let y = yoe + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = (doy - (153 * mp + 2) / 5 + 1) as u32;
    let m = if mp < 10 { mp + 3 } else { mp - 9 } as u32;
    (if m <= 2 { y + 1 } else { y }, m, d)
}

fn emit_log(app: &AppHandle, msg: &str) {
    use tauri::Emitter;
    let _ = app.emit("extract://log", msg.to_string());
}
