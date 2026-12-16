//! 设置命令 + 全局快捷键 + 开机自启。
//!
//! 设置（持久化在项目内数据库的 schema_meta 表）

use tauri::{AppHandle, Emitter, Manager};

use crate::media_paths::{move_existing_recordings, record_save_dir};
use crate::storage_cmd::open_in_explorer;
use crate::{analysis, app_paths, record, settings};

/// 注册/注销全局录音快捷键。
///
/// 触发时由后端直接切换录音状态（开始 ↔ 结束），然后把结果广播给前端事件
/// `record://hotkey` —— 这样程序在后台时也能用，前端只负责刷新界面。
pub(crate) fn apply_hotkey(app: &AppHandle, enable: bool) -> Result<(), String> {
    use tauri_plugin_global_shortcut::{GlobalShortcutExt, Shortcut, ShortcutState};

    let paths = app_paths();
    let gs = app.global_shortcut();

    // 先清掉旧的，避免切键后两个都生效
    let _ = gs.unregister_all();

    if !enable {
        eprintln!("[hotkey] 已关闭");
        return Ok(());
    }

    let key = settings::get(&paths.db, settings::KEY_RECORD_HOTKEY)
        .ok()
        .flatten()
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| settings::DEFAULT_HOTKEY.to_string());

    let shortcut: Shortcut = key
        .parse()
        .map_err(|e| format!("快捷键格式不支持：{key}（{e}）"))?;

    gs.on_shortcut(shortcut, move |app, _sc, event| {
        if event.state() != ShortcutState::Pressed {
            return;
        }
        let app = app.clone();
        tauri::async_runtime::spawn(async move {
            let action = toggle_recording_from_hotkey(app.clone()).await;
            let _ = app.emit("record://hotkey", action);
        });
    })
    .map_err(|e| format!("注册快捷键失败：{key}（{e}）。可能已被其他程序占用。"))?;

    eprintln!("[hotkey] 已注册 {key}");
    Ok(())
}

/// 快捷键的动作：没在录就开录，在录就结束并保存。
async fn toggle_recording_from_hotkey(app: AppHandle) -> String {
    if record::current().active {
        match record::stop(app).await {
            Ok(_) => "stopped".to_string(),
            Err(e) => format!("error:{e}"),
        }
    } else {
        match record::start(app, None, None, None).await {
            Ok(_) => "started".to_string(),
            Err(e) => format!("error:{e}"),
        }
    }
}

/// 开机自启：直接写当前用户的 Run 键（HKCU，不需要管理员）。
///
/// ⚠️ 为什么不直接用 `tauri-plugin-autostart`（已实测踩到）：
///   它写进去的是**当前可执行文件**，也就是
///   `...\app\src-tauri\target\release\transnote-app.exe`。
///   问题有两个：
///     1. 绕过了根目录的启动器 `TransNote.exe`，而启动器才负责把
///        `TRANSNOTE_DATA_DIR` / `TRANSNOTE_RUNTIME_DIR` 指到项目内 ——
///        直接拉 exe 会退回 AppData 布局，等于便携化白做
///     2. 每次 `cargo build` 之后这个路径都可能变（debug/release、target 目录）
///   所以自己写注册表，并**优先指向启动器**。
///
/// 启动器定位顺序：
///   1. 程序根目录的 `TransNote.exe`（= app 的父目录的父目录）
///   2. 兜底：当前 exe 自己
pub(crate) fn autostart_command() -> String {
    let paths = app_paths();
    // paths.runtime = <项目根>/app/runtime  →  项目根 = 上两级
    if let Some(project) = paths.runtime.parent().and_then(|p| p.parent()) {
        for cand in [
            project.join("TransNote.exe"),
            project.parent().map(|p| p.join("TransNote.exe")).unwrap_or_default(),
        ] {
            if !cand.as_os_str().is_empty() && cand.is_file() {
                return format!("\"{}\"", cand.display());
            }
        }
    }
    match std::env::current_exe() {
        Ok(p) => format!("\"{}\"", p.display()),
        Err(_) => String::new(),
    }
}

#[cfg(windows)]
pub(crate) fn apply_autostart(_app: &AppHandle, enable: bool) -> Result<(), String> {
    use winreg::enums::{HKEY_CURRENT_USER, KEY_READ, KEY_WRITE};
    use winreg::RegKey;

    const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
    const VALUE_NAME: &str = "TransNote";

    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let (key, _) = hkcu
        .create_subkey_with_flags(RUN_KEY, KEY_READ | KEY_WRITE)
        .map_err(|e| format!("打开启动项注册表失败：{e}"))?;

    if enable {
        let cmd = autostart_command();
        if cmd.is_empty() {
            return Err("无法确定程序路径，未能设置开机自启".to_string());
        }
        key.set_value(VALUE_NAME, &cmd)
            .map_err(|e| format!("写入开机自启失败：{e}"))?;
        eprintln!("[autostart] 已设置：{cmd}");
    } else {
        // 不存在就直接当成功（幂等）
        match key.delete_value(VALUE_NAME) {
            Ok(_) => eprintln!("[autostart] 已删除"),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(e) => return Err(format!("删除开机自启失败：{e}")),
        }
    }
    Ok(())
}

#[cfg(not(windows))]
pub(crate) fn apply_autostart(_app: &AppHandle, _enable: bool) -> Result<(), String> {
    Err("当前平台未实现开机自启".to_string())
}

/// 自启项现在是否有效（读注册表，并与我们期望的命令比对）
#[cfg(windows)]
pub(crate) fn autostart_state() -> (bool, String) {
    use winreg::enums::{HKEY_CURRENT_USER, KEY_READ};
    use winreg::RegKey;

    const RUN_KEY: &str = r"Software\Microsoft\Windows\CurrentVersion\Run";
    const VALUE_NAME: &str = "TransNote";

    let hkcu = RegKey::predef(HKEY_CURRENT_USER);
    let Ok(key) = hkcu.open_subkey_with_flags(RUN_KEY, KEY_READ) else {
        return (false, String::new());
    };
    match key.get_value::<String, _>(VALUE_NAME) {
        Ok(v) => (true, v),
        Err(_) => (false, String::new()),
    }
}

#[cfg(not(windows))]
pub(crate) fn autostart_state() -> (bool, String) {
    (false, String::new())
}

/// 读全部设置
#[tauri::command]
pub async fn get_settings() -> Result<serde_json::Value, String> {
    let paths = app_paths();
    Ok(settings::snapshot(&paths.db))
}

/// 改一个设置项。
///
/// `key` 只接受白名单里的名字，避免前端写进任意键。
/// 带副作用的项（快捷键、开机自启）在这里立刻生效。
#[tauri::command]
pub async fn set_setting(app: AppHandle, key: String, value: String) -> Result<serde_json::Value, String> {
    let paths = app_paths();

    match key.as_str() {
        "recordHotkeyEnabled" => {
            let on = value == "true";
            settings::set_bool(&paths.db, settings::KEY_RECORD_HOTKEY_ENABLED, on)?;
            if let Err(e) = apply_hotkey(&app, on) {
                // 注册失败（键被占用等）→ 把开关退回关闭，别让界面显示"已开启"却无效
                let _ = settings::set_bool(&paths.db, settings::KEY_RECORD_HOTKEY_ENABLED, false);
                let _ = apply_hotkey(&app, false);
                return Err(e);
            }
        }
        "autostartEnabled" => {
            let on = value == "true";
            settings::set_bool(&paths.db, settings::KEY_AUTOSTART_ENABLED, on)?;
            apply_autostart(&app, on)?;
        }
        "recordSaveDir" => {
            let trimmed = value.trim().to_string();
            if !trimmed.is_empty() {
                let p = std::path::PathBuf::from(&trimmed);
                if !p.is_dir() {
                    return Err(format!("目录不存在：{trimmed}"));
                }
            }
            // 改路径前先把「当前目录」记成"上一次的目录"，
            // 这样搬运时能找到它（否则老录音会变孤儿）
            let before = record_save_dir(&paths.db, &paths.media);
            settings::set(
                &paths.db,
                settings::KEY_SAVE_DIR_PREV,
                &before.to_string_lossy(),
            )?;

            settings::set(&paths.db, settings::KEY_SAVE_DIR, &trimmed)?;

            // 改了路径就把已有录音搬过去，否则老录音会留在旧目录里
            // （界面上还在，但"清理/删除"要走两个根才找得到 —— 干脆搬干净）
            let moved = move_existing_recordings(&paths.db, &paths.media)?;
            if moved > 0 {
                eprintln!("[settings] 已迁移 {moved} 个录音到新目录");
            }

            // 新目录要能播放，得进 asset 白名单（重启前立即生效）
            let rec = record_save_dir(&paths.db, &paths.media);
            let _ = app.asset_protocol_scope().allow_directory(&rec, true);
        }
        "recordHotkey" => {
            let trimmed = value.trim();
            if trimmed.is_empty() {
                return Err("快捷键不能为空".to_string());
            }
            settings::set(&paths.db, settings::KEY_RECORD_HOTKEY, trimmed)?;
            // 若已开启，立即按新键重新注册
            if settings::get_bool(&paths.db, settings::KEY_RECORD_HOTKEY_ENABLED) {
                apply_hotkey(&app, true)?;
            }
        }

        // ---- AI 分析（P6-b/c/d）----
        "aiEnabled" => {
            let on = value == "true";
            // 开启前必须有 key，否则界面会显示"已开启"却每次都失败
            if on {
                let key = settings::get(&paths.db, settings::KEY_AI_API_KEY)
                    .ok()
                    .flatten()
                    .unwrap_or_default();
                if key.trim().is_empty() {
                    return Err(
                        "请先填入 API Key，再打开 AI 分析开关（转写与实时字幕不受影响）"
                            .to_string(),
                    );
                }
            }
            settings::set_bool(&paths.db, settings::KEY_AI_ENABLED, on)?;
        }
        "aiApiKey" => {
            // 只存不校验：校验交给「测试连接」按钮，避免用户填一半就被拦住
            settings::set(&paths.db, settings::KEY_AI_API_KEY, value.trim())?;
        }
        "aiBaseUrl" => {
            let trimmed = value.trim().trim_end_matches('/').to_string();
            if !trimmed.is_empty() && !trimmed.starts_with("http") {
                return Err("base url 必须以 http(s):// 开头".to_string());
            }
            settings::set(&paths.db, settings::KEY_AI_BASE_URL, &trimmed)?;
        }
        "aiModel" => {
            let trimmed = value.trim();
            if trimmed.is_empty() {
                return Err("模型名不能为空".to_string());
            }
            settings::set(&paths.db, settings::KEY_AI_MODEL, trimmed)?;
        }
        "chatWeb" => {
            settings::set_bool(&paths.db, settings::KEY_CHAT_WEB, value == "true")?;
        }
        "aiAutoChapters" => {
            settings::set_bool(&paths.db, settings::KEY_AI_AUTO_CHAPTERS, value == "true")?;
        }
        "aiProvider" => {
            // 预设 id（deepseek / openai / … / custom）。只记"选的是哪一项"，
            // 地址与模型名仍然单独存，所以用户随时可以从预设切回自定义。
            settings::set(&paths.db, settings::KEY_AI_PROVIDER, value.trim())?;
        }
        "aiThinking" => {
            // 思考档位（用户 2026-09 要求：让用户自己选）。
            // 白名单校验：值会被原样翻译成发往 API 的参数，不能是任意字符串。
            let v = value.trim().to_lowercase();
            if !settings::THINKING_LEVELS.contains(&v.as_str()) {
                return Err(format!(
                    "思考档位只支持 {}（现在是 {v}）",
                    settings::THINKING_LEVELS.join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_AI_THINKING, &v)?;
        }
        "livePace" => {
            // 实时字幕频率档（用户 2026-10-04）：白名单校验，值会被翻译成 worker 的调度参数
            let v = value.trim().to_lowercase();
            if !settings::LIVE_PACES.iter().any(|(k, _, _, _)| *k == v) {
                return Err(format!(
                    "实时字幕频率只支持 {}（现在是 {v}）",
                    settings::LIVE_PACES.iter().map(|(k, _, _, _)| *k).collect::<Vec<_>>().join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_LIVE_PACE, &v)?;
        }
        "aiDict" => {
            // 课程词表 / 用户词典（用户 2026-10-03 第四件事）：
            // 分析时作为"权威写法"交给模型。只做长度限制，内容不校验 ——
            // 用户写什么术语是他的事，我们不该猜。
            let v = value.trim();
            if v.chars().count() > 8000 {
                return Err("课程词表太长了（上限 8000 字）；建议只留最常听错的专业术语".to_string());
            }
            settings::set(&paths.db, settings::KEY_AI_DICT, v)?;
        }
        "micGain" => {
            let v: f64 = value
                .trim()
                .parse()
                .map_err(|_| "麦克风增益必须是数字（1 / 2 / 4 / 8）".to_string())?;
            if !(0.5..=32.0).contains(&v) {
                return Err("麦克风增益超出范围（0.5 ~ 32）".to_string());
            }
            settings::set(&paths.db, settings::KEY_MIC_GAIN, &v.to_string())?;
        }
        "liveModel" => {
            let trimmed = value.trim();
            const ALLOWED: [&str; 5] = ["tiny", "base", "small", "medium", "turbo"];
            if !ALLOWED.contains(&trimmed) {
                return Err(format!(
                    "实时字幕模型只支持 {}（现在是 {trimmed}）",
                    ALLOWED.join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_LIVE_MODEL, trimmed)?;
        }
        "asrLang" => {
            // 语音识别语言：`auto` 或语言码。钉死语言能显著改善准确率
            // （whisper 逐窗猜语言时，几秒的小窗口经常猜成别的语种）。
            let v = value.trim().to_lowercase();
            if v != "auto" && !settings::TARGET_LANGS.contains(&v.as_str()) {
                return Err(format!(
                    "不支持的语言：{value}（auto 或 {}）",
                    settings::TARGET_LANGS.join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_ASR_LANG, &v)?;
        }
        "asrLang2" => {
            // 第二语言（可选）：语言课老师说两种语言时用。判定只在
            // {主语言, 第二语言} 里挑，且要明显占优才切 —— 见 settings.rs。
            let v = value.trim().to_lowercase();
            if v != "none" && !settings::TARGET_LANGS.contains(&v.as_str()) {
                return Err(format!(
                    "不支持的语言：{value}（none 表示不启用，或 {}）",
                    settings::TARGET_LANGS.join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_ASR_LANG2, &v)?;
        }
        // ---- 转写后自动翻译 + 目标语言（2026-09 用户要求）----
        "autoTranslate" => {
            settings::set_bool(&paths.db, settings::KEY_AUTO_TRANSLATE, value == "true")?;
        }
        // ---- 外观（液态玻璃）：主题与特效强度 ----
        "theme" => {
            let v = value.trim().to_lowercase();
            if !settings::THEMES.contains(&v.as_str()) {
                return Err(format!("不支持的主题：{value}"));
            }
            settings::set(&paths.db, settings::KEY_THEME, &v)?;
        }
        // 侧边栏「文件夹」分类栏折叠状态（前端切换后写库，重开保持）
        "foldersCollapsed" => {
            settings::set_bool(&paths.db, settings::KEY_FOLDERS_COLLAPSED, value == "true")?;
        }
        "fx" => {
            let v = value.trim().to_lowercase();
            if !settings::FX_LEVELS.contains(&v.as_str()) {
                return Err(format!("不支持的特效档位：{value}"));
            }
            settings::set(&paths.db, settings::KEY_FX, &v)?;
        }
        "targetLang" => {
            let code = value.trim().to_lowercase();
            if !settings::TARGET_LANGS.contains(&code.as_str()) {
                return Err(format!(
                    "不支持的目标语言：{code}（可选：{}）",
                    settings::TARGET_LANGS.join(" / ")
                ));
            }
            settings::set(&paths.db, settings::KEY_TARGET_LANG, &code)?;
        }
        other => return Err(format!("未知设置项：{other}")),
    }

    Ok(settings::snapshot(&paths.db))
}

/// 拉取当前配置的服务商支持的模型列表（`GET {base}/models`）。
///
/// 内置预设里的模型名会过时，这个按钮让用户直接问服务商要真实可用的型号；
/// 对自建网关 / Ollama 也一样有效（只要它兼容 OpenAI 的 /models）。
#[tauri::command]
pub async fn list_ai_models() -> Result<Vec<String>, String> {
    let paths = app_paths();
    let cfg = settings::ai_config(&paths.db).ok_or_else(|| {
        "还没配好：请先填入 API Key，并打开「启用 AI 分析」".to_string()
    })?;
    tauri::async_runtime::spawn_blocking(move || analysis::list_models(&cfg, 25))
        .await
        .map_err(|e| format!("拉取模型列表失败：{e}"))?
}

/// 弹出原生文件夹选择框，返回用户选的目录（取消返回空串）
#[tauri::command]
pub async fn pick_directory(app: AppHandle, title: String) -> Result<String, String> {
    use tauri_plugin_dialog::DialogExt;

    let (tx, rx) = std::sync::mpsc::channel::<Option<String>>();
    app.dialog()
        .file()
        .set_title(if title.trim().is_empty() {
            "选择录音保存目录".to_string()
        } else {
            title
        })
        .pick_folder(move |picked| {
            let s = picked.map(|p| p.to_string()).unwrap_or_default();
            let _ = tx.send(Some(s));
        });

    // 对话框是异步回调，这里等它（阻塞在 spawn_blocking 里，不会卡 UI 线程）
    match rx.recv_timeout(std::time::Duration::from_secs(300)) {
        Ok(Some(s)) => Ok(s),
        Ok(None) => Ok(String::new()),
        Err(_) => Err("选择目录超时".to_string()),
    }
}

/// 模态对话框打开期间**临时停用全局快捷键**（用户 2026-09）。
///
/// 为什么需要：录音快捷键是 OS 级注册（tauri-plugin-global-shortcut），
/// 前端拦不住 —— 在对话框里打字时如果刚好凑成快捷键，会真的开始/结束录音。
/// 关闭对话框时按设置恢复。
#[tauri::command]
pub async fn suspend_hotkey(app: AppHandle, suspend: bool) -> Result<(), String> {
    let paths = app_paths();
    if suspend {
        apply_hotkey(&app, false)
    } else {
        let enabled = settings::get_bool(&paths.db, settings::KEY_RECORD_HOTKEY_ENABLED);
        apply_hotkey(&app, enabled)
    }
}

/// 打开录音保存目录（“打开所在文件夹”按钮用）
#[tauri::command]
pub async fn open_record_save_dir() -> Result<String, String> {
    let paths = app_paths();
    let dir = record_save_dir(&paths.db, &paths.media);
    std::fs::create_dir_all(&dir).map_err(|e| format!("建目录失败：{e}"))?;
    open_in_explorer(&dir)
}
