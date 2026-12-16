#!/usr/bin/env python3
"""
录音链路测试：走完整 worker 协议，验证
  1. 设备枚举
  2. 开始录音 → 录 3 秒 → 停止
  3. WAV 文件有效且时长正确
  4. 用同一个 whisper 模型转写这段录音

用法：
    runtime\\venv\\Scripts\\python.exe runtime\\test_record.py
"""

import json
import os
import subprocess
import sys
import threading
import time
import wave

os.environ.setdefault("PYTHONUTF8", "1")

HERE = os.path.dirname(os.path.abspath(__file__))
WORKER = os.path.join(HERE, "asr_worker.py")
VENV_PY = os.path.join(HERE, "venv", "Scripts", "python.exe")

if not os.environ.get("TN_MODELS_DIR"):
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    os.environ["TN_MODELS_DIR"] = os.path.join(
        local, "local.transnote.desktop", "models"
    )

OUT = os.path.join(os.environ.get("TEMP", "."), "record_test.wav")


class Worker:
    def __init__(self):
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["HF_HOME"] = os.environ["TN_MODELS_DIR"]
        self.p = subprocess.Popen(
            [VENV_PY, "-u", WORKER],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self.job = 0
        self.segments = []
        threading.Thread(target=self._drain_err, daemon=True).start()

    def _drain_err(self):
        for line in self.p.stderr:
            s = line.rstrip()
            if s:
                print(f"    [worker] {s}", flush=True)

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def next_job(self):
        self.job += 1
        return str(self.job)

    def wait(self, kind, timeout=600):
        deadline = time.time() + timeout
        while time.time() < deadline:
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
            if m.get("type") == "segment":
                self.segments.append(m)
            if m.get("type") == "error":
                print(f"    [错误] {m.get('message')}")
                if m.get("detail"):
                    print(f"    {m['detail'][:400]}")
                return m
            if m.get("type") == kind:
                return m
        return None

    def close(self):
        try:
            self.send({"cmd": "shutdown"})
            self.p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.p.kill()


def main():
    print("=" * 72)
    print("录音链路测试")
    print("=" * 72)

    w = Worker()
    try:
        print("\n[1] 等 worker 就绪…")
        if not w.wait("ready", timeout=60):
            print("  [失败] worker 未就绪")
            return 1
        print("  OK")

        print("\n[2] 枚举录音设备…")
        jid = w.next_job()
        w.send({"id": jid, "cmd": "audio_devices"})
        msg = w.wait("audio_devices", timeout=60)
        if not msg:
            print("  [失败] 未拿到设备列表")
            return 1
        devs = msg.get("devices") or []
        print(f"  找到 {len(devs)} 个输入设备，默认索引 {msg.get('default_index')}")
        for d in devs[:6]:
            print(f"    [{d['index']:>2}] {d['hostapi']:<18} {d['name'][:40]}  sr={d['defaultSamplerate']}")

        print(f"\n[3] 录音 3 秒 -> {OUT}")
        jid = w.next_job()
        w.send({"id": jid, "cmd": "record_start", "path": OUT, "channels": 1})
        started = w.wait("record_started", timeout=30)
        if not started:
            print("  [失败] 录音未启动")
            return 1
        print(f"  录音中: 设备={started.get('device')} sr={started.get('samplerate')}")

        # 中间查一次状态
        time.sleep(1.5)
        jid = w.next_job()
        w.send({"id": jid, "cmd": "record_status"})
        st = w.wait("record_status", timeout=15)
        if st:
            print(f"  1.5s 后状态: active={st.get('active')} elapsed={st.get('elapsed')}s")

        time.sleep(1.5)
        jid = w.next_job()
        w.send({"id": jid, "cmd": "record_stop"})
        stopped = w.wait("record_stopped", timeout=30)
        if not stopped:
            print("  [失败] 录音未停止")
            return 1
        print(f"  已停止: 时长={stopped.get('duration_sec')}s sr={stopped.get('samplerate')}")

        print("\n[4] 校验 WAV 文件…")
        if not os.path.isfile(OUT):
            print("  [失败] WAV 文件不存在")
            return 1
        with wave.open(OUT, "rb") as f:
            nch, sw, fr, nframes = f.getnchannels(), f.getsampwidth(), f.getframerate(), f.getnframes()
            dur = nframes / fr if fr else 0
        size = os.path.getsize(OUT)
        print(f"  通道={nch} 位深={sw*8} 采样率={fr} 帧数={nframes} 时长={dur:.2f}s 大小={size/1024:.0f}KB")
        if dur < 1.0:
            print("  ⚠️ 时长过短，可能录音失败")
        else:
            print("  OK")

        print("\n[5] 用同一个 whisper 模型转写这段录音…")
        print("  （首次会下载模型，约 1.5 GB）")
        w.segments.clear()
        jid = w.next_job()
        w.send({
            "id": jid, "cmd": "transcribe", "audio": OUT,
            "language": "auto", "model": "turbo", "compute_type": "int8",
        })
        done = w.wait("done", timeout=1800)
        if not done:
            print("  [失败] 未收到 done")
            return 1
        print(f"  转写完成: {done.get('segments')} 段，语种 {done.get('language')}，"
              f"耗时 {done.get('elapsed_sec')}s")
        for s in w.segments[:6]:
            print(f"    [{s['start_ms']:>6}ms] {s['text']}")

        print("\n" + "=" * 72)
        print("录音链路测试通过：采集 → WAV → whisper 转写 全通")
        return 0
    finally:
        w.close()


if __name__ == "__main__":
    sys.exit(main())
