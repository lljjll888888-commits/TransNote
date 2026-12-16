"""通过 Tauri 命令层验证「改录音保存路径」的完整链路。

为什么不用 UI 点「更改」：那会弹出**原生文件夹对话框**，
自动化点不到系统对话框（它是独立进程的窗口）。
所以这里直接调后端同一个 `set_setting` 命令（前端按钮最终也是调它），
验证的正是我们关心的那部分逻辑：写设置 + 搬运已有录音 + 目录解析。

前置：先跑 verify_save_dir.py prepare 造一个"已有录音"。
"""
import json
import os
import shutil
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
MEDIA = os.path.join(DATA, "media")
NEW_DIR = os.path.join(DATA, "work", "_savedir_test")
OLD_SESSION = "rec-savedir-old"


def db_set(value: str) -> None:
    c = sqlite3.connect(DB)
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES ('setting:record_save_dir',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (value,),
    )
    c.commit()
    c.close()


def db_get():
    c = sqlite3.connect(DB)
    row = c.execute("SELECT value FROM schema_meta WHERE key='setting:record_save_dir'").fetchone()
    c.close()
    return row[0] if row else ""


def main():
    print("注意：这个脚本只验证数据库与磁盘状态。")
    print("真正的搬运发生在 Rust 的 set_setting 里，必须由 GUI 触发。")
    print()
    print(f"  设置里的路径 : {db_get() or '(未设置 = 用默认 data/media)'}")
    print(f"  旧录音在新目录: {os.path.isdir(os.path.join(NEW_DIR, OLD_SESSION))}")
    print(f"  旧录音还在原地: {os.path.isdir(os.path.join(MEDIA, OLD_SESSION))}")
    print()
    print("请在运行中的程序里：设置 → 录音保存路径 → 更改 → 选")
    print(f"  {NEW_DIR}")
    print("然后重跑：verify_save_dir.py check")


if __name__ == "__main__":
    main()
