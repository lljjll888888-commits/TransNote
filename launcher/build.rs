//! 给启动器 exe 嵌入 Windows 图标资源（用户 2026-09：桌面图标要显示 TransNote 的图标）。
//!
//! 为什么需要：启动器 TransNote.exe 是**桌面快捷方式的目标**，它自己没有图标资源时，
//! Windows 会显示默认的空白图标 —— 换了 app 的图标也看不见。
//! 用 winres 把同一份 icons/icon.ico 写进 exe 的资源段。
fn main() {
    #[cfg(windows)]
    {
        let mut res = winres::WindowsResource::new();
        let ico = std::path::Path::new("../app/src-tauri/icons/icon.ico");
        if ico.exists() {
            res.set_icon(ico.to_str().unwrap());
        }
        res.set("ProductName", "TransNote");
        res.set("FileDescription", "TransNote：本地课堂笔记（录音 / 转写 / 翻译 / AI 分析）");
        res.set("LegalCopyright", "TransNote");
        let _ = res.compile();
    }
    // 图标变了要重新链接
    println!("cargo:rerun-if-changed=../app/src-tauri/icons/icon.ico");
}
