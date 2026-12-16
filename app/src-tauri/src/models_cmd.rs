//! 模型下载的界面命令（首次启动页用）。
//!
//! 清单、断点续传、换镜像、校验全在 `runtime/fetch_models.py`；这里只负责起它、
//! 把它的逐行 JSON 原样转成 `models://progress` 事件、以及取消。

use std::io::{BufRead, BufReader};
use std::process::{Child, Stdio};
use std::sync::Mutex;

use tauri::{AppHandle, Emitter};

use crate::{app_paths, asr, chat};

/// 正在跑的下载进程。同一时间只有一个：重复点「开始」不会起第二份。
static DOWNLOAD: Mutex<Option<Child>> = Mutex::new(None);

fn fetch_command(action: &str) -> Result<std::process::Command, String> {
    let paths = app_paths();
    let script = paths.runtime.join("fetch_models.py");
    if !script.is_file() {
        return Err(format!("找不到下载脚本：{}", script.display()));
    }
    let mut cmd = chat::python_command(&asr::python_exe()?);
    cmd.arg("-u").arg(script).arg(action).arg("--root").arg(&paths.models);
    Ok(cmd)
}

fn is_running() -> bool {
    let mut slot = DOWNLOAD.lock().unwrap_or_else(|e| e.into_inner());
    matches!(slot.as_mut().map(|c| c.try_wait()), Some(Ok(None)))
}

/// 每个模型装没装、多大、已经下了多少；`running` = 正在下载（界面重新打开时接着显示进度）。
#[tauri::command]
pub async fn models_status() -> Result<serde_json::Value, String> {
    tauri::async_runtime::spawn_blocking(|| {
        let out = fetch_command("status")?
            .output()
            .map_err(|e| format!("检查模型失败：{e}"))?;
        let mut v: serde_json::Value = serde_json::from_slice(&out.stdout).map_err(|e| {
            format!("检查模型失败：{e}；{}", String::from_utf8_lossy(&out.stderr).trim())
        })?;
        v["running"] = is_running().into();
        Ok(v)
    })
    .await
    .map_err(|e| format!("检查模型失败：{e}"))?
}

/// 开始（或接着上次）下载首次启动需要的模型。立刻返回，进度走 `models://progress`，
/// 最后一条固定是 `{"type":"exit","ok":…}`。
#[tauri::command]
pub async fn models_download(app: AppHandle) -> Result<(), String> {
    let mut slot = DOWNLOAD.lock().unwrap_or_else(|e| e.into_inner());
    if matches!(slot.as_mut().map(|c| c.try_wait()), Some(Ok(None))) {
        return Ok(());
    }
    let mut child = fetch_command("download")?
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|e| format!("启动下载失败：{e}"))?;
    let stdout = child.stdout.take().ok_or("读不到下载进度")?;
    *slot = Some(child);
    drop(slot);

    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Ok(v) = serde_json::from_str::<serde_json::Value>(&line) {
                let _ = app.emit("models://progress", v);
            }
        }
        // 管道关了 = 进程结束（下完 / 出错 / 被取消）
        let child = DOWNLOAD.lock().unwrap_or_else(|e| e.into_inner()).take();
        let ok = child.and_then(|mut c| c.wait().ok()).is_some_and(|s| s.success());
        let _ = app.emit("models://progress", serde_json::json!({ "type": "exit", "ok": ok }));
    });
    Ok(())
}

/// 暂停下载。已经下到的部分留着，下次接着下。
#[tauri::command]
pub async fn models_cancel() -> Result<(), String> {
    if let Some(c) = DOWNLOAD.lock().unwrap_or_else(|e| e.into_inner()).as_mut() {
        let _ = c.kill();
    }
    Ok(())
}
