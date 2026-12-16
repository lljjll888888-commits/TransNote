//! 启动：WebView2 数据目录钉进安装目录 + `setup` 闭包里的收尾
//! （创建目录 / 恢复快捷键与自启 / 精校状态降级 / 后台去重）。
//!
//! ⚠️ 启动顺序有讲究，下面每一步的先后一行都不能变。

use std::sync::atomic::AtomicBool;
use std::sync::Arc;

use tauri::{Emitter, Manager};

use crate::media_paths::record_save_dir;
use crate::paths::{init_app_paths, log_paths, provisional_webview_dir, APP_PATHS, BUSY};
use crate::settings_cmd::{apply_autostart, apply_hotkey, autostart_command, autostart_state};
use crate::{app_paths, busy_flag, db, settings};

pub(crate) fn pin_webview_data_dir() {
    // WebView2 的用户数据目录默认落在 %LOCALAPPDATA%\<bundle id>（实测能涨到 1.6 GB）。
    // 启动器会设 WEBVIEW2_USER_DATA_FOLDER，但用户**直接双击 transnote-app.exe** 时不会 ——
    // 所以这里在创建窗口之前，用和数据目录同一套规则把它钉进安装目录
    // （用户 2026-10-03 的要求：装到哪个目录，东西就都在那个目录）。
    if std::env::var_os("WEBVIEW2_USER_DATA_FOLDER").is_none() {
        if let Some(dir) = provisional_webview_dir() {
            let _ = std::fs::create_dir_all(&dir);
            std::env::set_var("WEBVIEW2_USER_DATA_FOLDER", &dir);
        }
    }
}

pub(crate) fn setup(app: &mut tauri::App) -> Result<(), Box<dyn std::error::Error>> {
    let paths = init_app_paths(app.handle())?;

    for dir in [
        &paths.data,
        &paths.subtitles,
        &paths.media,
        &paths.work,
        &paths.models,
    ] {
        std::fs::create_dir_all(dir)
            .map_err(|e| format!("创建目录失败 {}：{e}", dir.display()))?;
    }

    // 播放器用 asset:// 协议读本地视频。tauri.conf.json 里的 scope 写的是
    // `$APPLOCALDATA/media/**`，只在旧布局（数据放 AppData）下有效；
    // 便携模式下数据目录变了，必须在这里把实际 media 目录补进白名单，
    // 否则视频能下载却播不出来。
    app.asset_protocol_scope()
        .allow_directory(&paths.media, true)
        .map_err(|e| format!("注册媒体目录访问权限失败 {}：{e}", paths.media.display()))?;

    db::init(&paths.db)?;

    // 用户设了自定义录音目录就把它也放进 asset 白名单（播放器要能读）
    let rec_dir = record_save_dir(&paths.db, &paths.media);
    if rec_dir != paths.media {
        let _ = app.asset_protocol_scope().allow_directory(&rec_dir, true);
        eprintln!("[paths] 录音保存目录 = {}", rec_dir.display());
    }

    let _ = APP_PATHS.set(paths);
    let _ = BUSY.set(Arc::new(AtomicBool::new(false)));

    log_paths();

    // 恢复用户上次的开关状态。默认关闭 —— 读不到就不注册、不自启。
    {
        let p = app_paths();
        let hotkey_on = settings::get_bool(&p.db, settings::KEY_RECORD_HOTKEY_ENABLED);
        if hotkey_on {
            if let Err(e) = apply_hotkey(app.handle(), true) {
                eprintln!("[hotkey] 恢复失败：{e}");
            }
        }

        // 自启状态以注册表为准：如果用户之前开了、但注册表项被外部删了（或被指向了
        // 旧的编译产物），就按设置重新写一遍，保证它始终指向启动器。
        let want = settings::get_bool(&p.db, settings::KEY_AUTOSTART_ENABLED);
        let (actual_on, actual_cmd) = autostart_state();
        let expect = autostart_command();
        if want && (!actual_on || actual_cmd != expect) {
            eprintln!("[autostart] 注册表项缺失或不匹配（实际={actual_cmd}），按设置重写");
            if let Err(e) = apply_autostart(app.handle(), true) {
                eprintln!("[autostart] 重写失败：{e}");
            }
        } else if !want && actual_on {
            eprintln!("[autostart] 设置已关闭但注册表还在，按设置删除");
            let _ = apply_autostart(app.handle(), false);
        }
    }

    // ---- 启动时收拾"上次崩溃留下的精校中状态"----
    //
    // 用户点了暂停就去上课、或者程序被杀过，库里可能留着 refine_state='running'
    // 但没有任何任务在跑。不收拾的话那条内容永远显示"正在精校…"，
    // 界面按钮一直是忙的 —— 而进度其实好好地在库里，续跑即可。
    match db::demote_stale_refine_running(&app_paths().db) {
        Ok(0) => {}
        Ok(n) => eprintln!("[refine] 启动清理：{n} 条内容从'精校中'改判为'已暂停'（可继续）"),
        Err(e) => eprintln!("[refine] 启动清理失败：{e}"),
    }

    // ---- 启动时后台收拾"连续重复段"（用户 2026-09-30 要求"以后也绝对不能出现"）----
    //
    // 落库那条路（精校保存前）已经会合并；这里兜的是**已经存进库的**、
    // 以及任何绕过那条路写进来的重复。纯文本处理，不碰网络也不碰模型，
    // 几十条内容也就几十毫秒，所以放后台线程、不拖慢启动。
    {
        let p = app_paths();
        let app2 = app.handle().clone();
        std::thread::spawn(move || {
            // 正在转写/精校时先不抢（那条路自己会合并，抢着改会让下标对不上）
            if busy_flag().load(std::sync::atomic::Ordering::SeqCst) {
                eprintln!("[dedupe] 有任务在跑，本次跳过（下次启动再来）");
                return;
            }
            match db::dedupe_all_transcripts(&p.db) {
                Ok((0, 0)) => eprintln!("[dedupe] 库里没有连续重复的段（干净）"),
                Ok((n, cut)) => {
                    let msg = format!(
                        "已合并 {n} 条内容里的 {cut} 处完全重复的段（whisper 在没听清的片段上会成串重复同一句）"
                    );
                    eprintln!("[dedupe] {msg}");
                    let _ = app2.emit("analysis://log", msg);
                }
                Err(e) => eprintln!("[dedupe] 失败：{e}"),
            }
        });
    }

    // 主线程卡顿诊断：只有设了 TRANSNOTE_UI_DIAG=1 才开（2026-10-17 排查滚动 / 最大化卡顿，见 ui_diag.rs）
    crate::ui_diag::start_if_enabled(app);

    Ok(())
}
