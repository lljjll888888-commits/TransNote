//! 录音状态变化时弹一条 Windows 右下角通知。
//!
//! 需求（设置项 3）：把原来的「录音提示音」改成**消息提示** ——
//! 在开始 / 暂停 / 继续 / 结束录音时，于电脑右下角弹出通知。
//!
//! 为什么放在后端而不是前端：
//!   1. 全局快捷键触发录音时，前端可能根本没在前台 —— 后端发通知更可靠
//!   2. 通知内容需要"结束时的最终时长"，那个值只有后端有
//!   3. 一处实现，UI 按钮与快捷键共用
//!
//! 失败不影响录音：任何通知错误都只打日志。

use tauri::AppHandle;
use tauri_plugin_notification::NotificationExt;

/// 录音动作类型
#[derive(Debug, Clone, Copy)]
pub enum RecEvent {
    Started,
    Paused,
    Resumed,
    Stopped,
    Cancelled,
}

fn fmt_clock(sec: f64) -> String {
    let s = sec.max(0.0).round() as u64;
    let h = s / 3600;
    let m = (s % 3600) / 60;
    let ss = s % 60;
    if h > 0 {
        format!("{h}:{m:02}:{ss:02}")
    } else {
        format!("{m:02}:{ss:02}")
    }
}

/// 弹一条录音通知。`device` 与 `duration_sec` 可选。
pub fn notify(app: &AppHandle, event: RecEvent, device: &str, duration_sec: Option<f64>) {
    let (title, body) = match event {
        RecEvent::Started => (
            "开始录音",
            if device.is_empty() {
                "正在录制…".to_string()
            } else {
                format!("正在录制：{device}")
            },
        ),
        RecEvent::Paused => ("录音已暂停", "计时已停，点「继续」接着录到同一个文件".to_string()),
        RecEvent::Resumed => ("录音已继续", "正在写入同一个文件…".to_string()),
        RecEvent::Stopped => (
            "录音已结束",
            match duration_sec {
                Some(d) => format!("已保存，时长 {}", fmt_clock(d)),
                None => "已保存".to_string(),
            },
        ),
        RecEvent::Cancelled => ("已取消录音", "本次录制内容未保存".to_string()),
    };

    let res = app
        .notification()
        .builder()
        .title(title)
        .body(body)
        .show();

    if let Err(e) = res {
        eprintln!("[notify] 发送通知失败（不影响录音）：{e}");
    }
}
