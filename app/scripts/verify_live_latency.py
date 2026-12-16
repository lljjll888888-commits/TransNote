"""量"实时字幕到底延迟多少"（走**真实进程架构**，不出声、不用麦克风）。

架构与正式运行完全一致：
  Rust 的角色由本脚本扮演 → asr_worker → live_transcribe（ASR）+ live_translate（中文）

为什么要专门量：
  用户报"说完要等约 10 秒才有字"。延迟必须能被测出来，否则没法判断优化有没有用。
  两个指标都要看：
    * 确认字幕滞后：稳定稿出现的时间（这是"正式"的那一行）
    * 未定稿滞后  ：灰字"正在说"出现的时间（用户**实际先看到**的字）

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_live_latency.py [秒数]
"""
import json
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
OUT = os.path.join(DATA, "work", "_livelatency")
SRC = os.path.join(DATA, "media", os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"), "audio.mp4")


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 30.0
    os.makedirs(OUT, exist_ok=True)
    wav = os.path.join(OUT, "latency.wav")

    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": os.path.join(DATA, "models"),
        "TN_MODELS_DIR": os.path.join(DATA, "models"),
    })
    log_path = os.path.join(OUT, "worker.log")
    logf = open(log_path, "w", encoding="utf-8", errors="replace")
    p = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=logf, text=True, encoding="utf-8", errors="replace", env=env,
    )

    segs, partials = [], []
    results = {}
    lock = threading.Lock()

    def reader():
        for line in p.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except Exception:
                continue
            t = m.get("type")
            if t in ("live_segment", "live_partial", "live_translation"):
                m["_t"] = time.time()
                with lock:
                    if t == "live_segment":
                        segs.append(m)
                    elif t == "live_partial":
                        partials.append(m)
                    else:
                        m2 = [s for s in segs if s.get("index") == m.get("index")]
                        if m2:
                            m2[0]["zh"] = m.get("zh")
                            m2[0]["_tz"] = m["_t"]
            elif t in ("ready", "record_started", "record_stopped", "error"):
                with lock:
                    results[t] = m

    threading.Thread(target=reader, daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait(kind, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            with lock:
                if kind in results:
                    return results[kind]
            if p.poll() is not None:
                return {"type": "__exited__"}
            time.sleep(0.2)
        return {"type": "__timeout__"}

    if wait("ready", 60).get("type") != "ready":
        print("[失败] worker 未就绪")
        return 1

    send({
        "id": "1", "cmd": "record_start", "path": wav, "channels": 1, "live": True,
        "test_source": {"path": SRC, "offset_sec": 0, "seconds": secs + 20},
    })
    if wait("record_started").get("type") != "record_started":
        print("[失败] record_start")
        return 1
    t_start = time.time()
    print(f"开始（测试音源，录音 {secs:.0f}s，全程不出声）…\n")

    time.sleep(secs + 3)  # 等实时稿把尾巴处理完
    send({"id": "2", "cmd": "record_stop"})
    wait("record_stopped", 60)
    send({"id": "x", "cmd": "shutdown"})
    time.sleep(1)
    if p.poll() is None:
        p.kill()
    logf.close()
    print()
    print("=== 子进程关键日志 ===")
    try:
        for line in open(log_path, encoding="utf-8", errors="replace"):
            if any(k in line for k in ("[live", "实时", "翻译", "错误", "Traceback")):
                print("   ", line.rstrip())
    except Exception as e:  # noqa: BLE001
        print("    读日志失败:", e)

    def lag(m, field="_t"):
        return (m[field] - t_start) - (m.get("start_ms") or 0) / 1000

    with lock:
        snap, snap_p = list(segs), [x for x in partials if (x.get("text") or "").strip()]

    print("=== 实时稿（含中文）===")
    for s in snap:
        zh = s.get("zh")
        zt = f" | 译文滞后 {lag(s, '_tz'):4.1f}s" if zh and s.get("_tz") else ""
        print(f"  [{s['start_ms']/1000:6.1f}s] (确认 {lag(s):4.1f}s{zt}) {s['text']}")
        if zh:
            print(f"            → {zh}")

    sl = sorted(lag(s) for s in snap)
    pl = sorted(lag(x) for x in snap_p)
    zl = sorted(lag(s, "_tz") for s in snap if s.get("_tz"))
    print()
    print("=" * 62)
    if pl:
        print(f"未定稿（先看到的灰字）滞后：中位 {pl[len(pl)//2]:.1f}s / 最快 {pl[0]:.1f}s")
    if sl:
        print(f"确认字幕滞后              ：中位 {sl[len(sl)//2]:.1f}s / 最快 {sl[0]:.1f}s")
    if zl:
        print(f"中文译文滞后              ：中位 {zl[len(zl)//2]:.1f}s / 最快 {zl[0]:.1f}s")
    print(f"片段数 {len(snap)}，未定稿 {len(snap_p)} 条，中文 {len(zl)} 条")
    return 0 if snap else 1


if __name__ == "__main__":
    sys.exit(main())
