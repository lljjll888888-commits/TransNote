//! 日志：当天日志文件、界面日志环形缓冲、日志包导出。

use tauri::AppHandle;

use crate::{app_paths, try_app_paths};

/// 打开当天的日志文件（追加），返回可写的句柄。
///
/// 为什么要有日志文件：2026-09 用户报"麦克风收不到声音"，而唯一的证据
/// （worker 的报错原文）只发给了界面 —— 关了窗口就永久丢失，
/// 只能靠"目录建了、WAV 没生成"这种间接痕迹倒推。这类问题不该再发生第二次。
///
/// 位置：`<工作目录>\logs\<prefix>-YYYYMMDD.log`（按天分文件，不清理旧的：
/// 每条日志几十字节，一个月也就几百 KB，比"找不到原因"便宜得多）。
/// 拿不到路径（单元测试）时返回 None，调用方照常走界面日志。
pub fn open_daily_log(prefix: &str) -> Option<std::fs::File> {
    let paths = try_app_paths()?;
    open_daily_log_in(&paths.work, prefix)
}

/// 界面日志的环形缓冲（用户 2026-10-08：日志包里看不到"前端收到了什么"，
/// 排查"进度条不动"时只能靠猜 ❌）。
///
/// 前端每写一行日志都会调 `push_app_log` 送进来，导出时附在日志包末尾 ——
/// 这样一条链路（worker → Rust → 前端）**每一层都有据可查** ✅。
static APP_LOG_LINES: std::sync::Mutex<std::collections::VecDeque<String>> =
    std::sync::Mutex::new(std::collections::VecDeque::new());

/// 追加一行界面日志（最多留最近 600 行，超出丢最旧的）。
pub fn push_app_log(line: &str) {
    if let Ok(mut buf) = APP_LOG_LINES.lock() {
        if buf.len() >= 600 {
            buf.pop_front();
        }
        buf.push_back(line.to_string());
    }
}

/// IPC：前端把界面日志送进来（供导出使用）。
#[tauri::command]
pub async fn push_app_log_ipc(line: String) {
    push_app_log(&line);
}

/// 把日志打包成一个**可以直接发给作者**的文本文件（用户 2026-10-04 的"日志导出"）。
///
/// 为什么要有它：出问题时用户手上只有界面里那个日志控制台，**关掉窗口就没了**；
/// 而真正有用的证据（worker 的报错原文）都在 `data\work\logs\*.log` 里，
/// 用户根本不知道该发什么。所以给一个按钮，一次把现场打成一个文件。
///
/// ⚠️ 隐私：**只打包日志与目录清单，不打包设置** —— 设置里有 API Key，
/// 一个字节都不能进这个文件。
pub fn export_logs_to(dir: &std::path::Path, out_dir: &std::path::Path) -> Result<String, String> {
    // ⚠️ 日志在 `<work>\logs`（`open_daily_log` 就是这么建的），不是 `<data>\logs`。
    // 第一次写成 dir/logs，导出来一个"0 个日志文件"的空包 —— 记在这里，别再踩。
    let work_logs = dir.join("work").join("logs");
    let logs = if work_logs.is_dir() { work_logs } else { dir.join("logs") };
    std::fs::create_dir_all(out_dir).map_err(|e| format!("建导出目录失败：{e}"))?;
    let stamp = crate::record::chrono_like_now().replace(':', "").replace(' ', "-");
    let out = out_dir.join(format!("TransNote-日志-{stamp}.txt"));

    let mut body = String::new();
    body.push_str("TransNote 诊断日志包\n");
    body.push_str("=========================\n");
    body.push_str(&format!("导出时间：{}\n", crate::record::chrono_like_now()));
    body.push_str(&format!("数据目录：{}\n", dir.display()));
    body.push_str(&format!("日志目录：{}\n", logs.display()));
    body.push_str("（本文件只含日志与文件清单，**不含任何 API Key / 设置内容**）\n\n");

    // 文件清单（按修改时间倒序，最新的在前）
    let mut entries: Vec<(std::time::SystemTime, String, u64)> = Vec::new();
    if let Ok(rd) = std::fs::read_dir(&logs) {
        for e in rd.flatten() {
            if let Ok(md) = e.metadata() {
                entries.push((
                    md.modified().unwrap_or(std::time::UNIX_EPOCH),
                    e.file_name().to_string_lossy().to_string(),
                    md.len(),
                ));
            }
        }
    }
    entries.sort_by(|a, b| b.0.cmp(&a.0));
    body.push_str(&format!("日志文件 {} 个：\n", entries.len()));
    for (_, name, size) in &entries {
        body.push_str(&format!("  {name}（{size} 字节）\n"));
    }
    body.push_str("\n=========================\n");

    // 每个日志文件的**尾部**（每个最多 400 行，够还原现场又不至于太大）
    for (_, name, _) in entries.iter().take(6) {
        let p = logs.join(name);
        let text = std::fs::read_to_string(&p).unwrap_or_else(|e| format!("（读不出来：{e}）"));
        let lines: Vec<&str> = text.lines().collect();
        let tail = if lines.len() > 400 { &lines[lines.len() - 400..] } else { &lines[..] };
        body.push_str(&format!("\n########## {name}（末尾 {} 行）##########\n", tail.len()));
        for l in tail {
            body.push_str(l);
            body.push('\n');
        }
    }
    if entries.is_empty() {
        body.push_str("\n（日志目录是空的：可能还没跑过录音/转写）\n");
    }

    // 界面日志（前端写的那一份）：排查"前端到底收到了什么"必须靠它 ✅
    // （2026-10-08 查"进度条不动"时，日志包里只有 worker 侧，前端侧完全空白 ❌）
    if let Ok(buf) = APP_LOG_LINES.lock() {
        body.push_str("\n########## 界面日志（最近 600 行）##########\n");
        if buf.is_empty() {
            body.push_str("（还没有界面日志：导出前这个版本可能还没开过界面）\n");
        }
        for line in buf.iter() {
            body.push_str(line);
            body.push('\n');
        }
    }

    std::fs::write(&out, body).map_err(|e| format!("写日志包失败：{e}"))?;
    Ok(out.to_string_lossy().to_string())
}

/// 把日志导出到桌面（IPC 给界面按钮用）。
#[tauri::command]
pub async fn export_logs() -> Result<String, String> {
    let dir = app_paths().data.clone();
    let out_dir = dirs_desktop_or(&dir);
    export_logs_to(&dir, &out_dir)
}

/// 桌面目录（拿不到就退回数据目录 —— 至少不会失败）。
pub(crate) fn dirs_desktop_or(fallback: &std::path::Path) -> std::path::PathBuf {
    if let Ok(home) = std::env::var("USERPROFILE") {
        let d = std::path::PathBuf::from(home).join("Desktop");
        if d.is_dir() {
            return d;
        }
    }
    fallback.to_path_buf()
}

/// [`open_daily_log`] 的本体：把"目录"当参数传进来，方便单测（不依赖全局路径）。
pub fn open_daily_log_in(base: &std::path::Path, prefix: &str) -> Option<std::fs::File> {
    let dir = base.join("logs");
    std::fs::create_dir_all(&dir).ok()?;
    let day = crate::record::chrono_like_now()
        .chars()
        .take(10)
        .collect::<String>()
        .replace('-', "");
    let path = dir.join(format!("{prefix}-{day}.log"));
    std::fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(path)
        .ok()
}

#[cfg(test)]
mod log_file_tests {
    use super::*;

    /// 日志必须**真的落到盘上**、而且是**追加**不是覆盖。
    ///
    /// 为什么值得测：2026-09 那次麦克风故障最亏的就是"证据丢了" ——
    /// worker 的报错只发给了界面，关掉窗口就永久没了。这个函数是那次的补救，
    /// 它要是悄悄不写文件（比如路径拼错、目录建不出来），等于没修。
    #[test]
    fn daily_log_is_created_and_appended() {
        use std::io::Write;

        let dir = std::env::temp_dir().join(format!("tn-log-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();

        {
            let mut f = open_daily_log_in(&dir, "worker").expect("应当能建出日志文件");
            writeln!(f, "第一行").unwrap();
        }
        {
            let mut f = open_daily_log_in(&dir, "worker").expect("第二次打开应当追加");
            writeln!(f, "第二行").unwrap();
        }

        let logs = dir.join("logs");
        let files: Vec<_> = std::fs::read_dir(&logs).unwrap().flatten().collect();
        assert_eq!(files.len(), 1, "同一天只应有一个日志文件");
        let name = files[0].file_name().to_string_lossy().to_string();
        assert!(name.starts_with("worker-"), "文件名前缀要对：{name}");
        assert!(name.ends_with(".log"), "扩展名要对：{name}");
        let body = std::fs::read_to_string(files[0].path()).unwrap();
        assert!(body.contains("第一行") && body.contains("第二行"), "必须是追加：{body}");

        // 不同前缀各写各的
        let _ = open_daily_log_in(&dir, "record");
        assert_eq!(std::fs::read_dir(&logs).unwrap().count(), 2, "不同前缀分开记");

        let _ = std::fs::remove_dir_all(&dir);
    }
}

pub(crate) fn emit_log_pub(app: &AppHandle, msg: &str) {
    use tauri::Emitter;
    let _ = app.emit("extract://log", msg.to_string());
}
