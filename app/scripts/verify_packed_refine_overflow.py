# -*- coding: utf-8 -*-
"""用**打包好的那份程序**复现并验证「越界不再假失败」。

场景照抄用户 2026-10-04 的真实情况：
  · 内容是"导入的音频"（库里 duration_sec = 0，精校拿不到总长）；
  · 块长比音频短、且不是整数倍 → 循环一定会跑到起点越过音频末尾；
  · 老代码在这里报 `分块范围不合法` → 整条精校 failed；修复后应当 **done**。

用法：
  python verify_packed_refine_overflow.py <便携包目录>
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

PKG = sys.argv[1] if len(sys.argv) > 1 else None
if not PKG or not os.path.isdir(PKG):
    print("用法：python verify_packed_refine_overflow.py <便携包目录>")
    sys.exit(2)

EXE = os.path.join(PKG, "TransNote", "app", "src-tauri", "target", "release", "transnote-app.exe")
RUNTIME = os.path.join(PKG, "TransNote", "app", "runtime")
AUDIO = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "work", "_livee2e", "class.wav")  # 16.1 秒
if not os.path.exists(EXE):
    print("找不到包里程序：", EXE)
    sys.exit(2)

tmp = tempfile.mkdtemp(prefix="tn-packed-overflow-")
data = os.path.join(tmp, "data")
os.makedirs(data, exist_ok=True)
video = "packed-overflow-test"
CHUNK = 5000  # 5 秒一块：16.1 秒的音频 → 第 4 块起点 20s 已越过末尾（就是当年出事的位置）

env = dict(os.environ)
env.update({"TRANSNOTE_DATA_DIR": data, "TRANSNOTE_RUNTIME_DIR": RUNTIME,
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "TN_REFINE_CHUNK_MS": str(CHUNK)})

print(f"包里程序：{EXE}")
print(f"测试音频：{AUDIO}（16.1 秒）；块长 {CHUNK}ms，故意让它跑到起点越过末尾\n")

subprocess.run([EXE, "--dedupe-transcripts"], env=env, capture_output=True, text=True,
               encoding="utf-8", errors="replace", timeout=300)
c = sqlite3.connect(os.path.join(data, "data.db"))
c.execute("INSERT OR REPLACE INTO videometa (video_id, title, webpage_url, duration_sec, "
          "has_transcript, audio_path, created_at, updated_at, refine_done_ms, refine_state) "
          "VALUES (?,?,?,0,0,?,?,?,0,'')",
          (video, "越界回归（打包版）", f"local://{video}", AUDIO,
           "2026-10-04T20:00:00Z", "2026-10-04T20:00:00Z"))
c.commit()
c.close()

p = subprocess.run([EXE, "--refine-file", video, AUDIO], env=env, capture_output=True,
                   text=True, encoding="utf-8", errors="replace", timeout=1800)
out = (p.stdout or "") + (p.stderr or "")
print("程序输出尾部：")
for line in out.strip().splitlines()[-6:]:
    print("   " + line[:120])

c = sqlite3.connect(os.path.join(data, "data.db"))
row = c.execute("SELECT refine_state, refine_done_ms, refine_note, duration_sec FROM videometa "
                "WHERE video_id=?", (video,)).fetchone()
segs = c.execute("SELECT COUNT(*) FROM transcript_segments WHERE video_id=? AND source='refined'",
                 (video,)).fetchone()[0]
c.close()

fails = []
print()
print(f"   最终状态：{row[0]}（期望 done）")
if row[0] != "done":
    fails.append(f"状态是 {row[0]}，说明还在假失败")
print(f"   进度：{row[1]}ms；说明：{row[2]!r}")
if "不合法" in (row[2] or ""):
    fails.append("说明里还有'不合法'")
print(f"   转写段数：{segs}；库里时长：{row[3]}（期望 >0，说明学到了真实长度）")
if segs <= 0:
    fails.append("一段都没有")
if not row[3] or row[3] <= 0:
    fails.append("duration_sec 没写回库")

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("通过 ✅（打包版本不再有越界假失败）" if not fails else f"不通过 ❌：{fails}"))
sys.exit(0 if not fails else 1)
