"""验证「源语言 == 目标语言时，原文版被真正禁用」。

流程：把 target_lang 写成 it（= Dalton 视频的源语言）→ 跑 chapters@orig
→ 期望被拒绝且**不产生 API 调用**（日志里没有 tokens 行）→ 恢复设置。

用法：runtime\\venv\\Scripts\\python.exe scripts\\verify_same_lang_guard.py
"""
import os
import sqlite3
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
VIDEO = os.environ.get("TRANSNOTE_TEST_VIDEO", "demo")


def set_target(code):
    c = sqlite3.connect(DB)
    if code is None:
        c.execute("DELETE FROM schema_meta WHERE key='setting:target_lang'")
    else:
        c.execute(
            "INSERT INTO schema_meta(key,value) VALUES('setting:target_lang',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (code,),
        )
    c.commit()
    c.close()


def main():
    print("== 把目标语言设为 it（与视频源语言相同）==")
    set_target("it")
    try:
        p = subprocess.run(
            [EXE, "--run-analysis", "chapters@orig", VIDEO, "--force"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            env={**os.environ, "TRANSNOTE_DATA_DIR": DATA,
                 "TRANSNOTE_RUNTIME_DIR": os.path.join(ROOT, "runtime")},
        )
        out = (p.stdout or "") + (p.stderr or "")
        print("  exit =", p.returncode)
        for line in out.splitlines():
            if any(k in line for k in ("语言", "跳过", "tokens", "分析失败", "未知")):
                print("   ", line.strip())
        called_api = "tokens in=" in out
        guarded = "不需要原文版" in out
        print()
        print(f"  被拒绝（未生成原文版）: {guarded}")
        print(f"  是否真的调了 API（应为 False）: {called_api}")
        print("  → " + ("通过 ✅ 同语言时原文版在生成逻辑里被禁用" if (guarded and not called_api)
                        else "失败 ❌"))
        return 0 if (guarded and not called_api) else 1
    finally:
        set_target(None)
        print("== 已恢复 target_lang 为默认（zh）==")


if __name__ == "__main__":
    sys.exit(main())
