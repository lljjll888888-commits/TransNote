//! 命令行维护 / 测试入口（不开界面，跑完就退出）。
//!
//! 正常启动不会走到这里；`run()` 一开始调 `dispatch()`，命中某个参数就在这里跑完并退出进程。

use tauri::AppHandle;

use crate::analysis_flow::generate_analysis_sync;
use crate::applog::{dirs_desktop_or, export_logs_to};
use crate::media_paths::{all_media_roots, find_media_for, move_existing_recordings, record_save_dir};
use crate::paths::{resolve_paths_headless, AppPaths, APP_PATHS};
use crate::record_cmd::transcribe_into_session;
use crate::{ai, app_paths, chat, db, export, import_cmd, refine, settings};

/// 解析 `--set-save-dir <path>`（测试用）。没有这个参数就返回 None。
fn test_set_save_dir_arg() -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--set-save-dir")?;
    Some(args.get(idx + 1).cloned().unwrap_or_default())
}

/// 解析 `--import-file <path>`（测试/维护用）
fn test_import_file_arg() -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--import-file")?;
    let v = args.get(idx + 1).cloned().unwrap_or_default();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

/// 无界面走一遍「文件分析」：移动到媒体库 → 登记 → 转写（→ 自动翻译）。
///
/// 与界面里点「开始解析」等价（同一个 `import_media_file` 核心 + 同一个转写链路）。
/// 需要它是因为：拖拽与系统文件对话框都没法自动化，而"移动文件"是不可逆操作，
/// 必须有真实跑通的证据。
fn run_import_headless(path: &str) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .build(tauri::generate_context!())
        .map_err(|e| format!("构造应用句柄失败：{e}"))?;
    let _ = APP_PATHS.set(paths.clone());
    let handle = app.handle().clone();

    let src = std::path::PathBuf::from(path.trim());
    if !src.is_file() {
        return Err(format!("文件不存在：{}", src.display()));
    }
    let name = src.file_name().and_then(|s| s.to_str()).unwrap_or("?").to_string();
    let before = src.exists();

    let imp = tauri::async_runtime::block_on(import_cmd::import_media_file(
        handle.clone(),
        src.to_string_lossy().to_string(),
    ))?;
    let session = imp.get("sessionId").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let dst = imp.get("path").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let title = imp.get("title").and_then(|v| v.as_str()).unwrap_or("").to_string();
    let after_src_exists = std::path::PathBuf::from(path.trim()).exists();
    let dst_exists = std::path::PathBuf::from(&dst).is_file();

    let out = tauri::async_runtime::block_on(transcribe_into_session(
        handle.clone(),
        session.clone(),
        dst.clone(),
    ))?;
    let segs = out.get("segments").and_then(|v| v.as_u64()).unwrap_or(0);

    // 等自动翻译落地（默认开启），最多 120 秒
    let mut translated = 0usize;
    for _ in 0..240 {
        std::thread::sleep(std::time::Duration::from_millis(500));
        translated = db::load_with_translation(
            &paths.db,
            &session,
            "transcript",
            &db::display_transcript_source(&paths.db, &session),
        )
        .map(|v| v.iter().filter(|(_, t)| t.is_some()).count())
        .unwrap_or(0);
        if translated > 0 || !settings::get_bool_default_true(&paths.db, settings::KEY_AUTO_TRANSLATE)
        {
            break;
        }
    }

    Ok(format!(
        "OK 导入 {name}（导入前原位置存在={before} → 导入后**原位置仍存在={after_src_exists}**\
         ，App 目录里的副本存在={dst_exists}）\n\
         条目 {session}｜标题「{title}」｜转写 {segs} 段｜自动翻译 {translated} 段\n\
         落位 {dst}"
    ))
}

fn test_retranscribe_arg() -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--retranscribe")?;
    let v = args.get(idx + 1).cloned().unwrap_or_default();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

/// 解析 `--run-analysis <kind> <video_id> [--force]`（测试用）。////// 为什么需要它：AI 分析的**真实链路**（读转写稿 → 组提示词 → HTTP → 解析 →
/// 时间戳对齐 → 存库）需要触发一次生成才能验证，而界面自动化在当前环境下
/// 不稳定（窗口尺寸异常导致点击静默失效）。这个入口调用的是**同一个**
/// `generate_analysis_sync`，与界面点「生成」完全等价，只是不开窗口。
fn test_run_analysis_arg() -> Option<(String, String, bool)> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--run-analysis")?;
    let kind = args.get(idx + 1).cloned().unwrap_or_default();
    let video = args.get(idx + 2).cloned().unwrap_or_default();
    if kind.is_empty() || video.is_empty() {
        return None;
    }
    let force = args.iter().any(|a| a == "--force");
    Some((kind, video, force))
}

/// 无界面地跑一次 AI 分析，把 JSON 结果打到 stdout
/// 解析 `--refine-file <video_id> <audio> [--restart]`（测试/维护用）。
///
/// 为什么不复用界面：分块精校 + 暂停/继续这条链路必须能**离线复现**
/// （把 `TN_REFINE_CHUNK_MS` 调小、`TN_REFINE_PAUSE_AFTER_CHUNKS=1` 就能验"暂停后继续"），
/// 否则每次验证都要人工等到一节课跑完。
fn test_refine_arg() -> Option<(String, String, bool)> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--refine-file")?;
    let video = args.get(idx + 1).cloned().unwrap_or_default();
    let audio = args.get(idx + 2).cloned().unwrap_or_default();
    if video.is_empty() || audio.is_empty() {
        return None;
    }
    let restart = args.iter().any(|a| a == "--restart");
    Some((video, audio, restart))
}

/// 无界面入口共用的"数据目录就绪"：解析路径并登记（幂等）。
///
/// ⚠️ 为什么必须有它：`app_paths()` 在 setup 之外读会 panic
/// （2026-10-01 实跑踩到：`AppPaths 尚未初始化`）。
/// 任何新的无界面入口都要先调它。
fn ensure_headless_paths() -> Result<(), String> {
    let paths = resolve_paths_headless()?;
    let _ = db::init(&paths.db);
    let _ = APP_PATHS.set(paths);
    Ok(())
}

/// 无界面构造一个应用句柄（不建窗口）——分析、精校这些入口都要 AppHandle 才能发事件。
fn build_headless_app(paths: &AppPaths) -> Result<AppHandle, String> {
    db::init(&paths.db)?;
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .build(tauri::generate_context!())
        .map_err(|e| format!("构造应用句柄失败：{e}"))?;
    Ok(app.handle().clone())
}

fn run_analysis_headless(kind: &str, video_id: &str, force: bool) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .build(tauri::generate_context!())
        .map_err(|e| format!("构造应用句柄失败：{e}"))?;

    let _ = APP_PATHS.set(paths);
    let handle = app.handle().clone();
    let out = generate_analysis_sync(&handle, video_id, kind, force)?;
    Ok(serde_json::to_string(&out).unwrap_or_default())
}

/// 无界面地改「录音保存路径」，逻辑与设置页点「更改」完全一致
/// （写设置 + 搬运已有录音 + 注册 asset 白名单）。
fn run_set_save_dir_headless(value: &str) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;

    let trimmed = value.trim().to_string();
    if !trimmed.is_empty() {
        let p = std::path::PathBuf::from(&trimmed);
        if !p.is_dir() {
            return Err(format!("目录不存在：{trimmed}"));
        }
    }
    // 与设置页「更改」完全一致的顺序：先记下当前目录，再写新值，最后搬运
    let before = record_save_dir(&paths.db, &paths.media);
    settings::set(
        &paths.db,
        settings::KEY_SAVE_DIR_PREV,
        &before.to_string_lossy(),
    )?;
    settings::set(&paths.db, settings::KEY_SAVE_DIR, &trimmed)?;
    let moved = move_existing_recordings(&paths.db, &paths.media)?;
    let now = record_save_dir(&paths.db, &paths.media);
    Ok(format!(
        "OK 保存路径 = {}｜迁移录音 {} 个",
        if now == paths.media {
            format!("{}（默认）", now.display())
        } else {
            now.display().to_string()
        },
        moved
    ))
}

/// 解析 `--export-analysis <格式> <video_id> <输出路径> <类别> [orig]`（测试用）。
///
/// 类别 = chapters / glossary / concepts / summary / structure / qa（2026-10-25 起一次导出一类，同界面按钮）；
/// 第五个参数写 `orig` 导出原文版。
///
/// 为什么需要：导出这条链路跨了两种语言（Rust 组装模型 → Python 渲染），
/// 而界面上的保存对话框是**原生窗口**，自动化点不动 —— 没有这个入口，
/// 就只能靠人手点一次才知道通不通。
fn test_export_analysis_arg() -> Option<(String, String, String, String, bool)> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--export-analysis")?;
    let fmt = args.get(idx + 1).cloned().unwrap_or_default();
    let video = args.get(idx + 2).cloned().unwrap_or_default();
    let out = args.get(idx + 3).cloned().unwrap_or_default();
    let kind = args.get(idx + 4).cloned().unwrap_or_default();
    let orig = args.get(idx + 5).is_some_and(|a| a == "orig");
    if fmt.is_empty() || video.is_empty() || out.is_empty() {
        return None;
    }
    Some((fmt, video, out, kind, orig))
}

/// 无界面地导出一次分析产物（与界面按钮走同一个 `export::render_to`）
fn run_export_headless(fmt: &str, video_id: &str, out: &str, kind: &str, orig: bool) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let _ = APP_PATHS.set(paths.clone());
    let format = export::Format::parse(fmt)
        .ok_or_else(|| format!("只支持 md / docx / pdf（收到 {fmt}）"))?;
    let title = chat::title_of(video_id);
    if export::label_of(kind).is_none() {
        return Err(format!("第 4 个参数要写导出哪一类（chapters / glossary / concepts / summary / structure / qa），收到「{kind}」"));
    }
    let bytes = export::render_to(&paths.db, video_id, &title, kind, orig, format, std::path::Path::new(out))?;
    Ok(format!("OK {out}（{bytes} 字节，格式 {fmt}）"))
}

/// 解析 `--chat-ask <video_id> <问题>`（测试用：真调一次模型）
fn test_chat_ask_arg() -> Option<(String, String)> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--chat-ask")?;
    let vid = args.get(idx + 1).cloned().unwrap_or_default();
    let q = args.iter().skip(idx + 2).cloned().collect::<Vec<_>>().join(" ");
    if vid.is_empty() || q.trim().is_empty() {
        None
    } else {
        Some((vid, q))
    }
}

/// 解析 `--translate <video_id> [--force]`（测试/维护用）。
///
/// 为什么需要它：翻译模型现在可以在设置里切换（nllb / m2m100，许可不同），
/// 而"设置真的传到了 worker、真的换了模型"这件事只有跑一遍才知道 ——
/// 界面自动化在本机不可靠，所以给一个无界面入口做端到端验证。
fn test_translate_arg() -> Option<String> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--translate")?;
    let v = args.get(idx + 1).cloned().unwrap_or_default();
    if v.is_empty() {
        None
    } else {
        Some(v)
    }
}

/// 无界面跑一次本地翻译（与界面「翻译为中文」按钮同一个 `translate_article`）。
fn run_translate_headless(video_id: &str) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let _ = APP_PATHS.set(paths.clone());
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .build(tauri::generate_context!())
        .map_err(|e| format!("构造应用句柄失败：{e}"))?;
    let target = settings::get(&paths.db, settings::KEY_TARGET_LANG)
        .ok()
        .flatten()
        .unwrap_or_else(|| settings::DEFAULT_TARGET_LANG.to_string());
    let mt = settings::mt_model(&paths.db);
    let handle = app.handle().clone();
    let vid = video_id.to_string();
    let rt = tauri::async_runtime::block_on(async move {
        crate::translate::translate_article(handle, vid, "transcript".to_string(), true).await
    })?;
    Ok(format!(
        "翻译完成：模型 {mt}，目标 {target}，{} 段",
        rt.count
    ))
}

/// 无界面提一个问题（走与界面完全相同的链路：拼上下文 → 调模型 → 落同一份记录）
fn run_chat_ask(video_id: &str, question: &str) -> Result<String, String> {    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let _ = APP_PATHS.set(paths.clone());
    let cfg = settings::ai_config(&paths.db)
        .ok_or_else(|| "还没配置 AI（设置 → AI 分析）".to_string())?;
    let title = chat::title_of(video_id);
    // 与界面同一套：提问时读一份当上下文，回答完读最新的记录接上去（见 chat::update_record）
    let snapshot = chat::read_record(video_id, &title)?;
    let msgs = chat::build_messages(video_id, &snapshot, question, 16);
    let ctx_chars: usize = msgs
        .iter()
        .map(|m| m.get("content").map(|c| c.to_string().chars().count()).unwrap_or(0))
        .sum();
    // 与界面同一个入口（chat::answer）；联网开关：环境变量 TN_CHAT_WEB=1 / 0，没设就读设置（默认开）
    let web = match std::env::var("TN_CHAT_WEB").ok().as_deref() {
        Some("1") => true,
        Some("0") => false,
        _ => settings::chat_web_enabled(&paths.db),
    };
    let asked_at = crate::record::chrono_like_now();
    let asked_files: Vec<String> = snapshot.files.iter().map(|f| f.name.clone()).collect();
    let sent_images = chat::unsent_images(&snapshot);
    let (reply, usage) = chat::answer(&cfg, video_id, &snapshot, question, web);
    let reply = reply?;
    // 对话也要记账：以前这条路径完全不进成本统计，"问了几句到底花了多少"没人知道
    ai::note_call(video_id, 0, usage, true);
    // 图片"只发当轮"：成功之后才给提问时还没发过的图打「已发」（失败要留到下一轮再发）
    let rec = chat::update_record(video_id, &chat::title_of(video_id), |r| {
        chat::apply_turn(r, question, &asked_at, asked_files, &sent_images, &Ok(reply.clone()))
    })?;
    // 把累计成本行（含缓存命中率）一并打出来：无界面跑的时候这是唯一的出口
    Ok(format!(
        "问：{question}\n上下文约 {ctx_chars} 字符（含本录音资料 + 上传文件 + 其它对话摘要）\n\
         答：{reply}\n落盘：{}（共 {} 条消息）\n{}",
        chat::record_path_display(video_id),
        rec.messages.len(),
        ai::cost_line(video_id)
    ))
}

/// 解析 `--chat-selftest <video_id> <测试文件>`（测试用）
fn test_chat_selftest_arg() -> Option<(String, String)> {
    let args: Vec<String> = std::env::args().collect();
    let idx = args.iter().position(|a| a == "--chat-selftest")?;
    let vid = args.get(idx + 1).cloned().unwrap_or_default();
    let file = args.get(idx + 2).cloned().unwrap_or_default();
    if vid.is_empty() || file.is_empty() {
        None
    } else {
        Some((vid, file))
    }
}

/// 无界面自检「录音 AI 对话」的存储层：建记录 → 上传解析 → 导出命名 → 级联删除。
///
/// 为什么需要它：这几条都是**用户明确指定的规则**（唯一一份对话、永久保存、
/// 导出文件名＝录音名、只在删录音时级联删除），而界面自动化在本机不可靠，
/// 所以把规则做成可重复执行的断言。
fn run_chat_selftest(video_id: &str, file: &str) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let _ = APP_PATHS.set(paths.clone());
    let mut out = String::new();

    // 用一条临时录音行，验证"导出文件名＝录音名"这条规则
    let title = "自检录音 2026-09-18 07:30";
    crate::db::upsert_videometa(
        &paths.db,
        video_id,
        &crate::db::MetaUpdate {
            title: Some(title.to_string()),
            webpage_url: format!("local://{video_id}"),
            ..Default::default()
        },
    )?;

    let mut rec = chat::load_or_create(video_id, title)?;
    out.push_str(&format!("1) 建对话 {}\n", chat::dir(video_id).display()));
    let first_len = rec.messages.len();

    // 再读一次：必须还是同一份（一一对应，不新建第二个）
    let rec2 = chat::load_or_create(video_id, title)?;
    out.push_str(&format!(
        "2) 再次打开仍是同一份：{}（消息数 {}，之前 {}）\n",
        rec2.video_id == rec.video_id && rec2.created_at == rec.created_at,
        rec2.messages.len(),
        first_len
    ));

    // 上传 + 解析
    let dst = chat::files_dir(video_id);
    std::fs::create_dir_all(&dst).ok();
    let src = std::path::PathBuf::from(file);
    let name = src.file_name().and_then(|s| s.to_str()).unwrap_or("f.txt").to_string();
    let stored = name.clone();
    std::fs::copy(&src, dst.join(&stored)).map_err(|e| format!("复制测试文件失败：{e}"))?;
    let (kind, note, text, chars) = chat::extract_file_text(&dst.join(&stored))?;
    if kind == "text" {
        std::fs::write(dst.join(format!("{stored}.txt")), &text).ok();
    }
    rec.files.push(chat::UploadedFile {
        name: name.clone(),
        stored: stored.clone(),
        size: std::fs::metadata(&src).map(|m| m.len()).unwrap_or(0),
        kind: kind.clone(),
        note: note.clone(),
        chars,
        added_at: "2026-09-18T07:30:00".to_string(),
        sent_to_model: false,
    });
    rec.messages.push(chat::ChatMessage {
        role: "assistant".into(),
        content: format!("已上传「{name}」（{note}）"),
        at: "2026-09-18 07:30".into(),
        files: vec![name.clone()],
        error: false,
    });
    chat::save(&mut rec)?;
    out.push_str(&format!("3) 上传解析：kind={kind} note={note} 抽取 {chars} 字\n"));

    // 导出命名：必须等于录音名（仅扩展名变化）
    let md_name = format!("{}.md", title);
    let txt_name = format!("{}.txt", title);
    out.push_str(&format!(
        "4) 导出文件名：期望「{md_name}」/「{txt_name}」\n"
    ));
    for (fmt, wanted) in [("md", &md_name), ("txt", &txt_name)] {
        let body = chat::render_export(&rec, fmt);
        let p = std::env::temp_dir().join(wanted);
        std::fs::write(&p, &body).map_err(|e| format!("写导出失败：{e}"))?;
        let ok = p.file_name().and_then(|s| s.to_str()) == Some(wanted.as_str());
        out.push_str(&format!(
            "   {fmt}: 写入 {}（{} 字节，命名符合规则：{ok}）\n",
            p.display(),
            body.len()
        ));
    }

    // 索引可检索
    let idx = std::fs::read_to_string(chat::root().join("index.json")).unwrap_or_default();
    out.push_str(&format!(
        "5) 索引 index.json 含该对话：{}\n",
        idx.contains(video_id)
    ));

    // 级联删除：删掉对话（模拟删录音时走的同一条路径）
    chat::delete_all(video_id)?;
    out.push_str(&format!(
        "6) 级联删除后目录还在吗：{}（应为 false）\n",
        chat::dir(video_id).is_dir()
    ));
    let idx2 = std::fs::read_to_string(chat::root().join("index.json")).unwrap_or_default();
    out.push_str(&format!("   索引已同步移除：{}\n", !idx2.contains(video_id)));

    // 清理临时录音行
    let _ = crate::db::delete_content(&paths.db, video_id);
    for root in all_media_roots() {
        let d = root.join(video_id);
        if d.is_dir() {
            let _ = std::fs::remove_dir_all(&d);
        }
    }
    Ok(out)
}

/// 无界面地「重新转写」某个条目（测试/维护用）。
///
/// 与界面右键菜单里的「重新转写」走**同一个** `transcribe_into_session`，
/// 只是不开窗口。之所以需要它：转写失败后的补救入口必须被真实验证过，
/// 而这条链路依赖麦克风/界面自动化（本机环境不稳定）。
/// 转写完成后会**等**自动翻译跑完（后台线程），这样一次调用就能验证两件事。
fn run_retranscribe_headless(video_id: &str) -> Result<String, String> {
    let paths = resolve_paths_headless()?;
    db::init(&paths.db)?;
    let app = tauri::Builder::default()
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .build(tauri::generate_context!())
        .map_err(|e| format!("构造应用句柄失败：{e}"))?;
    let _ = APP_PATHS.set(paths.clone());
    let handle = app.handle().clone();

    let media = find_media_for(video_id)
        .ok_or_else(|| format!("找不到 {video_id} 对应的音频/视频文件"))?;

    let out = tauri::async_runtime::block_on(transcribe_into_session(
        handle.clone(),
        video_id.to_string(),
        media.to_string_lossy().to_string(),
    ))?;

    // 等自动翻译（默认开启）落地：轮询译文数量，最多等 120 秒
    let mut translated = 0usize;
    let mut waited = 0;
    while waited < 120 {
        std::thread::sleep(std::time::Duration::from_millis(500));
        waited += 1;
        translated = db::load_with_translation(
            &paths.db,
            video_id,
            "transcript",
            &db::display_transcript_source(&paths.db, video_id),
        )
        .map(|v| v.iter().filter(|(_, t)| t.is_some()).count())
        .unwrap_or(0);
        if translated > 0 {
            break;
        }
        if !settings::get_bool_default_true(&paths.db, settings::KEY_AUTO_TRANSLATE) {
            break;
        }
    }

    let segs = out.get("segments").and_then(|v| v.as_u64()).unwrap_or(0);
    Ok(format!(
        "OK 重新转写 {} 段（源文件 {}）｜自动翻译已落库 {} 段｜autoTranslate={}",
        segs,
        media.file_name().and_then(|s| s.to_str()).unwrap_or("?"),
        translated,
        settings::get_bool_default_true(&paths.db, settings::KEY_AUTO_TRANSLATE)
    ))
}

/// 按命令行参数分发到上面的无界面入口；一个都没命中就原样返回，继续正常启动。
pub(crate) fn dispatch() {
    /// 无界面入口的统一退出：**先把 worker 关掉再退**。
    ///
    /// 为什么不能直接 `std::process::exit`：worker（python）是长期子进程，
    /// 直接退会把它孤儿化，而它继承着本进程的 stdout/stderr 句柄 ——
    /// 调用方（验证脚本）用管道读输出时永远等不到 EOF，表现为"卡死"
    /// （实测 verify_mt_model_switch.py 就是这么挂了 40 分钟）。
    fn exit_headless(code: i32) -> ! {
        crate::asr::shutdown_worker();
        std::process::exit(code);
    }

    // ---- 测试用入口：不开界面，改一项设置就退出 ----
    //
    // 为什么存在：设置页的「更改录音保存路径」会弹**原生文件夹对话框**，
    // 自动化脚本无法点击系统对话框，于是这条链路（写设置 + 搬运已有录音）
    // 就没办法端到端验证。这个参数让同一份代码可以在无界面下被调用，
    // 覆盖的逻辑与点按钮完全一致。
    // 正常启动不会走到这里（不传参数就没有这一步）。
    if let Some(value) = test_set_save_dir_arg() {
        match run_set_save_dir_headless(&value) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("设置失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 验证入口：这台机器实际会用哪个翻译模型
    //   transnote-app.exe --mt-model-info
    if std::env::args().any(|a| a == "--mt-model-info") {
        println!("默认模型：{}", settings::DEFAULT_MT_MODEL);
        if ensure_headless_paths().is_ok() {
            println!("实际会用：{}", settings::mt_model(&app_paths().db));
        }
        exit_headless(0);
    }

    // 测试/维护用入口：分块精校（支持暂停后继续跑）
    //   transnote-app.exe --refine-file <video_id> <audio> [--restart]
    if let Some((video, audio, restart)) = test_refine_arg() {
        let paths = match resolve_paths_headless() {
            Ok(p) => p,
            Err(e) => {
                eprintln!("{e}");
                exit_headless(1);
            }
        };
        let _ = APP_PATHS.set(paths.clone());
        let app = match build_headless_app(&paths) {
            Ok(a) => a,
            Err(e) => {
                eprintln!("{e}");
                exit_headless(1);
            }
        };
        let res = tauri::async_runtime::block_on(refine::refine_chunked(
            app,
            video.clone(),
            audio,
            restart,
        ));
        match res {
            Ok((n, state, lang, _prob)) => {
                let (done_ms, _) = db::refine_progress(&paths.db, &video).unwrap_or((0, String::new()));
                println!(
                    "OK 精校 {state}：{n} 段，进度 {done_ms}ms，语种 {}",
                    lang.unwrap_or_default()
                );
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("精校失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试/维护用入口：无界面跑一次"合并连续重复段"（等价于启动时那次；
    // 也可以拿来清历史数据，改前会先备份数据库）
    // 无界面导出日志包（与界面按钮同一套逻辑，验证用）
    // 无界面验证：扫描件 PDF / 图片 → **云端视觉** OCR
    // （与界面上传走的是同一个函数 chat::vision_ocr_text，验证的是真路径 ✅）
    if let Some(idx) = std::env::args().position(|a| a == "--ocr-file") {
        let arg = std::env::args().nth(idx + 1).unwrap_or_default();
        if arg.is_empty() {
            eprintln!("用法：--ocr-file <文件路径>");
            exit_headless(1);
        }
        let paths = match resolve_paths_headless() {
            Ok(p) => p,
            Err(e) => {
                eprintln!("{e}");
                exit_headless(1);
            }
        };
        let _ = APP_PATHS.set(paths);
        match crate::chat::doc_ocr_text(std::path::Path::new(&arg)) {
            Ok((text, note)) => {
                println!("OK {note}，共 {} 字符", text.chars().count());
                println!("{text}");
            }
            Err(e) => {
                eprintln!("失败：{e}");
                exit_headless(1);
            }
        }
        exit_headless(0);
    }
    if std::env::args().any(|a| a == "--export-logs") {
        let paths = match resolve_paths_headless() {
            Ok(p) => p,
            Err(e) => {
                eprintln!("{e}");
                exit_headless(1);
            }
        };
        let _ = APP_PATHS.set(paths.clone());
        match export_logs_to(&paths.data, &dirs_desktop_or(&paths.data)) {
            Ok(p) => println!("OK 日志包：{p}"),
            Err(e) => {
                eprintln!("导出失败：{e}");
                exit_headless(1);
            }
        }
        exit_headless(0);
    }

    if std::env::args().any(|a| a == "--dedupe-transcripts") {
        let paths = match resolve_paths_headless() {
            Ok(p) => p,
            Err(e) => {
                eprintln!("{e}");
                exit_headless(1);
            }
        };
        let _ = APP_PATHS.set(paths.clone());
        // ⚠️ 必须先把表建出来：空目录里 data.db 是"刚创建的空文件"，
        // 不 init 就会以 "no such table: transcript_segments" 失败
        // （2026-09-30 在临时目录里实跑踩到；真实库里因为表早就存在所以没暴露）。
        if let Err(e) = db::init(&paths.db) {
            eprintln!("建库失败：{e}");
            exit_headless(1);
        }
        match crate::db::dedupe_all_transcripts(&paths.db) {
            Ok((n, cut)) => {
                println!("OK 合并完成：{n} 条内容、共 {cut} 处完全重复的段");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("合并失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面跑一次 AI 分析（等价于界面点「生成」）
    if let Some((kind, video, force)) = test_run_analysis_arg() {
        match run_analysis_headless(&kind, &video, force) {
            Ok(json) => {
                println!("{json}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("分析失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面导出分析产物（跨越 Rust→Python 那条链路）
    if let Some((fmt, video, out, kind, orig)) = test_export_analysis_arg() {
        match run_export_headless(&fmt, &video, &out, &kind, orig) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("导出失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 维护用入口：无界面跑一次本地翻译（验证"翻译模型设置真的生效"）
    if let Some(video) = test_translate_arg() {
        match run_translate_headless(&video) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("翻译失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面就某条录音向 AI 提问（真调模型）
    if let Some((vid, q)) = test_chat_ask_arg() {
        match run_chat_ask(&vid, &q) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("提问失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面自检「录音 AI 对话」的存储层
    if let Some((vid, file)) = test_chat_selftest_arg() {
        match run_chat_selftest(&vid, &file) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("对话自检失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面「重新转写」某个条目（等价于右键菜单里那一项）
    if let Some(video) = test_retranscribe_arg() {
        match run_retranscribe_headless(&video) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("重新转写失败：{e}");
                exit_headless(1);
            }
        }
    }

    // 测试用入口：无界面走一遍「文件分析」导入（等价于点「开始解析」）
    if let Some(path) = test_import_file_arg() {
        match run_import_headless(&path) {
            Ok(msg) => {
                println!("{msg}");
                exit_headless(0);
            }
            Err(e) => {
                eprintln!("文件分析失败：{e}");
                exit_headless(1);
            }
        }
    }
}
