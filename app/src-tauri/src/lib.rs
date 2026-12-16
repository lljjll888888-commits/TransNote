pub mod ai;
pub mod analysis;
pub mod analysis_cmd;
pub mod analysis_flow;
pub mod applog;
pub mod asr;
pub mod chat;
pub mod cli;
pub mod db;
pub mod download;
pub mod export;
pub mod models;
pub mod models_cmd;
pub mod procjob;
pub mod notify;
pub mod paths;
pub mod library_cmd;
pub mod import_cmd;
pub mod media_paths;
pub mod record;
pub mod refine;
pub mod record_cmd;
pub mod refine_cmd;
pub mod settings;
pub mod settings_cmd;
pub mod startup;
pub mod storage_cmd;
pub mod subtitle;
pub mod transcribe;
pub mod translate;
pub mod ui_diag;
pub mod web_tools;

pub use analysis_cmd::{auto_chapters_after_transcribe, auto_translate_after_transcribe};
pub use applog::open_daily_log;
pub use media_paths::{record_save_dir, record_session_dir};
pub use paths::{app_paths, busy_flag, env_any, try_app_paths, AppPaths};


// ---------------------------------------------------------------------------
// Tauri 命令
//
// 注意：这些命令**不要**在 main.rs 里 `use` 进来再喂给 generate_handler!。
// #[tauri::command] 会把命令名同时注册进宏命名空间，重复导入会触发
// E0255「defined multiple times」。所以 Builder 也放在这里，main.rs 只调 run()。
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// 应用入口
// ---------------------------------------------------------------------------

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // 最先做：之后拉起的 whisper / 实时字幕 / 下载等子进程（含孙进程）都随本进程一起退出
    // （用户 2026-10-14：关掉软件后 whisper 还在后台占 200MB）。见 procjob.rs。
    procjob::install();

    cli::dispatch();

    startup::pin_webview_data_dir();

    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_global_shortcut::Builder::new().build())
        .setup(startup::setup)
        .invoke_handler(tauri::generate_handler![
            // 录音 AI 对话（每条录音唯一一份，永久保存；删录音时级联删除）
            chat::chat_get,
            chat::chat_upload,
            chat::chat_delete_file,
            chat::chat_ask,
            chat::chat_export,
            chat::export_analysis,
            library_cmd::extract_subtitles,
            library_cmd::smart_transcribe,
            library_cmd::open_cached,
            library_cmd::translate_article,
            library_cmd::translation_status,
            library_cmd::video_status,
            library_cmd::fetch_video,
            library_cmd::delete_video,
            storage_cmd::storage_overview,
            storage_cmd::cleanup_audio,
            library_cmd::delete_content,
            storage_cmd::open_media_dir,
            storage_cmd::open_user_guide,
            storage_cmd::open_external_url,
            library_cmd::list_folders,
            library_cmd::create_folder,
            library_cmd::rename_folder,
            library_cmd::delete_folder,
            library_cmd::move_to_folder,
            library_cmd::rename_content,
            library_cmd::list_marks,
            library_cmd::set_mark,
            library_cmd::clear_marks,
            record_cmd::record_devices,
            record_cmd::record_start,
            record_cmd::record_stop,
            record_cmd::record_pause,
            record_cmd::record_resume,
            record_cmd::record_cancel,
            record_cmd::record_status,
            settings_cmd::get_settings,
            settings_cmd::set_setting,
            settings_cmd::pick_directory,
            settings_cmd::open_record_save_dir,
            analysis_cmd::generate_chapters,
            analysis_cmd::generate_glossary,
            analysis_cmd::generate_summary,
            analysis_cmd::generate_structure,
            analysis_cmd::generate_analysis,
            analysis_cmd::content_languages,
            refine_cmd::refine_status,
            refine_cmd::refine_retry,
            refine_cmd::pause_refine,
            refine_cmd::resume_refine,
            refine_cmd::save_live_transcript,
            analysis_cmd::get_analysis,
            analysis_cmd::clear_analysis,
            analysis_cmd::analysis_status,
            analysis_cmd::test_ai_config,
            settings_cmd::list_ai_models,
            record_cmd::retranscribe_content,
            import_cmd::pick_file,
            import_cmd::pick_files,
            settings_cmd::suspend_hotkey,
            import_cmd::probe_local_file,
            import_cmd::import_media_file,
            storage_cmd::report_layout,
            record_cmd::transcribe_local_file,
            library_cmd::load_subtitles,
            library_cmd::list_history,
            storage_cmd::open_data_dir,
            storage_cmd::open_models_dir,
            storage_cmd::open_sound_settings,
            storage_cmd::open_deepseek_platform,
            applog::export_logs,
            applog::push_app_log_ipc,
            models_cmd::models_status,
            models_cmd::models_download,
            models_cmd::models_cancel,
            storage_cmd::backend_info,
            asr::asr_start,
            asr::asr_status,
            asr::asr_transcribe,
            asr::asr_finish,
            asr::asr_shutdown,
        ])
        .run(tauri::generate_context!())
        .expect("启动 Tauri 应用失败");
}
