"""麦克风自查 + 录音链路回归。

用来回答一个很具体的问题：**"到底是我麦克风的问题，还是程序的问题？"**

它会做四件事：
  1. 列出所有输入设备，并**逐个实测 1.2 秒电平** —— 哪个设备真有声音、哪个是哑的，
     一行一行写清楚（不依赖任何 App 代码，直接问 PortAudio）；
  2. 走**与 App 完全相同的路径**录 3 秒（同一个 worker、同一条命令），
     把生成的 WAV 读回来算 peak/rms —— 证明"程序能不能录到声音"；
  3. 在同一个 worker 里**再录一次**（回归：曾经出现"第二次录音永远失败"）；
  4. 故意传一个不存在的设备号，验证**设备回退**（曾经直接失败，只留下一个空目录）。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_mic.py
（说话或制造一点声音，第 2/3 步的 peak 才有值）
"""
import json
import os
import queue
import subprocess
import sys
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
RUNTIME = os.path.join(ROOT, "runtime")
FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


class WorkerClient:
    """最小的 worker 客户端：发命令、收消息，并把 stderr 留下来（断言要用）。"""

    def __init__(self):
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env.setdefault("TN_MODELS_DIR",
                       os.path.join(os.environ.get("LOCALAPPDATA", os.path.expanduser("~")),
                                    "local.transnote.desktop", "models"))
        env["HF_HOME"] = env["TN_MODELS_DIR"]
        self.p = subprocess.Popen(
            [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, text=True, encoding="utf-8", bufsize=1,
        )
        self.job = 0
        self.err_lines = []
        threading.Thread(target=self._drain, daemon=True).start()

    def _drain(self):
        for line in self.p.stderr:
            s = line.rstrip()
            if s:
                self.err_lines.append(s)

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def wait(self, kind, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            line = self.p.stdout.readline()
            if not line:
                return None
            line = line.strip()
            if not line:
                continue
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            if m.get("type") == "error":
                return {"__error__": m.get("message") or "", "detail": m.get("detail") or ""}
            if m.get("type") == kind:
                return m
        return None

    def call(self, cmd, timeout=90, **kw):
        self.job += 1
        self.send({"id": str(self.job), "cmd": cmd, **kw})
        return self.wait({"record_start": "record_started",
                          "record_stop": "record_stopped",
                          "audio_devices": "audio_devices"}.get(cmd, cmd), timeout)

    def close(self):
        try:
            self.send({"cmd": "shutdown"})
            self.p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.p.kill()


def wav_stats(path):
    if not os.path.isfile(path):
        return None
    import numpy as np
    with wave.open(path, "rb") as f:
        n, fr = f.getnframes(), f.getframerate()
        raw = f.readframes(n)
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float64) if raw else np.zeros(0)
    return {
        "dur": n / fr if fr else 0.0,
        "peak": int(abs(a).max()) if a.size else 0,
        "rms": float((a ** 2).mean() ** 0.5) if a.size else 0.0,
        "kb": os.path.getsize(path) / 1024,
    }


def step1_devices():
    """逐个设备实测电平：直接问 PortAudio，绕过 App 的一切代码。"""
    print("== 1) 设备清单与实测电平（1.2 秒） ==")
    import numpy as np
    import sounddevice as sd

    devs = sd.query_devices()
    apis = sd.query_hostapis()
    try:
        di, _ = sd.default.device
        default_name = devs[di]["name"] if di is not None and di >= 0 else "(无)"
        print(f"  系统默认输入：{default_name}")
    except Exception as e:  # noqa: BLE001
        print(f"  读取系统默认输入失败：{e}")
    check(True, "能枚举设备（PortAudio 工作正常）")

    inputs = [i for i, d in enumerate(devs) if d["max_input_channels"] > 0]
    check(len(inputs) > 0, f"找到 {len(inputs)} 个输入设备")

    alive = []
    for i in inputs:
        d = devs[i]
        api = apis[d["hostapi"]]["name"]
        sr = int(d["default_samplerate"] or 44100)
        try:
            rec = sd.rec(int(sr * 1.2), samplerate=sr, channels=1, dtype="int16", device=i)
            sd.wait()
            a = rec.reshape(-1).astype(np.float64)
            peak = int(abs(a).max()) if a.size else 0
            rms = float((a ** 2).mean() ** 0.5) if a.size else 0.0
            tag = "有声音" if peak > 200 else "静音"
            print(f"    [{i:>2}] {api:<17} {d['name'][:38]:<38} peak={peak:<6} rms={rms:6.1f} {tag}")
            if peak > 200:
                alive.append((i, d["name"]))
        except Exception as e:  # noqa: BLE001
            msg = str(e).splitlines()[0][:70]
            print(f"    [{i:>2}] {api:<17} {d['name'][:38]:<38} 打不开：{msg}")
    check(len(alive) > 0, f"至少有一个设备能收到声音（{len(alive)} 个）")
    return alive


def step2_record_once(w, tag, device=None):
    out = os.path.join(os.environ.get("TEMP", "."), f"tn-mic-{tag}.wav")
    if os.path.exists(out):
        os.remove(out)
    print(f"\n== {tag}（device={device if device is not None else '系统默认'}） ==")
    started = w.call("record_start", path=out, channels=1, device=device, mic_gain=1.0)
    if not started or started.get("__error__") is not None:
        check(False, f"录音启动失败：{(started or {}).get('__error__')}")
        return None, out
    check(True, f"录音已启动（{started.get('device')} @ {started.get('samplerate')}Hz）")
    time.sleep(3.0)
    w.call("record_stop")
    st = wav_stats(out)
    if st is None:
        check(False, "没有生成 WAV 文件")
        return None, out
    check(st["dur"] > 2.0, f"WAV 时长 {st['dur']:.2f}s（应 >2s）")
    check(st["peak"] > 200,
          f"WAV 里有真实声音：peak={st['peak']} rms={st['rms']:.1f}"
          f"{'（说话/制造声音时才有值）' if st['peak'] <= 200 else ''}")
    return st, out


def step5_stuck_state_unit():
    """单元级回归：stop() 抛异常时不能把 active 卡在 True。"""
    print("\n== 5) 回归：stop() 失败也必须清掉流引用 ==")
    sys.path.insert(0, RUNTIME)
    import asr_worker as W  # noqa: E402

    class Boom:
        active = True

        def stop(self):
            raise RuntimeError("device gone")

        def close(self):
            raise RuntimeError("device gone")

    r = W.Recorder()
    r._q = queue.Queue()
    r._wav = None
    r._writer = None
    r._stop = threading.Event()
    r._paused = threading.Event()
    r._pause_started = 0.0
    r.paused_sec = 0.0
    r.samplerate = 44100
    r.frames = 0
    r.path = "n/a"
    r._stream = Boom()
    try:
        r.stop()
    except Exception:  # noqa: BLE001
        pass
    check(r._stream is None and not r.active,
          "stop() 中途抛异常后 active 仍为 False（旧代码会永远卡在 True，之后每次录音都失败）")

    # 流其实已经死了 → 应当被自动清理；真在录 → 不能动
    class Dead:
        active = False

        def close(self):
            pass

    r2 = W.Recorder()
    r2._stream = Dead()
    r2._clear_dead_stream()
    check(r2._stream is None, "失效的流会被自动清理")
    r3 = W.Recorder()
    r3._stream = Boom()   # active=True
    r3._clear_dead_stream()
    check(r3._stream is not None, "真的在录音时不会被误清理")


def main():
    print("=" * 78)
    print("TransNote 麦克风自查")
    print("=" * 78)
    if not os.path.isfile(PY):
        print(f"找不到 venv python：{PY}")
        return 2

    step1_devices()

    w = WorkerClient()
    try:
        if not w.wait("ready", timeout=120):
            check(False, "worker 未就绪")
            return 1
        # 2) 与 App 完全相同的一次录音
        step2_record_once(w, "first")
        # 3) 同一个 worker 里再录一次（回归：第二次录音永远失败）
        w.err_lines.clear()
        step2_record_once(w, "second")
        check(not any("已经在录音中" in s for s in w.err_lines),
              "第二次录音没有被误判成「已经在录音中」")
        # 4) 设备回退
        w.err_lines.clear()
        st, _ = step2_record_once(w, "fallback", device=999)
        check(st is not None, "设备号无效时靠回退仍能录到")
        check(any("自动退回系统默认设备" in s for s in w.err_lines),
              "日志里明确写了「已自动退回系统默认设备」")
    finally:
        w.close()

    step5_stuck_state_unit()

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：麦克风能收到声音，且录音链路（含回退与重录）正常。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
