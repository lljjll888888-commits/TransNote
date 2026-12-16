# -*- coding: utf-8 -*-
"""回归测试：分块转写时，worker 的进度消息必须带 **整份文件总长** `file_ms`。

为什么（用户 2026-10-14 报「文件分析的进度条满一下又归零」）：
精校按 ~2 分钟一块跑，worker 的 `pct` / `duration_sec` 都只是**这一块**的；导入的文件库里
又没有总时长 —— 前端没有分母，只能拿块内 pct 画总进度，于是每块都 0→100 跳一次。
现在 worker 在 `detected` / `transcribing` 进度里带上 `file_ms`，前端用 abs_end_ms ÷ file_ms
画单调的总进度（见 app/src/fileJobProgress.ts）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_worker_file_ms.py
  ... --audio <某个音频> --from-ms 2000 --to-ms 10000
"""
import argparse
import json
import os
import subprocess
import sys
import wave

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", default=os.path.join(ROOT, "data", "work", "_livee2e", "class.wav"))
    ap.add_argument("--from-ms", type=int, default=2000)
    ap.add_argument("--to-ms", type=int, default=10000)
    a = ap.parse_args()

    if not os.path.exists(a.audio):
        print(f"测试音频不存在：{a.audio}")
        return 2
    real_ms = None
    if a.audio.lower().endswith(".wav"):
        with wave.open(a.audio) as w:
            real_ms = int(w.getnframes() / w.getframerate() * 1000)

    req = {
        "id": "1", "cmd": "transcribe", "audio": a.audio,
        "language": "auto", "language2": "none", "model": "small",
        "model_dir": os.path.join(ROOT, "data", "models"),
        "compute_type": "int8", "beam_size": 1, "vad_filter": False,
        "from_ms": a.from_ms, "to_ms": a.to_ms,
    }
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    print(f"请求范围：{a.from_ms}ms ~ {a.to_ms}ms；文件真实长度 {real_ms}ms")
    p = subprocess.run([PY, WORKER], input=json.dumps(req) + "\n", capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=900, env=env)

    detected, prog, errs = [], [], []
    for line in (p.stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except Exception:  # noqa: BLE001
            continue
        if obj.get("type") == "error":
            errs.append(obj.get("message", ""))
        elif obj.get("type") == "progress" and obj.get("stage") == "detected":
            detected.append(obj)
        elif obj.get("type") == "progress" and obj.get("stage") == "transcribing" and "abs_end_ms" in obj:
            # 只看带位置的那种（开头那条"正在转写…"在解码前发，还不知道总长，前端也不用它）
            prog.append(obj)

    ok = True
    def check(cond, label):
        nonlocal ok
        print(f"   {'✓' if cond else '❌'} {label}")
        ok = ok and cond

    check(not errs, f"没有报错 {errs[:1]}")
    check(bool(detected), "收到 detected 进度")
    fm = detected[0].get("file_ms") if detected else None
    check(isinstance(fm, int) and fm > (a.to_ms - a.from_ms), f"detected 带整份文件总长 file_ms={fm}（大于块长 {a.to_ms - a.from_ms}）")
    if real_ms:
        check(fm is not None and abs(fm - real_ms) <= 50, f"file_ms 与真实长度一致（差 {None if fm is None else fm - real_ms}ms）")
    if prog:
        check(all(x.get("file_ms") == fm for x in prog), f"{len(prog)} 条 transcribing 进度都带同一个 file_ms")
        check(all(x.get("abs_end_ms", 0) <= fm + 50 for x in prog), "abs_end_ms 不超过总长")
    else:
        print("   （这一块太短，worker 没发 transcribing 进度，只校验了 detected）")
    print("通过" if ok else "失败")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
