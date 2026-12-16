# -*- coding: utf-8 -*-
"""造一个"三种精校状态"的临时数据目录，用来**看界面按钮对不对**。

为什么需要它（用户 2026-10-03 的 bug①③ 都是界面表现问题）：
单测能证明状态机的映射，端到端脚本能证明状态落盘，但"完成后到底还显不显示暂停按钮"
只有**真的把界面打开看**才算验证过。这个脚本把三种状态直接写进库里，
配合 `TRANSNOTE_DATA_DIR=<该目录>` 启动 App，就能一次看全：

    rec-done    精校已完成      → 只应有「重新精校」，**不能**有暂停/继续
    rec-paused  用户手动暂停    → 应有「继续」
    rec-frozen  因导入音频冻结  → 应有「因导入音频已冻结」+「继续精校 / 保持暂停」

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\make_refine_state_fixture.py
  ... --out D:\\tmp\\refine-fixture      # 指定输出目录（默认在系统临时目录）

它**只写你指定的目录**，绝不碰真实数据。
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")

# (video_id, 标题, 状态, 说明, 进度ms, 总长ms, 有没有精校稿)
CASES = [
    ("rec-done", "已完成的那节课", "done", "", 2_760_000, 2_760_000, True),
    ("rec-paused", "暂停了一半的那节课", "paused",
     "已暂停（进度已存，点「继续」从断点接着跑）", 1_200_000, 2_760_000, True),
    ("rec-frozen", "被导入冻结的那节课", "frozen_import",
     "因导入音频已冻结（导入结束会自动继续，也可点「继续精校」）", 600_000, 2_760_000, True),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "tn-refine-fixture"))
    a = ap.parse_args()
    out = os.path.abspath(a.out)
    shutil.rmtree(out, ignore_errors=True)
    os.makedirs(out, exist_ok=True)
    if not os.path.exists(EXE):
        print(f"找不到程序：{EXE}（先跑 app\\scripts\\build.ps1）")
        return 2

    # 用一次无界面调用把库建出来（schema 迁移也一并跑过）
    subprocess.run([EXE, "--dedupe-transcripts"],
                   env={**os.environ, "TRANSNOTE_DATA_DIR": out, "PYTHONIOENCODING": "utf-8"},
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)

    c = sqlite3.connect(os.path.join(out, "data.db"))
    for vid, title, st, note, done_ms, total_ms, has_ref in CASES:
        c.execute(
            "INSERT OR REPLACE INTO videometa (video_id, title, webpage_url, duration_sec, "
            "has_transcript, audio_path, created_at, updated_at, refine_done_ms, refine_state, "
            "refine_note, refine_updated_at) VALUES (?,?,?,?,1,'',?,?,?,?,?,?)",
            (vid, title, f"local://{vid}", total_ms / 1000.0,
             "2026-10-03T09:00:00Z", "2026-10-03T10:30:00Z",
             done_ms, st, note, "2026-10-03 10:30"))
        c.execute("DELETE FROM transcript_segments WHERE video_id=?", (vid,))
        if has_ref:
            for i in range(3):
                c.execute(
                    "INSERT INTO transcript_segments (video_id, source, seg_index, start_ms, "
                    "end_ms, text) VALUES (?,?,?,?,?,?)",
                    (vid, "refined", i, i * 30_000, i * 30_000 + 28_000,
                     f"{title}：第 {i + 1} 段示例文本"))
    c.commit()
    c.close()

    print(f"样本数据已就绪：{out}")
    for vid, title, st, _n, _d, _t, _h in CASES:
        print(f"   {vid:12s} {st:15s} {title}")
    print("\n用这个目录启动界面：")
    print(f'   $env:TRANSNOTE_DATA_DIR="{out}"; .\\TransNote.exe')
    return 0


if __name__ == "__main__":
    sys.exit(main())
