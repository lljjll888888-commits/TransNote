"""直接跑 worker 协议：录音 + 实时字幕，看它会不会自己死掉。

这一步是把「Python 侧的问题」与「Rust 侧 worker 生命周期的问题」分开：
shell 直接持有 worker 进程，任何崩溃/挂死都会原样暴露。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_live_protocol.py [秒数]
"""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")


def main():
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    outdir = tempfile.mkdtemp(prefix="live-proto-")
    wav = os.path.join(outdir, "recording.wav")

    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": os.path.join(DATA, "models"),
        "TN_MODELS_DIR": os.path.join(DATA, "models"),
    })

    p = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
    )
    # stderr 单独起线程读，避免管道写满卡住 worker
    import threading

    logs = []

    def drain():
        for line in p.stderr:
            logs.append(line.rstrip())
    threading.Thread(target=drain, daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    live = []

    def read_until(kinds, timeout=60):
        end = time.time() + timeout
        while time.time() < end:
            if p.poll() is not None:
                return {"type": "__exited__", "code": p.returncode}
            line = p.stdout.readline()
            if not line:
                return {"type": "__eof__"}
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except Exception:
                continue
            t = m.get("type")
            if t == "live_segment":
                live.append(m)
                print(f"    [live {m.get('start_ms',0)/1000:6.1f}s] {m.get('text')}")
            if t in kinds:
                return m
        return {"type": "__timeout__"}

    try:
        r = read_until({"ready"}, 60)
        print("ready:", r.get("type"))
        if r.get("type") != "ready":
            print("worker 没起来：", r)
            for l in logs[-20:]:
                print("   ", l)
            return 1
        # 立即把 worker 的 stderr 实时打到本进程，方便定位崩溃点
        def tail():
            i = 0
            while True:
                while i < len(logs):
                    print("      [worker]", logs[i], flush=True)
                    i += 1
                if p.poll() is not None:
                    while i < len(logs):
                        print("      [worker]", logs[i], flush=True)
                        i += 1
                    print("      [worker] --- 进程已退出 ---", flush=True)
                    return
                time.sleep(0.3)
        threading.Thread(target=tail, daemon=True).start()

        send({"id": "1", "cmd": "record_start", "path": wav, "channels": 1, "live": True})
        r = read_until({"record_started", "error"}, 30)
        print("record_started:", r.get("type"), r.get("liveModel", ""))
        if r.get("type") != "record_started":
            for l in logs[-20:]:
                print("   ", l)
            return 1

        print(f"录音 {secs} 秒（请对着麦克风说话，或在放音频）…")
        end = time.time() + secs
        while time.time() < end:
            if p.poll() is not None:
                print(f"!! worker 死亡，退出码 {p.returncode}")
                break
            time.sleep(1.0)

        alive = p.poll() is None
        print(f"录音结束时 worker 是否存活: {alive}")

        if alive:
            send({"id": "2", "cmd": "record_stop"})
            r = read_until({"record_stopped", "error"}, 90)
            print("record_stopped:", r.get("type"), "duration:", r.get("duration_sec"))
            if r.get("type") in ("__eof__", "__exited__"):
                print(f"!! worker 在 record_stop 期间死亡，退出码 {p.returncode}")
                print("   最后 30 行 worker stderr:")
                for l in logs[-30:]:
                    print("   ", l)
                return 1
            send({"id": "x", "cmd": "shutdown"})
            try:
                p.wait(timeout=20)
            except Exception:
                p.kill()

        print()
        print(f"实时字幕片段数: {len(live)}")
        print("worker stderr 最后 25 行:")
        for l in logs[-25:]:
            print("   ", l)

        if not alive:
            return 1
        if len(live) == 0:
            print("注意：没有实时字幕输出（可能麦克风没收到声音，或始终不满足提交条件）")
        print("通过 ✅（worker 全程存活）")
        return 0
    finally:
        if p.poll() is None:
            p.kill()


if __name__ == "__main__":
    sys.exit(main())
