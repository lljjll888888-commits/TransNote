// Windows release 构建不弹控制台窗口
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

// 所有 Tauri 相关逻辑都在 lib.rs 的 run() 里，
// 这里不要 use 那些命令函数——会导致 E0255 宏重复定义。
fn main() {
    transnote_app_lib::run();
}
