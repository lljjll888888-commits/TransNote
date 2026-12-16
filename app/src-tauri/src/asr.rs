//! ASR 子系统：管理 Python ASR worker 常驻进程
//!
//! 架构
//! ----
//!   Rust ──(spawn)──> python.exe runtime/asr_worker.py
//!          stdin  : JSON 行（命令）
//!          stdout : JSON 行（事件）──> 转发为 Tauri event 给前端
//!          stderr : 纯日志 ──────────> 转发为日志事件
//!
//! 为什么用原始 std::process 而不是 tauri-plugin-shell：
//!   worker 是固定路径、需要长期持有的进程，且要能**写 stdin** 下发任务。
//!   直接持有 Child 的 stdin/stdout 最直接。

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Stdio};
use std::sync::atomic::Ordering;
use std::sync::{Arc, Mutex, OnceLock};

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Emitter};

use crate::{app_paths, busy_flag};

// ---------------------------------------------------------------------------
// 全局 worker 状态
// ---------------------------------------------------------------------------

struct Worker {
    child: Child,
    stdin: ChildStdin,
    next_id: u64,
}

static WORKER: OnceLock<Arc<Mutex<Option<Worker>>>> = OnceLock::new();
static WORKER_VERSION: std::sync::atomic::AtomicU64 = std::sync::atomic::AtomicU64::new(0);

fn worker_slot() -> &'static Arc<Mutex<Option<Worker>>> {
    WORKER.get_or_init(|| Arc::new(Mutex::new(None)))
}

/// 当前 worker 的版本号；0 表示从未启动过。
pub fn worker_version() -> u64 {
    WORKER_VERSION.load(Ordering::SeqCst)
}

// ---------------------------------------------------------------------------
// worker 发来的消息
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AsrMessage {
    #[serde(default)]
    pub id: Option<String>,
    #[serde(rename = "type")]
    pub kind: String,
    #[serde(default)]
    pub message: Option<String>,
    #[serde(default)]
    pub stage: Option<String>,
    #[serde(default)]
    pub pct: Option<f64>,
    /// 分块精校：本段在**文件内**的绝对结束位置（毫秒）。
    /// ⚠️ 必须在这里登记 —— 结构体是逐字段解析的，没登记的字段会被 serde **静默丢掉**
    /// （2026-10-08 踩过：worker 已经在发 abs_end_ms，前端却一直收不到，进度条自然不动）。
    #[serde(default)]
    pub abs_end_ms: Option<i64>,
    /// 整份文件的总长（毫秒）。分块精校时 `duration_sec` 只是**这一块**的长度，
    /// 文件分析的总进度条要靠它当分母（导入的文件库里没有时长，2026-10-14 用户报
    /// "进度条满一下又归零"——那是在用块内 pct 画总进度）。同上，必须登记才不会被丢。
    #[serde(default)]
    pub file_ms: Option<i64>,
    #[serde(default)]
    pub index: Option<usize>,
    #[serde(default)]
    pub start_ms: Option<i64>,
    #[serde(default)]
    pub end_ms: Option<i64>,
    #[serde(default)]
    pub text: Option<String>,
    #[serde(default)]
    pub language: Option<String>,
    #[serde(default)]
    pub language_probability: Option<f64>,
    #[serde(default)]
    pub duration_sec: Option<f64>,
    #[serde(default)]
    pub elapsed_sec: Option<f64>,
    #[serde(default)]
    pub speed_x: Option<f64>,
    #[serde(default)]
    pub segments: Option<usize>,
    #[serde(default)]
    pub segments_done: Option<usize>,
    #[serde(default)]
    pub detail: Option<String>,
    #[serde(default)]
    pub kind_detail: Option<String>,

    // ---- 翻译相关（translate 命令的响应）----
    /// 译文列表
    #[serde(default)]
    pub texts: Option<Vec<String>>,
    /// 源语言
    #[serde(default)]
    pub source: Option<String>,
    /// 目标语言
    #[serde(default)]
    pub target: Option<String>,
    /// 已处理段数
    #[serde(default)]
    pub done: Option<usize>,
    /// 翻译进度：总段数
    #[serde(default)]
    pub total: Option<usize>,

    // ---- 录音相关（record_* 命令的响应）----
    /// 是否处于暂停（record_status / record_paused / record_resumed）
    #[serde(default)]
    pub paused: Option<bool>,
    /// 累计暂停秒数（不计入最终音频时长）
    #[serde(default)]
    pub paused_sec: Option<f64>,

    // ---- 录音相关（P5）----
    /// 已录时长（秒）
    #[serde(default)]
    pub elapsed: Option<f64>,
    /// 设备列表
    #[serde(default)]
    pub devices: Option<Vec<serde_json::Value>>,
    /// 默认设备索引
    #[serde(default)]
    pub default_index: Option<i32>,
    /// 是否正在录音
    #[serde(default)]
    pub active: Option<bool>,
    /// 音频文件路径
    #[serde(default)]
    pub path: Option<String>,
    /// 采样率
    #[serde(default)]
    pub samplerate: Option<u64>,
    /// 设备名
    #[serde(default)]
    pub device: Option<String>,
    /// 实时字幕模型别名（worker 的 record_started 里叫 liveModel）
    #[serde(default, rename = "liveModel")]
    pub live_model: Option<String>,

    // ---- 实时字幕 / 实时译文的旁路字段 ----
    //
    // ⚠️⚠️ 这两个字段曾经**漏掉过**，后果很严重，务必看完再动：
    // worker 发的 `live_level` 里带 `rms`，但本结构没有对应字段 —— serde 默认
    // **丢弃未知字段**，而这个结构是要**再序列化**后 emit 给前端的，
    // 于是前端拿到的 `rms` 永远是 undefined → `?? 0`。
    // 结果：电平条永远不动，且每秒都被判定成"静音"，
    // 5 秒后界面弹出「已静音 N 秒（老师休息？麦克风没收到声音）」——
    // 用户以为麦克风坏了，其实录音与转写完全正常（真机上录音里 peak=15916、
    // 转写出了完整意大利语，界面却一直说"没收到声音"）。
    //
    // 同理 `live_translation` 的 `zh`：字段缺失 → 实时中文译文永远不显示。
    //
    // 教训：worker 与前端之间的**每一个**字段都必须在这里登记，
    // 否则会被静默吃掉。回归测试见本文件底部 `worker_field_tests`。
    /// 实时麦克风电平（worker 每秒发一次）：均方根，int16 量纲（0~32767）
    #[serde(default)]
    pub rms: Option<f64>,
    /// 实时麦克风电平：这一秒的峰值（int16 量纲）
    #[serde(default)]
    pub peak: Option<i64>,
    /// 实时中文译文（`live_translation`：与字幕同 index 配对）
    #[serde(default)]
    pub zh: Option<String>,
    /// 实时字幕所用模型（`live_ready`）
    #[serde(default)]
    pub model: Option<String>,

    /// **未登记的字段原样保留**。
    ///
    /// 为什么要留这一手：这个结构是"worker → Rust → 前端"的中转站，
    /// 而 serde 默认**丢弃**没有对应字段的键。也就是说只要有人给 worker 加了新字段
    /// 却忘了在这里登记，前端就会永远拿到 undefined —— 而且**完全不报错**
    /// （`rms` 那次就是这么丢掉一整个"麦克风电平"功能的）。
    /// 用 `flatten` 兜住之后，漏登记的字段至少还能原样传到前端，
    /// 不会静默消失；显式登记的字段仍然享有类型检查。
    #[serde(flatten)]
    pub extra: serde_json::Map<String, serde_json::Value>,
}

// ---------------------------------------------------------------------------
// worker 生命周期
// ---------------------------------------------------------------------------

/// 项目用的 python.exe：**发货包里的独立 Python 优先**，其次开发机的 venv。
///
/// 为什么（2026-10-15 查出的发货致命问题）：venv 不是可搬走的 —— `venv\pyvenv.cfg` 写死了
/// `home = C:\Users\<作者>\AppData\Local\Programs\Python\Python312`，`venv\Scripts\python.exe`
/// 只是个转发器，标准库也在那个 home 里。打包只拷 venv，到别人电脑上就是"找不到 Python"，
/// 转写 / 实时字幕 / 翻译全挂。现在打包脚本带一份独立 Python（`runtime\python\`，含 site-packages），
/// 这里优先用它；开发机上没有它，就照旧用 venv。所有调 Python 的地方都必须走这里。
pub fn python_exe() -> Result<PathBuf, String> {
    let paths = app_paths();
    let candidates = [
        paths.runtime.join("python").join("python.exe"),
        paths.runtime.join("venv").join("Scripts").join("python.exe"),
        paths.runtime.join("venv").join("bin").join("python"),
    ];
    for c in candidates {
        if c.exists() {
            return Ok(c);
        }
    }
    Err(format!(
        "找不到 ASR 运行环境。请先运行：\n  powershell -ExecutionPolicy Bypass -File scripts\\setup-python.ps1\n（期望路径：{}）",
        paths.runtime.join("venv").join("Scripts").join("python.exe").display()
    ))
}

fn worker_script() -> Result<PathBuf, String> {
    let paths = app_paths();
    let script = paths.runtime.join("asr_worker.py");
    if !script.exists() {
        return Err(format!("找不到 ASR worker 脚本：{}", script.display()));
    }
    Ok(script)
}

/// 确保 worker 已启动。转写/翻译/录音都先调它。
pub fn ensure_worker_public(app: &AppHandle) -> Result<(), String> {
    ensure_worker(app)
}

/// 确保 worker 已启动，返回可用的 stdin
fn ensure_worker(app: &AppHandle) -> Result<(), String> {
    let slot = worker_slot();
    let mut guard = slot.lock().map_err(|e| format!("锁失败：{e}"))?;

    // 已有存活进程就直接复用
    if let Some(w) = guard.as_mut() {
        match w.child.try_wait() {
            Ok(None) => return Ok(()),
            Ok(Some(_)) | Err(_) => {
                crate::asr::emit_log(app, "ASR worker 已退出，重新启动");
                *guard = None;
            }
        }
    }

    let python = python_exe()?;
    let script = worker_script()?;
    let paths = app_paths();

    // 关键：强制 Python 走 UTF-8。
    // 项目路径可能含中文（例：D:\课程\...），而 Windows 默认 ANSI
    // 代码页会让路径里的非 ASCII 字节变成非法代理字符，导致模型下载崩溃。
    //
    // ℹ️ 关于「模型必须放纯 ASCII 路径」：这条限制**已经被绕过**。
    // sentencepiece 的 C++ 层确实打不开含中文的路径，但 asr_worker.py 里
    // `_patch_sentencepiece_unicode_paths()` 会在失败时改成从内存加载
    // （LoadFromSerializedProto），所以模型现在可以放在项目内的
    // `data/models/`（哪怕整个项目路径含中文）。
    // NLLB 用的是 fast tokenizer（读 tokenizer.json），本来就不受影响；
    // 只有 M2M100 走 sentencepiece，才需要那个补丁。
    let models_dir = paths.models.clone();
    let _ = std::fs::create_dir_all(&models_dir);

    // 统一入口：不弹黑窗 + 钉死 UTF-8（见 chat::python_command 的说明）。
    // ⚠️ 别改回 `Command::new(&python)` —— 少了 CREATE_NO_WINDOW 与那两个环境变量，
    //    录音会莫名坏掉、中文协议消息会变乱码（`verify_chat_upload_text.py` 有静态检查）。
    let mut cmd = crate::chat::python_command(&python);
    cmd.arg("-u") // 关掉 Python 输出缓冲，否则协议消息会卡住
        .arg(&script)
        .env("HF_HOME", &models_dir)
        .env("TN_MODELS_DIR", &models_dir)
        .env("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动 ASR worker 失败（{}）：{e}", python.display()))?;

    let stdin = child.stdin.take().ok_or("无法获取 worker stdin")?;
    let stdout = child.stdout.take().ok_or("无法获取 worker stdout")?;
    let stderr = child.stderr.take().ok_or("无法获取 worker stderr")?;

    // stdout 读取线程：解析协议消息并转发给前端
    let app_out = app.clone();
    std::thread::spawn(move || {
        let reader = BufReader::new(stdout);
        for line in reader.lines() {
            let Ok(line) = line else { break };
            let line = line.trim().to_string();
            if line.is_empty() {
                continue;
            }
            match serde_json::from_str::<AsrMessage>(&line) {
                Ok(msg) => forward_message(&app_out, msg),
                Err(e) => emit_log(&app_out, &format!("worker 输出解析失败：{e} | 原文：{line}")),
            }
        }
        emit_log(&app_out, "ASR worker stdout 已关闭");
    });

    // stderr 读取线程：纯日志
    //
    // ⚠️ 2026-09 起**同时落盘**。为什么：用户报"麦克风收不到声音"，
    // 而唯一的证据（worker 的报错原文）只发给了界面日志 —— 关掉窗口就没了，
    // 结果只能靠"目录建了、WAV 没生成"这种间接痕迹去猜。
    // 日志文件放 `<工作目录>\logs\worker-YYYYMMDD.log`，按天分文件、只追加。
    let app_err = app.clone();
    std::thread::spawn(move || {
        let reader = BufReader::new(stderr);
        let mut sink = crate::open_daily_log("worker");
        for line in reader.lines() {
            let Ok(line) = line else { break };
            emit_log(&app_err, &format!("[asr] {line}"));
            if let Some(f) = sink.as_mut() {
                use std::io::Write;
                let _ = writeln!(f, "{line}");
                let _ = f.flush(); // 崩溃/被杀也要留下最后一行
            }
        }
    });

    *guard = Some(Worker {
        child,
        stdin,
        next_id: 1,
    });
    // 每次 spawn 递增一次。用来判断「当前这个 worker 是不是我操作时那一个」——
    // worker 死掉自动重启后编号会变，上层据此识别并清理过期状态（见 record.rs）。
    WORKER_VERSION.fetch_add(1, Ordering::SeqCst);

    Ok(())
}

/// 检查 worker 是否还活着。若已退出，清空槽位（下次调用会自动重启）并返回 false。
///
/// 用途：用户关掉控制台窗口 / Python 崩了之后，必须让上层知道
/// 「你操作的那个 worker 已经不在了」，否则状态会永远卡住。
pub fn worker_alive() -> bool {
    let slot = worker_slot();
    let Ok(mut guard) = slot.lock() else {
        return false;
    };
    let Some(w) = guard.as_mut() else {
        return false;
    };
    match w.child.try_wait() {
        Ok(None) => true,
        Ok(Some(_)) | Err(_) => {
            *guard = None;
            false
        }
    }
}

/// 把 worker 消息分类转发给前端，并维护 job 的累积状态与等待者。
fn forward_message(app: &AppHandle, msg: AsrMessage) {
    // 实时字幕是旁路流：它也有 id/index 字段，但那不是 job。
    // 必须在这里先短路掉，否则会被下面的 job 逻辑误当成某个任务的 segment
    // （它的 id 是时间戳，解析出来会污染 job_segments 表）。
    if matches!(
        msg.kind.as_str(),
        "live_segment"
            | "live_ready"
            | "live_error"
            | "live_partial"
            | "live_level"
            | "live_translation"
            | "live_xlate_ready"
    ) {
        let _ = app.emit("asr://message", msg);
        return;
    }

    if let Some(job_num) = job_num_of(&msg) {
        match msg.kind.as_str() {
            "segment" => {
                if let Ok(mut map) = job_segments().lock() {
                    let bucket = map.entry(job_num).or_default();
                    bucket.push(crate::models::SubtitleCue {
                        index: msg.index.unwrap_or(bucket.len()),
                        start_ms: msg.start_ms.unwrap_or(0).max(0) as u64,
                        end_ms: msg.end_ms.unwrap_or(0).max(0) as u64,
                        text: msg.text.clone().unwrap_or_default(),
                    });
                }
            }
            "done" => {
                let segs = job_segments()
                    .lock()
                    .ok()
                    .and_then(|mut m| m.remove(&job_num))
                    .unwrap_or_default();
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        // 语言置信度也一起交给上层：分析页要靠它判断
                        // "能不能认定源语言 == 目标语言"（低于 15% 就不认定）
                        let _ = tx.try_send(JobOutcome::Transcript(
                            msg.language.clone(),
                            segs,
                            msg.language_probability,
                        ));
                    }
                }
            }
            "translated" => {
                let texts = msg.texts.clone().unwrap_or_default();
                let src = msg.source.clone().unwrap_or_default();
                let tgt = msg.target.clone().unwrap_or_default();
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::Translated(texts, src, tgt));
                    }
                }
            }
            "audio_devices" => {
                let v = serde_json::to_value(&msg).unwrap_or(serde_json::Value::Null);
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::AudioDevices(v));
                    }
                }
            }
            "record_started" => {
                let samplerate = msg.samplerate.unwrap_or(0) as u32;
                let device = msg.device.clone().unwrap_or_default();
                let live_model = msg.live_model.clone().unwrap_or_default();
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::RecordStarted {
                            samplerate,
                            device,
                            live_model,
                        });
                    }
                }
            }
            "record_stopped" => {
                let v = serde_json::to_value(&msg).unwrap_or(serde_json::Value::Null);
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::RecordStopped(v));
                    }
                }
            }
            "record_paused" => {
                let v = serde_json::to_value(&msg).unwrap_or(serde_json::Value::Null);
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::RecordPaused(v));
                    }
                }
            }
            "record_resumed" => {
                let v = serde_json::to_value(&msg).unwrap_or(serde_json::Value::Null);
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::RecordResumed(v));
                    }
                }
            }
            "record_cancelled" => {
                let v = serde_json::to_value(&msg).unwrap_or(serde_json::Value::Null);
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::RecordCancelled(v));
                    }
                }
            }
            "error" | "fatal" => {
                let text = msg
                    .message
                    .clone()
                    .unwrap_or_else(|| "worker 报错".to_string());
                let kind = msg.kind_detail.clone().unwrap_or_default();
                if let Ok(mut m) = job_segments().lock() {
                    m.remove(&job_num);
                }
                if let Ok(mut waiters) = job_waiters().lock() {
                    if let Some(tx) = waiters.remove(&job_num) {
                        let _ = tx.try_send(JobOutcome::Error(text, kind));
                    }
                }
            }
            _ => {}
        }
    }

    // 照旧透传给前端
    match msg.kind.as_str() {
        "ready" | "pong" | "bye" | "progress" | "segment" | "done" | "translated" | "error"
        | "fatal" | "audio_devices" | "record_started" | "record_stopped" | "record_status"
        | "record_paused" | "record_resumed" | "record_cancelled"
        // P6 实时字幕：只读转发。注意它在 forward_message 开头就已短路，
        // 这里保留是为了让 rustc 的 match 穷尽检查不报警、也方便排查。
        // （`live_partial` = 还没定稿的"正在说"、`live_level` = 麦克风电平、
        //   `live_translation` = 实时中文译文 —— 少登记一个就会在日志里刷
        //   "worker 未知消息类型"，看起来像出错。）
        | "live_segment" | "live_ready" | "live_error" | "live_partial" | "live_level"
        | "live_translation" | "live_xlate_ready" => {
            let _ = app.emit("asr://message", msg);
        }
        other => {
            emit_log(app, &format!("worker 未知消息类型：{other}"));
        }
    }
}

fn emit_log(app: &AppHandle, msg: &str) {
    let _ = app.emit("asr://log", msg.to_string());
}

// ---------------------------------------------------------------------------
// 对外的命令
// ---------------------------------------------------------------------------

/// 启动 worker 并做一次 ping 自检
#[tauri::command]
pub async fn asr_start(app: AppHandle) -> Result<serde_json::Value, String> {
    ensure_worker(&app)?;
    // 给 Python 一点启动时间，再 ping
    tokio_sleep(300).await;
    send_command(&app, serde_json::json!({ "cmd": "ping" }))?;
    Ok(serde_json::json!({ "ok": true }))
}

/// 查询 worker 与运行环境状态（前端用来决定按钮是否可用）
#[tauri::command]
pub async fn asr_status() -> Result<serde_json::Value, String> {
    let paths = app_paths();
    let python = python_exe().unwrap_or_else(|_| paths.runtime.join("venv").join("Scripts").join("python.exe"));
    let script = paths.runtime.join("asr_worker.py");
    let models = paths.models.clone();

    // whisper 模型（faster-whisper 的 CPU 版）落在哪：worker 用 download_root = models，实际写的是 models/models--*；
    // models/hub/models--* 是 HF_HOME 的默认缓存位置（老版本 / 手动跑的脚本会下在那里）。两处都算，同名只记一次。
    // （2026-10-18 以前只看 hub/；整理模型目录时删掉了 hub/ 里与根目录重复的那份。）
    let mut installed_models: Vec<String> = Vec::new();
    for dir in [models.clone(), models.join("hub")] {
        if let Ok(rd) = std::fs::read_dir(&dir) {
            for e in rd.filter_map(|e| e.ok()) {
                let name = e.file_name().to_string_lossy().to_string();
                if e.path().is_dir() && name.starts_with("models--") && !installed_models.contains(&name) {
                    installed_models.push(name);
                }
            }
        }
    }

    // 翻译模型
    let mt_dir = models
        .join("translate")
        .join(crate::settings::mt_model_dir(&crate::settings::mt_model(&paths.db)));
    let mt_installed = mt_dir.join("model.bin").exists();

    let running = {
        let slot = worker_slot();
        let mut guard = slot.lock().map_err(|e| format!("锁失败：{e}"))?;
        match guard.as_mut() {
            Some(w) => matches!(w.child.try_wait(), Ok(None)),
            None => false,
        }
    };

    Ok(serde_json::json!({
        "pythonInstalled": python.exists(),
        "pythonPath": python.to_string_lossy(),
        "workerScript": script.to_string_lossy(),
        "scriptExists": script.exists(),
        "workerRunning": running,
        "modelsDir": models.to_string_lossy(),
        "installedModels": installed_models,
        "translateModelInstalled": mt_installed,
        "translateModelDir": mt_dir.to_string_lossy(),
    }))
}

/// 阻塞式转写：提交任务并等到 done/error，返回 (语种, 段落)。
///
/// 事件（progress / segment）会照常通过 `asr://message` 推给前端，
/// 所以调用方不需要自己转发 —— 只等最终结果用于落库。
///
/// 用在「字幕优先 + 后台转写」的并行流程里。
pub async fn transcribe_blocking(
    app: AppHandle,
    audio: String,
) -> Result<(Option<String>, Vec<crate::models::SubtitleCue>, Option<f64>), String> {
    let lang = settings_language(&app);
    transcribe_with(app, audio, lang).await
}

/// 同上，但可指定语种（录音场景通常需要）。
/// 传 "auto" 让 whisper 自己判断。
pub async fn transcribe_file_blocking(
    app: AppHandle,
    audio: String,
) -> Result<(Option<String>, Vec<crate::models::SubtitleCue>, Option<f64>), String> {
    let lang = settings_language(&app);
    transcribe_with(app, audio, lang).await
}

/// 转写用的语言：读设置页的「课程语言」。
///
/// 为什么要读设置而不是一律 auto：whisper 逐窗猜语言在短窗口上很不稳，
/// 真机上把一节意大利语课猜成了英语/西班牙语/阿拉伯语。
/// 用户明确知道自己的课是什么语言，让他钉死比让模型猜准得多。
fn settings_language(_app: &AppHandle) -> String {
    crate::settings::asr_lang(&app_paths().db).unwrap_or_else(|| "auto".to_string())
}

/// 第二语言（可选）：语言课两种语言混着讲时用。
fn settings_language2(_app: &AppHandle) -> String {
    crate::settings::asr_lang2(&app_paths().db).unwrap_or_else(|| "none".to_string())
}

async fn transcribe_with(
    app: AppHandle,
    audio: String,
    language: String,
) -> Result<(Option<String>, Vec<crate::models::SubtitleCue>, Option<f64>), String> {
    // 整份文件转写（重转写 / 导入后转写）也吃课程词表：本地免费、只影响专业词写法
    let prompt = crate::settings::asr_prompt(&app_paths().db, "");
    transcribe_range_with(app, audio, language, 0, 0, &prompt).await
}

/// 只转音频的 **[from_ms, to_ms) 这一段**（`to_ms = 0` 表示到结尾）。
///
/// 为什么要有它（用户 2026-09-30 的 ③）：精校改成**按分块跑**之后，
/// "暂停"就只是"不再请求下一块" —— 不需要在工作进程里挂起线程，
/// 工作进程立刻空出来给下一节课的录音用。
/// 段的时间戳由 worker 换算成**文件内绝对时间**，所以续跑的块能直接接在已有段后面。
pub async fn transcribe_range_blocking(
    app: AppHandle,
    audio: String,
    from_ms: u64,
    to_ms: u64,
    initial_prompt: &str,
) -> Result<(Option<String>, Vec<crate::models::SubtitleCue>, Option<f64>), String> {
    let lang = settings_language(&app);
    transcribe_range_with(app, audio, lang, from_ms, to_ms, initial_prompt).await
}

async fn transcribe_range_with(
    app: AppHandle,
    audio: String,
    language: String,
    from_ms: u64,
    to_ms: u64,
    initial_prompt: &str,
) -> Result<(Option<String>, Vec<crate::models::SubtitleCue>, Option<f64>), String> {
    ensure_worker(&app)?;

    let paths = app_paths();
    if !std::path::Path::new(&audio).exists() {
        return Err(format!("音频文件不存在：{audio}"));
    }
    // 第二语言（可选）：语言课两种语言混着讲时，worker 会按段落自动切换
    let language2 = settings_language2(&app);

    let job_id = next_job_id()?;
    let mut rx = register_job_waiter(job_id)?;

    let payload = serde_json::json!({
        "id": job_id.to_string(),
        "cmd": "transcribe",
        "audio": audio,
        "language": language,
        "language2": language2,
        "model": "turbo",
        "model_dir": paths.models.to_string_lossy(),
        "compute_type": "int8",
        "beam_size": 5,
        "vad_filter": true,
        "from_ms": from_ms,
        "to_ms": to_ms,
        // 术语提示（课程词表）：本地免费，让专业词按用户写的正确写法出。
        // 空串等于没有提示（whisper 的 initial_prompt 传空就是不用）。
        "initial_prompt": initial_prompt,
    });
    send_job_command(&app, payload)?;

    match rx.recv().await {
        Some(JobOutcome::Transcript(lang, segs, prob)) => Ok((lang, segs, prob)),
        Some(JobOutcome::Error(e, _)) => Err(e),
        Some(other) => Err(format!("转写收到意外结果：{other:?}")),
        None => Err("转写任务通道意外关闭".to_string()),
    }
}

/// 阻塞式翻译：提交一批文本并等待译文。
///
/// 事件（progress）照常通过 `asr://message` 推给前端。
pub async fn translate_blocking(
    app: AppHandle,
    texts: Vec<String>,
    source: String,
    target: String,
) -> Result<Vec<String>, String> {
    ensure_worker(&app)?;

    if texts.is_empty() {
        return Ok(Vec::new());
    }

    let job_id = next_job_id()?;
    let mut rx = register_job_waiter(job_id)?;

    // 用哪个翻译模型由设置决定（用户 2026-09 的 ⑤）：
    //   nllb（默认）  NLLB-200-600M，CC-BY-NC-4.0 **禁商用**，术语质量最好（7/12）；
    //   m2m100        M2M-100-418M，MIT **可商用**，快约 3 倍，术语 6/12。
    // 分发/商用前把设置改成 m2m100 即可合法发布（README/文档里也写了）。
    let mt_model = {
        let paths = app_paths();
        crate::settings::mt_model(&paths.db)
    };

    let payload = serde_json::json!({
        "id": job_id.to_string(),
        "cmd": "translate",
        "texts": texts,
        "source": source,
        "target": target,
        "model": mt_model,
        // 历史备注（旧解码参数下的对比，保留作为背景）：
        // 当年 M2M100 在**旧参数**下术语全错（mass→大规模、leggi→法律），
        // 2026-09-25 换成新管线（禁复读 + 分句兜底）重测后已可用。
        "batch_size": 16,
    });
    send_job_command(&app, payload)?;

    match rx.recv().await {
        Some(JobOutcome::Translated(out, _, _)) => Ok(out),
        Some(JobOutcome::Error(e, _)) => Err(e),
        Some(other) => Err(format!("翻译收到意外结果：{other:?}")),
        None => Err("翻译任务通道意外关闭".to_string()),
    }
}

// ---------------------------------------------------------------------------
// 命令发送（转写与翻译共用）
// ---------------------------------------------------------------------------

/// 发送一条命令到 worker。
/// 调用方负责先通过 `register_job_waiter` 注册等待通道。
pub fn send_job_command(app: &AppHandle, payload: serde_json::Value) -> Result<(), String> {
    send_command(app, payload)?;
    let _ = app;
    Ok(())
}

/// 从消息里取 job id 并解析为数字
pub fn job_num_of(msg: &AsrMessage) -> Option<u64> {
    msg.id.as_deref().and_then(|s| s.parse::<u64>().ok())
}

/// 注册一个 job 的结果等待通道。
///
/// 返回接收端；worker 回传对应结果时会通过它唤醒等待者。
pub fn register_job_waiter(
    job_num: u64,
) -> Result<tokio::sync::mpsc::Receiver<JobOutcome>, String> {
    let (tx, rx) = tokio::sync::mpsc::channel::<JobOutcome>(1);
    let mut map = job_waiters().lock().map_err(|e| format!("锁失败：{e}"))?;
    map.insert(job_num, tx);
    Ok(rx)
}

/// 分配一个新的 job id
pub fn next_job_id() -> Result<u64, String> {
    let slot = worker_slot();
    let mut guard = slot.lock().map_err(|e| format!("锁失败：{e}"))?;
    let w = guard.as_mut().ok_or("worker 未启动")?;
    let id = w.next_id;
    w.next_id += 1;
    Ok(id)
}

/// worker 返回的各类结果
#[derive(Debug, Clone)]
pub enum JobOutcome {
    /// 转写完成：(语种, 段落)
    Transcript(
        Option<String>,
        Vec<crate::models::SubtitleCue>,
        /// 语言识别置信度（0–1）。低置信度时上层不该"认定"源语言
        Option<f64>,
    ),
    /// 翻译完成：(译文列表, 源语言, 目标语言)
    Translated(Vec<String>, String, String),
    /// 音频设备列表
    AudioDevices(serde_json::Value),
    /// 录音已开始
    RecordStarted {
        samplerate: u32,
        device: String,
        /// 实时字幕用的模型别名（'' = 本轮没开实时字幕）
        live_model: String,
    },
    /// 录音已停止
    RecordStopped(serde_json::Value),
    /// 录音已暂停 / 已继续（payload 为 worker 的状态快照）
    RecordPaused(serde_json::Value),
    RecordResumed(serde_json::Value),
    /// 录音已取消（内容被丢弃）
    RecordCancelled(serde_json::Value),
    /// 失败
    Error(String, String),
}

/// 每个 job 的结果回传通道。
type JobSender = tokio::sync::mpsc::Sender<JobOutcome>;
type JobWaiters = Mutex<std::collections::HashMap<u64, JobSender>>;

static JOB_WAITERS: OnceLock<JobWaiters> = OnceLock::new();

fn job_waiters() -> &'static JobWaiters {
    JOB_WAITERS.get_or_init(|| Mutex::new(std::collections::HashMap::new()))
}

/// 累积中的转写段落（按 job id 分桶）
static JOB_SEGMENTS: OnceLock<Mutex<std::collections::HashMap<u64, Vec<crate::models::SubtitleCue>>>> =
    OnceLock::new();

fn job_segments() -> &'static Mutex<std::collections::HashMap<u64, Vec<crate::models::SubtitleCue>>> {
    JOB_SEGMENTS.get_or_init(|| Mutex::new(std::collections::HashMap::new()))
}

/// 转写一个音频文件。
/// 立即返回 job id；segments / progress / done 通过 `asr://message` 事件推送。
#[tauri::command]
pub async fn asr_transcribe(
    app: AppHandle,
    audio: String,
    language: Option<String>,
    model: Option<String>,
) -> Result<serde_json::Value, String> {
    let busy = busy_flag();
    if busy.swap(true, Ordering::SeqCst) {
        return Err("已有任务正在进行，请等待完成".to_string());
    }

    let result = transcribe_inner(&app, &audio, language, model).await;
    if result.is_err() {
        busy.store(false, Ordering::SeqCst);
    }
    result
}

async fn transcribe_inner(
    app: &AppHandle,
    audio: &str,
    language: Option<String>,
    model: Option<String>,
) -> Result<serde_json::Value, String> {
    ensure_worker(app)?;

    let paths = app_paths();
    let audio_path = PathBuf::from(audio);
    if !audio_path.exists() {
        busy_flag().store(false, Ordering::SeqCst);
        return Err(format!("音频文件不存在：{audio}"));
    }

    let job_id = {
        let slot = worker_slot();
        let mut guard = slot.lock().map_err(|e| format!("锁失败：{e}"))?;
        let w = guard.as_mut().ok_or("worker 未启动")?;
        let id = w.next_id;
        w.next_id += 1;
        id
    };
    let job_id = job_id.to_string();

    let payload = serde_json::json!({
        "id": job_id,
        "cmd": "transcribe",
        "audio": audio,
        "language": language.unwrap_or_else(|| "auto".to_string()),
        "model": model.unwrap_or_else(|| "turbo".to_string()),
        "model_dir": paths.models.to_string_lossy(),
        "compute_type": "int8",
        "beam_size": 5,
        "vad_filter": true,
    });

    send_command(app, payload)?;
    Ok(serde_json::json!({ "jobId": job_id }))
}

/// 优雅关闭 worker（并确保它真的走了）
///
/// 为什么单独抽成公开函数：**无界面的测试入口**（`--translate` / `--retranscribe` /
/// `--import`）跑完就 `std::process::exit`，而 worker 是长期持有的子进程 ——
/// 不显式关掉它就会被孤儿化，并且**继续持有父进程的 stdout/stderr 句柄**。
/// 后果很隐蔽：调用方用管道读 exe 的输出（验证脚本都这么干）时，`read` 永远等不到
/// EOF，进程看着像"卡死"，其实是被一个谁也没注意到的幽灵 python 挂住了。
pub fn shutdown_worker() {
    let slot = worker_slot();
    let Ok(mut guard) = slot.lock() else {
        return;
    };
    if let Some(mut w) = guard.take() {
        let _ = writeln!(w.stdin, "{}", serde_json::json!({"cmd":"shutdown"}));
        let _ = w.stdin.flush();
        // 给它 1.5 秒优雅退出，否则强杀
        std::thread::sleep(std::time::Duration::from_millis(1500));
        let _ = w.child.kill();
        let _ = w.child.wait();
    }
}

/// 前端在收到 done/error 后调用，释放忙碌标志
#[tauri::command]
pub async fn asr_finish() -> Result<(), String> {
    busy_flag().store(false, Ordering::SeqCst);
    Ok(())
}

/// 优雅关闭 worker（界面入口：设置页/退出时调用）
#[tauri::command]
pub async fn asr_shutdown() -> Result<(), String> {
    shutdown_worker();
    Ok(())
}

fn send_command(app: &AppHandle, payload: serde_json::Value) -> Result<(), String> {
    let slot = worker_slot();
    let mut guard = slot.lock().map_err(|e| format!("锁失败：{e}"))?;
    let w = guard.as_mut().ok_or("worker 未启动")?;

    let line = serde_json::to_string(&payload).map_err(|e| format!("序列化命令失败：{e}"))?;
    writeln!(w.stdin, "{line}").map_err(|e| format!("写入 worker stdin 失败：{e}"))?;
    w.stdin.flush().map_err(|e| format!("刷新 worker stdin 失败：{e}"))?;
    let _ = app;
    Ok(())
}

async fn tokio_sleep(ms: u64) {
    tauri::async_runtime::spawn_blocking(move || {
        std::thread::sleep(std::time::Duration::from_millis(ms));
    })
    .await
    .ok();
}

#[cfg(test)]
mod worker_field_tests {
    use super::*;

    /// 走一遍"worker → 结构体 → 前端"的真实路径，断言字段没被吃掉。
    ///
    /// 为什么必须有这个测试：`AsrMessage` 的字段是**手动登记**的，
    /// serde 遇到不认识的字段会**静默丢弃**，而这个结构还要再序列化后 emit 给前端。
    /// 也就是说：worker 发的东西 ≠ 前端拿到的 —— 中间这一层少写一个字段，
    /// 前端就永远拿到 undefined。
    ///
    /// 真机上就发生过：少登记 `rms` → 电平条永远不动 + 每秒判定静音 →
    /// 界面一直提示「麦克风没收到声音」，而录音其实好得很（peak=15916）。
    /// 这种"静默丢字段"用别的办法查不出来，只能靠这条测试盯住。
    fn round_trip(raw: &str) -> serde_json::Value {
        let msg: AsrMessage = serde_json::from_str(raw).expect("worker 的消息必须能解析");
        serde_json::to_value(&msg).expect("必须能再序列化给前端")
    }

    #[test]
    fn live_level_keeps_rms_and_peak() {
        // worker 发的原文（asr_worker._level_pump）
        let v = round_trip(r#"{"type":"live_level","rms":608.1,"peak":15916}"#);
        assert_eq!(v["rms"], 608.1, "rms 被吃掉了 → 电平条不动、误报静音");
        assert_eq!(v["peak"], 15916, "peak 被吃掉了");
    }

    #[test]
    fn live_translation_keeps_zh() {
        // worker 发的原文（live_translate.py）
        let v = round_trip(r#"{"type":"live_translation","index":12,"zh":"你们说……"}"#);
        assert_eq!(v["zh"], "你们说……", "zh 被吃掉了 → 实时中文译文不显示");
        assert_eq!(v["index"], 12, "index 不对 → 译文配不到字幕行上");
    }

    #[test]
    fn live_segment_and_partial_keep_text() {
        let v = round_trip(
            r#"{"type":"live_segment","index":3,"start_ms":89,"end_ms":1089,"text":"Ciao"}"#,
        );
        assert_eq!(v["text"], "Ciao");
        assert_eq!(v["start_ms"], 89);
        assert_eq!(v["index"], 3);
        let p = round_trip(r#"{"type":"live_partial","text":"正在说的半句"}"#);
        assert_eq!(p["text"], "正在说的半句");
    }

    #[test]
    fn record_messages_keep_their_fields() {
        let v = round_trip(
            r#"{"id":"2","type":"record_started","path":"x.wav","duration_sec":0.0,
                "samplerate":44100,"channels":1,"device":"麦克风阵列","liveModel":"base"}"#,
        );
        assert_eq!(v["samplerate"], 44100);
        assert_eq!(v["device"], "麦克风阵列");
        assert_eq!(v["liveModel"], "base", "liveModel 的 rename 要生效");
        let s = round_trip(
            r#"{"id":"3","type":"record_status","elapsed":1.5,"active":true,"paused":false,
                "samplerate":44100,"frames":66150,"path":"x.wav"}"#,
        );
        assert_eq!(s["elapsed"], 1.5);
        assert_eq!(s["active"], true);
        // frames 这个字段目前没在前端用，也没显式登记 —— 正好用它验证
        // `#[serde(flatten)]` 那道保险真的生效（否则它会静默消失）
        assert_eq!(s["frames"], 66150, "未登记的字段也该原样传到前端（flatten 保险）");
    }

    /// 就算将来 worker 加了新字段，也不该被静默吃掉
    #[test]
    fn unknown_fields_survive_the_round_trip() {
        let v = round_trip(r#"{"type":"live_level","rms":1.0,"brand_new_field":"x"}"#);
        assert_eq!(v["brand_new_field"], "x");
    }
}

#[cfg(test)]
mod progress_field_tests {
    use super::AsrMessage;

    /// **worker 加了新字段，必须同时在这个结构体里登记** —— 因为 `Message` 是逐字段解析的，
    /// 没登记的字段会被 serde **静默丢掉**（不报错、不警告）。
    /// 2026-10-08 踩过这个坑：worker 已经在发 `abs_end_ms`，但因为没登记，
    /// 前端永远收不到 → 精校进度条一直不动，查了三轮才找到。
    /// 这个测试就是那条"锁"：以后删字段/改名会立刻红。
    #[test]
    fn worker_progress_line_keeps_abs_end_ms() {
        let line = r#"{"id":"9","type":"progress","stage":"transcribing","pct":10.8,"abs_end_ms":132940,"segments_done":1}"#;
        let m: AsrMessage = serde_json::from_str(line).expect("应当能解析 worker 的进度行");
        assert_eq!(m.kind, "progress");
        assert_eq!(m.abs_end_ms, Some(132940), "abs_end_ms 必须能被解析出来");
        let line2 = r#"{"id":"9","type":"progress","stage":"transcribing","pct":3.0,"abs_end_ms":5000,"file_ms":3360000}"#;
        let m2: AsrMessage = serde_json::from_str(line2).expect("parse");
        assert_eq!(m2.file_ms, Some(3360000), "file_ms（整份文件总长）必须能被解析出来");
        assert!(m.pct.is_some(), "pct 也要保留");
    }
}
