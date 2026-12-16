#!/usr/bin/env python3
"""
转写一个已有的本地音频文件（用于排查录音转写问题）。

不经过 Rust，直接调 worker 协议，验证「音频 → 文字」这一步本身是否正常。

用法：
    runtime\\venv\\Scripts\\python.exe runtime\\transcribe_file.py <音频路径> [语种]
"""

import json
import os
import subprocess
import sys
import threading
import time

os.environ.setdefault("PYTHONUTF8", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "asr_worker.py")
VENV_PY = os.path.join(HERE, "venv", "Scripts", "python.exe")

if not os.environ.get("TN_MODELS_DIR"):
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    os.environ["TN_MODELS_DIR"] = os.path.join(
        local, "local.transnote.desktop", "models"
    )


def main():
    if len(sys.argv) < 2:
        print("用法: transcribe_file.py <音频路径> [语种]")
        return 2

    audio = sys.argv[1]
    lang = sys.argv[2] if len(sys.argv) > 2 else "auto"

    if not os.path.isfile(audio):
        print(f"[失败] 文件不存在: {audio}")
        return 1

    size = os.path.getsize(audio)
    print("=" * 70)
    print(f"转写文件: {audio}")
    print(f"大小    : {size/1024:.0f} KB")
    print(f"语种    : {lang}")
    print("=" * 70)

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["HF_HOME"] = os.environ["TN_MODELS_DIR"]

    p = subprocess.Popen(
        [VENV_PY, "-u", WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )

    def drain():
        for line in p.stderr:
            s = line.rstrip()
            if s:
                print(f"  [worker] {s}", flush=True)

    threading.Thread(target=drain, daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o, ensure_ascii=False) + "\n")
        p.stdin.flush()

    segments = []
    done = None
    # 等 ready
    deadline = time.time() + 60
    while time.time() < deadline:
        line = p.stdout.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        if m.get("type") == "ready":
            print("\nworker 就绪，提交转写…\n")
            send({"id": "1", "cmd": "transcribe", "audio": audio,
                  "language": lang, "model": "turbo", "compute_type": "int8"})
            break

    deadline = time.time() + 1800
    while time.time() < deadline:
        line = p.stdout.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        t = m.get("type")
        if t == "segment":
            segments.append(m)
        elif t == "done":
            done = m
            break
        elif t == "error":
            print(f"\n[错误] {m.get('message')}")
            if m.get("detail"):
                print(m["detail"][:800])
            p.kill()
            return 1

    try:
        send({"cmd": "shutdown"})
        p.wait(timeout=5)
    except Exception:  # noqa: BLE001
        p.kill()

    if not done:
        print("\n[失败] 没有收到 done")
        return 1

    print("=" * 70)
    print(f"转写完成: {done.get('segments')} 段，语种 {done.get('language')}，"
          f"耗时 {done.get('elapsed_sec')}s（{done.get('speed_x')}× 实时）")
    print("=" * 70)
    if not segments:
        print("\n⚠️ 0 段 —— 音频里可能没有可识别的人声。")
        print("   检查：录音时是否对着麦克风说话？系统音量/麦克风是否静音？")
    for s in segments:
        print(f"  [{s['start_ms']:>7}ms] {s['text']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
