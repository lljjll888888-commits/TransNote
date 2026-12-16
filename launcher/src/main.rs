//! TransNote 启动器
//!
//! 放在项目根目录（`TransNote.exe`），双击即可启动应用。
//!
//! 它做三件事：
//!   1. 以**自身所在目录**为基准定位程序目录 `<自身目录>\TransNote\`，
//!      所以整个项目文件夹搬到任何地方都不用改配置；
//!   2. 显式设定 `TRANSNOTE_DATA_DIR` / `TRANSNOTE_RUNTIME_DIR`，
//!      让数据与 Python 运行时都落在项目目录内（便携模式）；
//!   3. 优先选 release 版可执行文件，没有就退到 debug 版。
//!
//! 不依赖任何第三方 crate，编译只要几秒。
//!
//! 它是**窗口程序**（不是控制台程序）：用户 2026-12-13 问"为什么每次打开 TransNote 都先弹一个 cmd"——
//! 原来是控制台程序，Windows 一运行就先开黑框，几十毫秒后启动器退出、黑框才消失。
//! 现在不弹黑框；启动失败时用系统提示框说明原因（原来是黑框里"按回车键关闭"）。

#![windows_subsystem = "windows"]

use std::path::{Path, PathBuf};
use std::process::Command;

fn main() {
    if let Err(e) = run() {
        show_error(&format!("启动失败：{e}"));
        std::process::exit(1);
    }
}

/// 弹系统提示框说明错误（没有控制台，错误只能这样给用户看）
#[cfg(windows)]
fn show_error(text: &str) {
    #[link(name = "user32")]
    extern "system" {
        fn MessageBoxW(hwnd: *mut core::ffi::c_void, text: *const u16, caption: *const u16, utype: u32) -> i32;
    }
    let wide = |s: &str| s.encode_utf16().chain(std::iter::once(0)).collect::<Vec<u16>>();
    let (t, c) = (wide(text), wide("TransNote"));
    const MB_OK_ICONERROR: u32 = 0x0000_0010;
    // SAFETY：两个指针都指向以 0 结尾、在调用期间一直有效的 UTF-16 缓冲
    unsafe {
        MessageBoxW(std::ptr::null_mut(), t.as_ptr(), c.as_ptr(), MB_OK_ICONERROR);
    }
}

#[cfg(not(windows))]
fn show_error(text: &str) {
    eprintln!("{text}");
}

fn run() -> Result<(), String> {
    let launcher = std::env::current_exe().map_err(|e| format!("无法定位启动器自身：{e}"))?;
    let here = launcher
        .parent()
        .ok_or_else(|| "无法确定启动器所在目录".to_string())?
        .to_path_buf();

    let project = locate_project(&here)?;

    // ---- 测试用入口：不开界面，直接改一项设置并退出 ----
    //
    // 为什么需要它：设置页里「更改录音保存路径」要弹**原生文件夹对话框**，
    // 自动化脚本点不到系统对话框，导致这条链路没法验证。
    // 而这个入口调用的是**同一个 exe 的同一个参数**，走完全相同的代码路径。
    // 正常使用时不会用到（不传这个参数就不会触发）。
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().map(|s| s.as_str()) == Some("--set-save-dir") {
        let value = args.get(1).cloned().unwrap_or_default();
        let app_dir = project.join("app");
        let exe = pick_exe(&project)?;
        let status = Command::new(&exe)
            .arg("--set-save-dir")
            .arg(&value)
            .env("TRANSNOTE_DATA_DIR", app_dir.join("data"))
            .env("TRANSNOTE_RUNTIME_DIR", app_dir.join("runtime"))
            .status()
            .map_err(|e| format!("调用应用失败：{e}"))?;
        std::process::exit(status.code().unwrap_or(1));
    }

    let app_dir = project.join("app");
    let data_dir = app_dir.join("data");
    let runtime_dir = app_dir.join("runtime");

    let exe = pick_exe(&project)?;

    std::fs::create_dir_all(&data_dir).map_err(|e| format!("创建数据目录失败：{e}"))?;

    let mut cmd = Command::new(&exe);
    cmd.env("TRANSNOTE_DATA_DIR", &data_dir)
        .env("TRANSNOTE_RUNTIME_DIR", &runtime_dir)
        .env("PYTHONUTF8", "1")
        .env("HF_HUB_DISABLE_SYMLINKS_WARNING", "1");
    // WebView2 的用户数据目录默认落在 %LOCALAPPDATA%\<bundle id>，实测能长到 1.6 GB
    // （浏览器缓存 + GPU 着色器缓存）。用户 2026-10-01 明确要求"装到哪就全在哪"，
    // 所以把它钉到数据目录里（WebView2 认这个环境变量）。
    let webview_dir = data_dir.join("webview2");
    std::fs::create_dir_all(&webview_dir).ok();
    cmd.env("WEBVIEW2_USER_DATA_FOLDER", &webview_dir);

    // 参数原样透传（方便以后加 --debug 之类）
    let args: Vec<String> = std::env::args().skip(1).collect();
    if !args.is_empty() {
        cmd.args(&args);
    }

    // 启动后立刻退出，让应用独立运行（没有控制台，不再打印"正在启动…"）
    cmd.spawn()
        .map_err(|e| format!("启动 {} 失败：{e}", exe.display()))?;
    Ok(())
}

/// 找到项目根目录（含 `app/src-tauri` 的那一层）。
///
/// 候选顺序：
///   1. 启动器同级的 `TransNote\`
///   2. 启动器自己就在项目根里（例如把 exe 放进 TransNote\ 内跑）
fn locate_project(here: &Path) -> Result<PathBuf, String> {
    let candidates = [here.join("TransNote"), here.to_path_buf()];

    for c in &candidates {
        if c.join("app").join("src-tauri").is_dir() && c.join("app").join("runtime").is_dir() {
            return Ok(c.clone());
        }
    }

    Err(format!(
        "找不到 TransNote 项目目录。\n\
         期望结构：{}\\TransNote\\app\\runtime\n\
         启动器位置：{}",
        here.display(),
        here.display()
    ))
}

/// 优先 release，其次 debug。
fn pick_exe(project: &Path) -> Result<PathBuf, String> {
    let target = project.join("app").join("src-tauri").join("target");
    let candidates = [
        target.join("release").join("transnote-app.exe"),
        target.join("release").join("TransNote.exe"),
        target.join("debug").join("transnote-app.exe"),
        target.join("debug").join("TransNote.exe"),
    ];

    for c in &candidates {
        if c.is_file() {
            return Ok(c.clone());
        }
    }

    Err(format!(
        "还没有编译好的程序。\n\
         请先构建：\n\
         \x20 cd \"{}\\app\"\n\
         \x20 npm run app:build\n\
         查找过的位置：\n{}",
        project.display(),
        candidates
            .iter()
            .map(|p| format!("  {}", p.display()))
            .collect::<Vec<_>>()
            .join("\n")
    ))
}
