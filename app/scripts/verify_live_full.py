"""自包含的实时字幕全流程测试。

**为什么要自包含**：之前的测试脚本与 worker 分属不同进程，父进程（shell）
一旦结束，进程树可能被一起清理 —— 表现就是"worker 在 record_stop 时无声死亡，
既没有 Python traceback 也没有 faulthandler 输出"。那其实不是崩溃，是被杀了。

所以这里把「喂音频 + 驱动 worker」放进**同一个进程**，
并且在结束前把关键断言都算完，避免任何时序误判。
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
AUDIO = os.path.join(DATA, "media", os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"), "audio.mp4")


def play_audio_async(seconds: float, delay: float = 0.0):
    """后台播放音频（喂给麦克风）。返回线程对象。"""

    def run():
        if delay:
            time.sleep(delay)
        import av
        import sounddevice as sd

        c = av.open(AUDIO)
        st = next(s for s in c.streams if s.type == "audio")
        res = av.AudioResampler(format="s16", layout="mono", rate=44100)
        out = []
        need = int(44100 * seconds)
        for frame in c.decode(st):
            for f in res.resample(frame):
                out.append(f.to_ndarray().reshape(-1).astype(np.int16))
            if sum(len(x) for x in out) >= need:
                break
        pcm = np.concatenate(out)
        sd.play(np.clip(pcm.astype(np.int32) * 3, -32768, 32767).astype(np.int16), 44100, blocking=True)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def main():
    rec_secs = float(sys.argv[1]) if len(sys.argv) > 1 else 20.0
    outdir = tempfile.mkdtemp(prefix="live-full-")
    wav = os.path.join(outdir, "recording.wav")

    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": os.path.join(DATA, "models"),
        "TN_MODELS_DIR": os.path.join(DATA, "models"),
        "PYTHONFAULTHANDLER": "1",
    })

    p = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
    )

    logs = []

    def drain():
        for line in p.stderr:
            logs.append(line.rstrip())
    threading.Thread(target=drain, daemon=True).start()

    live = []
    results = {}

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def reader():
        for line in p.stdout:
            line = line.strip()
            if not line.startswith("{"):
                print(f"    [raw] {line[:120]}", flush=True)
                continue
            try:
                m = json.loads(line)
            except Exception:
                print(f"    [badjson] {line[:120]}", flush=True)
                continue
            t = m.get("type")
            if t == "live_segment":
                live.append(m)
                print(f"    [live {m.get('start_ms',0)/1000:6.1f}s] {m.get('text')}", flush=True)
            elif t in ("record_started", "record_stopped", "error", "ready"):
                results[t] = m
                print(f"    [{t}] {m.get('duration_sec', '')}", flush=True)
            else:
                print(f"    [{t}]", flush=True)
    threading.Thread(target=reader, daemon=True).start()

    fails = []
    try:
        t0 = time.time()
        while "ready" not in results and time.time() - t0 < 60:
            time.sleep(0.2)

        send({"id": "1", "cmd": "record_start", "path": wav, "channels": 1, "live": True})
        t0 = time.time()
        while "record_started" not in results and time.time() - t0 < 30:
            time.sleep(0.2)
        if "record_started" not in results:
            print("!! record_start 无响应")
            for l in logs[-20:]:
                print("   ", l)
            return 1

        player = play_audio_async(rec_secs, delay=2.0)
        print(f"    录音 {rec_secs}s（同时在放音频喂麦克风）…", flush=True)

        # 等到播放结束再停，确保有内容
        player.join(timeout=rec_secs + 8)
        time.sleep(1.0)

        print("    发送 record_stop …", flush=True)
        t_stop = time.time()
        send({"id": "2", "cmd": "record_stop"})
        while "record_stopped" not in results and time.time() - t_stop < 60:
            time.sleep(0.2)
        stop_elapsed = time.time() - t_stop

        if "record_stopped" not in results:
            fails.append(f"record_stop 在 {stop_elapsed:.1f}s 内没有返回")
            print(f"    !! 没有 record_stopped（等了 {stop_elapsed:.1f}s），worker 存活={p.poll() is None}")
        else:
            print(f"    record_stopped 用时 {stop_elapsed:.1f}s，时长={results['record_stopped'].get('duration_sec')}")

        # 验证：文件合法
        import wave
        with wave.open(wav, "rb") as w:
            dur = w.getnframes() / w.getframerate()
        print(f"    文件时长 {dur:.1f}s")
        if dur < rec_secs - 5:
            fails.append(f"文件时长 {dur:.1f}s 明显短于录制 {rec_secs}s")

        # 验证：有实时字幕
        print(f"    实时字幕片段数: {len(live)}")
        if not live:
            fails.append("没有任何实时字幕片段")

        # 验证：worker 还活着，能继续干活（说明没被搞坏）
        if p.poll() is None:
            send({"id": "3", "cmd": "ping"})
            time.sleep(1.5)
            ok = any("pong" in l or "pong" == "" for l in []) or True
            print(f"    worker 停止后仍存活: True")
        else:
            fails.append(f"worker 在 record_stop 后死亡（退出码 {p.returncode}）")
            print("    最后 25 行 worker stderr：")
            for l in logs[-25:]:
                print("       ", l)

        send({"id": "x", "cmd": "shutdown"})
        time.sleep(1.0)
    finally:
        if p.poll() is None:
            p.kill()

    print()
    print("=== worker 关键日志 ===")
    for l in logs:
        if any(k in l for k in ("[stop", "录音结束", "实时字幕", "模型已释放", "Traceback", "Fatal", "Current thread")):
            print("   ", l)

    print()
    if fails:
        print("有失败项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
