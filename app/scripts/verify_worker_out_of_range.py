# -*- coding: utf-8 -*-
"""回归测试：**范围起点已在音频末尾之后**时，worker 必须"正常返回 0 段"，不能报错。

为什么必须有它（用户 2026-10-04 报「录音一直解析失败」）：
精校是分块跑的，导入的音频在库里没有总时长，于是靠"连续两块为空"收尾。
跑过头时请求的 `from_ms` 就落在音频末尾之后 —— 老代码在这里 **报错**
`分块范围不合法`，整条精校因此被判失败（实测 56 分钟的 `storia.mp3` 已转出 747 段，
却因为最后这一下显示"解析失败"）。现在这里应当返回 **0 段 + done**。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_worker_out_of_range.py
  ... --audio app\\data\\work\\_livee2e\\class.wav --from-ms 60000
"""
import argparse
import json
import os
import subprocess
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", default=os.path.join(ROOT, "data", "work", "_livee2e", "class.wav"))
    ap.add_argument("--from-ms", type=int, default=60000)
    a = ap.parse_args()

    if not os.path.exists(a.audio):
        print(f"测试音频不存在：{a.audio}")
        return 2

    req = {
        "id": "1", "cmd": "transcribe", "audio": a.audio,
        "language": "auto", "language2": "none", "model": "small",
        "model_dir": os.path.join(ROOT, "data", "models"),
        "compute_type": "int8", "beam_size": 1, "vad_filter": False,
        "from_ms": a.from_ms, "to_ms": a.from_ms + 120000,
    }
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    print(f"请求范围：{a.from_ms}ms ~ {a.from_ms + 120000}ms（音频只有十几秒，起点已越界）")
    p = subprocess.run([PY, WORKER], input=json.dumps(req) + "\n", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=600, env=env)

    errs, done = [], None
    for line in (p.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            if "[asr]" in line:
                print("   worker: " + line.split("]", 1)[-1].strip()[:100])
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if obj.get("type") == "error":
            errs.append(obj.get("message", ""))
        elif obj.get("type") == "done":
            done = obj

    ok = True
    if errs:
        print(f"   ❌ 报了错（不该有）：{errs}")
        ok = False
    else:
        print("   ✅ 没有报错")
    if done is None:
        print("   ❌ 没有收到 done 事件")
        ok = False
    else:
        n = len(done.get("segments") or [])
        print(f"   ✅ 收到 done：{n} 段（期望 0）")
        if n != 0:
            ok = False
    print("\n" + ("通过 ✅" if ok else "不通过 ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
