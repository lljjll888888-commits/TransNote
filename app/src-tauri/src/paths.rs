//! 路径与全局状态：`AppPaths`、数据目录 / 运行时目录的解析、全局忙碌标志、环境变量兜底读取。

use std::path::PathBuf;
use std::sync::atomic::AtomicBool;
use std::sync::{Arc, OnceLock};

use tauri::{AppHandle, Manager};

/// 应用用到的所有路径，启动时解析一次
#[derive(Clone, Debug)]
pub struct AppPaths {
    /// 数据根目录
    pub data: PathBuf,
    /// SQLite 数据库
    pub db: PathBuf,
    /// 提取到的字幕（每个视频一个子目录）
    pub subtitles: PathBuf,
    /// 下载的音频（每个视频一个子目录）
    pub media: PathBuf,
    /// 任务临时目录
    pub work: PathBuf,
    /// ASR 运行时（venv / worker 脚本）
    pub runtime: PathBuf,
    /// whisper 模型缓存
    pub models: PathBuf,
}

pub(crate) static APP_PATHS: OnceLock<AppPaths> = OnceLock::new();

pub(crate) static BUSY: OnceLock<Arc<AtomicBool>> = OnceLock::new();

/// 全局取路径。setup 阶段一定会先初始化，所以这里可以安全 expect。
pub fn app_paths() -> &'static AppPaths {
    APP_PATHS
        .get()
        .expect("AppPaths 尚未初始化（应在 setup 中调用 init_app_paths）")
}

/// 同 [`app_paths`]，但未初始化时返回 None。
///
/// 给"能拿到就顺手做点事"的场景用：例如模型返回的 JSON 解析失败时把**原文落盘**
/// 供事后诊断 —— 单元测试里 APP_PATHS 没有初始化，那种情况下应该安静跳过而不是 panic。
pub fn try_app_paths() -> Option<&'static AppPaths> {
    APP_PATHS.get()
}

pub fn busy_flag() -> &'static Arc<AtomicBool> {
    BUSY.get_or_init(|| Arc::new(AtomicBool::new(false)))
}

/// 按顺序读环境变量，返回第一个非空的。
pub fn env_any(keys: &[&str]) -> Option<String> {
    for k in keys {
        if let Ok(v) = std::env::var(k) {
            if !v.trim().is_empty() {
                return Some(v);
            }
        }
    }
    None
}

/// 数据根目录的候选顺序（**可移植优先**）：
///
///   1. `TRANSNOTE_DATA_DIR` 环境变量（显式覆盖，最高优先级；旧名仍兼容）
///   2. **可执行文件同级的 `data/`** —— 整个程序自包含、拷走就能用
///   3. 系统应用数据目录（`%LOCALAPPDATA%\<identifier>`）—— 兼容旧安装
///
/// 第 2 条是「便携模式」：把程序目录整体复制到别处（哪怕换台机器），
/// 只要 `data/` 跟着走，历史记录、字幕、音频、模型就都跟着走。
fn resolve_data_dir(app: &AppHandle) -> Result<PathBuf, String> {
    if let Some(custom) = env_any(&["TRANSNOTE_DATA_DIR"]) {
        return Ok(PathBuf::from(custom));
    }

    if let Some(portable) = exe_dir_candidates()
        .into_iter()
        .map(|d| d.join("data"))
        .find(|d| d.is_dir())
    {
        return Ok(portable);
    }

    // 安装版布局：程序在 `<安装>\`，数据在 `<安装>\TransNote\app\data`。
    // ⚠️ 2026-10-03 用户报"装完打开还是提示没安装模型"：他双击的是安装目录里的
    // `transnote-app.exe`（不是启动器 `TransNote.exe`）——那条路找不到便携数据目录，
    // 就回落到系统盘的备用目录，模型当然不在。这里补上安装版布局，两条路都能用。
    if let Some(installed) = exe_dir_candidates()
        .into_iter()
        .map(|d| d.join("TransNote").join("app").join("data"))
        .find(|d| d.is_dir())
    {
        return Ok(installed);
    }

    app.path()
        .app_local_data_dir()
        .map_err(|e| format!("无法确定应用数据目录：{e}"))
}

/// 从可执行文件位置向上找 6 层，覆盖两种布局：
/// 在没有 AppHandle 的早期阶段（窗口还没建），按与 `resolve_data_dir` 相同的规则猜出
/// 数据目录，只为把 WebView2 缓存也放进去。猜不到就返回 None（那时 WebView2 用它自己的默认）。
pub(crate) fn provisional_webview_dir() -> Option<PathBuf> {
    if let Some(custom) = env_any(&["TRANSNOTE_DATA_DIR"]) {
        return Some(PathBuf::from(custom).join("webview2"));
    }
    for d in exe_dir_candidates() {
        for c in [
            d.join("data"),
            d.join("TransNote").join("app").join("data"),
        ] {
            if c.is_dir() {
                return Some(c.join("webview2"));
            }
        }
    }
    None
}

///   - 便携：`<程序根>/data/`、`<程序根>/runtime/`（exe 在 `<程序根>/bin/`）
///   - 开发：exe 在 `src-tauri/target/debug/`，向上 3 层才是项目根
pub(crate) fn exe_dir_candidates() -> Vec<PathBuf> {
    let mut out = Vec::new();
    if let Ok(exe) = std::env::current_exe() {
        let mut dir = exe.parent().map(|p| p.to_path_buf());
        for _ in 0..6 {
            let Some(d) = dir.clone() else { break };
            out.push(d.clone());
            dir = d.parent().map(|p| p.to_path_buf());
        }
    }
    out
}

/// 解析各路径。
///
/// 数据（DB / 字幕 / 音频 / 模型）默认走**便携目录** `<程序根>/data`，
/// 详见 [`resolve_data_dir`]。可用 `TRANSNOTE_DATA_DIR` 覆盖。
///
/// ASR 运行时（venv + worker 脚本）属于**程序文件**，跟随可执行文件位置，
/// 也支持 `TRANSNOTE_RUNTIME_DIR` 覆盖。
pub(crate) fn init_app_paths(app: &AppHandle) -> Result<AppPaths, String> {
    let data = resolve_data_dir(app)?;

    let runtime = match env_any(&["TRANSNOTE_RUNTIME_DIR"]) {
        Some(custom) => PathBuf::from(custom),
        None => detect_runtime_dir(app),
    };

    Ok(AppPaths {
        db: data.join("data.db"),
        subtitles: data.join("subtitles"),
        media: data.join("media"),
        work: data.join("work"),
        models: data.join("models"),
        data,
        runtime,
    })
}

/// 找 `runtime/` 目录（内含 venv 与 asr_worker.py）。
///
/// 候选顺序：
///   1. 可执行文件同级 / runtime            —— 打包安装后的布局
///   2. 可执行文件向上若干级的 runtime       —— 开发时 exe 在 src-tauri/target/debug/
fn detect_runtime_dir(app: &AppHandle) -> PathBuf {
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Ok(exe) = std::env::current_exe() {
        let mut dir = exe.parent().map(|p| p.to_path_buf());
        // 向上找 6 层，足够覆盖 target/debug → src-tauri → 项目根
        for _ in 0..6 {
            let Some(d) = dir.clone() else { break };
            candidates.push(d.join("runtime"));
            // 安装版：exe 在 `<安装>\` 根时，运行时在 `<安装>\TransNote\app\runtime`
            // （同 resolve_data_dir 里的安装版兜底，见那里的注释）
            candidates.push(d.join("TransNote").join("app").join("runtime"));
            dir = d.parent().map(|p| p.to_path_buf());
        }
    }

    if let Ok(res) = app.path().resource_dir() {
        candidates.push(res.join("runtime"));
    }

    for c in &candidates {
        if c.join("asr_worker.py").exists() {
            return c.clone();
        }
    }

    // 都没命中就返回第一个候选，后续报错信息里能看到期望路径
    candidates
        .into_iter()
        .next()
        .unwrap_or_else(|| PathBuf::from("runtime"))
}

/// 不依赖 Tauri AppHandle 的路径解析（只用于上面的无界面入口）
pub(crate) fn resolve_paths_headless() -> Result<AppPaths, String> {
    let data = match env_any(&["TRANSNOTE_DATA_DIR"]) {
        Some(v) => PathBuf::from(v),
        None => {
            return Err("未设置 TRANSNOTE_DATA_DIR，无法定位数据目录"
                .to_string())
        }
    };
    let runtime = match env_any(&["TRANSNOTE_RUNTIME_DIR"]) {
        Some(v) => PathBuf::from(v),
        None => exe_dir_candidates()
            .into_iter()
            .map(|d| d.join("runtime"))
            .find(|d| d.join("asr_worker.py").exists())
            .ok_or_else(|| "找不到 runtime 目录".to_string())?,
    };
    Ok(AppPaths {
        db: data.join("data.db"),
        subtitles: data.join("subtitles"),
        media: data.join("media"),
        work: data.join("work"),
        models: data.join("models"),
        data,
        runtime,
    })
}

/// 把关键路径打到 stderr，出问题时一眼能看到
pub(crate) fn log_paths() {
    let paths = app_paths();
    eprintln!("[paths] data    = {}", paths.data.display());
    eprintln!("[paths] runtime = {}", paths.runtime.display());
    eprintln!("[paths] models  = {}", paths.models.display());
    let py = crate::asr::python_exe().unwrap_or_else(|_| paths.runtime.join("venv").join("Scripts").join("python.exe"));
    eprintln!(
        "[paths] asr venv = {} ({})",
        py.display(),
        if py.exists() { "已就绪" } else { "缺失" }
    );
}
