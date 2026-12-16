# -*- coding: utf-8 -*-
"""验证「术语提示」（课程词表 → whisper initial_prompt）真的进了两条链路。

链路 A（精校）：Rust 从设置里拼词表 → 随 transcribe 请求发给 worker → 传给 whisper。
链路 B（实时）：档位="追准"时，worker 把词表通过环境变量传给实时子进程。

这里用**临时数据目录**：写一份词表 → 插一条内容 → 跑 --refine-file，检查日志里出现
「已带上术语提示」；再直接问 worker 一次（带 initial_prompt），确认它被接受且正常出段。
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
AUDIO = os.path.join(ROOT, "data", "work", "_livee2e", "class.wav")
DICT = "induzione elettromagnetica\nforza di gravità\nPitagora\nLeibniz\nbyte\nFratelli Dalton"

tmp = tempfile.mkdtemp(prefix="tn-terms-")
data = os.path.join(tmp, "data")
os.makedirs(data, exist_ok=True)
env = dict(os.environ)
env.update({"TRANSNOTE_DATA_DIR": data, "TRANSNOTE_RUNTIME_DIR": os.path.join(ROOT, "runtime"),
            "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "TN_REFINE_CHUNK_MS": "30000"})

fails = []
subprocess.run([EXE, "--dedupe-transcripts"], env=env, capture_output=True, text=True,
               encoding="utf-8", errors="replace", timeout=300)
c = sqlite3.connect(os.path.join(data, "data.db"))
c.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('setting:ai_dict', ?)", (DICT,))
c.execute("INSERT OR REPLACE INTO videometa (video_id, title, webpage_url, duration_sec, "
          "has_transcript, audio_path, created_at, updated_at, refine_done_ms, refine_state) "
          "VALUES (?,?,?,0,0,?,?,?,0,'')",
          ("terms-test", "术语提示测试", "local://terms-test", AUDIO,
           "2026-10-04T21:00:00Z", "2026-10-04T21:00:00Z"))
c.commit()
c.close()

print("链路 A（精校）：跑 --refine-file，看日志里有没有带上词表")
p = subprocess.run([EXE, "--refine-file", "terms-test", AUDIO], env=env, capture_output=True,
                   text=True, encoding="utf-8", errors="replace", timeout=1800)
out = (p.stdout or "") + (p.stderr or "")
line = [l for l in out.splitlines() if "已带上术语提示" in l]
if line:
    print("   ✅ " + line[0].strip())
else:
    print("   ❌ 日志里没有『已带上术语提示』")
    fails.append("Rust 没把词表交给识别链路")

print("\n链路 B（worker 接受 initial_prompt 并正常出段）：")
req = {"id": "1", "cmd": "transcribe", "audio": AUDIO, "language": "it", "language2": "none",
       "model": "small", "model_dir": os.path.join(data, "models"), "compute_type": "int8",
       "beam_size": 1, "vad_filter": True, "from_ms": 0, "to_ms": 0,
       "initial_prompt": DICT.replace("\n", "、")}
p2 = subprocess.run([PY, WORKER], input=json.dumps(req) + "\n", capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=900, env=env)
segs, errs = [], []
for ln in (p2.stdout or "").splitlines():
    ln = ln.strip()
    if not ln.startswith("{"):
        continue
    try:
        obj = json.loads(ln)
    except Exception:  # noqa: BLE001
        continue
    if obj.get("type") == "segment":
        segs.append(obj.get("text", ""))
    elif obj.get("type") == "error":
        errs.append(obj.get("message", ""))
if errs:
    print(f"   ❌ 带提示时报错：{errs}")
    fails.append("worker 带 initial_prompt 报错")
else:
    print(f"   ✅ 正常出 {len(segs)} 段：{' '.join(segs)[:90]}")
    if not segs:
        fails.append("带提示时一段都没出")

shutil.rmtree(tmp, ignore_errors=True)
print("\n" + ("通过 ✅" if not fails else f"不通过 ❌：{fails}"))
sys.exit(0 if not fails else 1)
