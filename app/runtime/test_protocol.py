#!/usr/bin/env python3
"""
端到端协议测试：模拟 Rust 侧的行为，通过 stdin/stdout 走完整协议。

验证内容：
  1. worker 启动握手（ready）
  2. whisper 转写（真的跑一遍，用短音频）
  3. NLLB 翻译转写结果
  4. 关闭

用法：
    runtime\\venv\\Scripts\\python.exe runtime\\test_protocol.py <音频文件> [起始秒] [时长秒]
"""

import json
import os
import subprocess
import sys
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


def clip_audio(src, start, dur, dst):
    """用 PyAV 裁一小段（免去跑完整 length 的转写）。"""
    try:
        import av
    except ImportError:
        return None
    try:
        inp = av.open(src)
        out = av.open(dst, mode="w")
        in_stream = inp.streams.audio[0]
        out_stream = out.add_stream("aac", rate=in_stream.rate)
        out_stream.layout = in_stream.layout.name
        base = None
        n = 0
        for frame in inp.decode(in_stream):
            if base is None:
                base = float(frame.pts * in_stream.time_base)
            t = float(frame.pts * in_stream.time_base) - base
            if t < start:
                continue
            if t > start + dur:
                break
            for pkt in out_stream.encode(frame):
                out.mux(pkt)
            n += 1
        for pkt in out_stream.encode(None):
            out.mux(pkt)
        out.close()
        inp.close()
        return dst
    except Exception as e:  # noqa: BLE001
        print(f"  [裁剪失败] {e}")
        return None


class WorkerClient:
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

    def send(self, obj):
        self.p.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.p.stdin.flush()

    def wait_for(self, kind, timeout=1800, on_event=None):
        """读取 stdout 直到出现指定 type。stderr 单独抽干避免阻塞。"""
        deadline = time.time() + timeout
        import threading

        def drain():
            for line in self.p.stderr:
                pass

        threading.Thread(target=drain, daemon=True).start()

        while time.time() < deadline:
            line = self.p.stdout.readline()
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if on_event:
                on_event(msg)
            if msg.get("type") == kind:
                return msg
        return None

    def close(self):
        try:
            self.send({"cmd": "shutdown"})
            self.p.wait(timeout=10)
        except Exception:  # noqa: BLE001
            self.p.kill()


def main():
    if len(sys.argv) < 2:
        print("用法: test_protocol.py <音频文件> [起始秒] [时长秒]")
        return 2

    audio = sys.argv[1]
    start = float(sys.argv[2]) if len(sys.argv) > 2 else 0.0
    dur = float(sys.argv[3]) if len(sys.argv) > 3 else 60.0

    print("=" * 70)
    print("端到端协议测试（模拟 Rust 侧）")
    print("=" * 70)
    print(f"worker    : {WORKER}")
    print(f"模型目录  : {os.environ['TN_MODELS_DIR']}")

    # 裁一小段
    clip = os.path.join(os.environ.get("TEMP", "."), "proto_clip.m4a")
    print(f"\n裁剪测试音频 {start}s ~ {start+dur}s ...")
    got = clip_audio(audio, start, dur, clip)
    if got:
        print(f"  OK: {clip}  ({os.path.getsize(clip)/1024:.0f} KB)")
    else:
        print("  裁剪不可用，改用完整音频（会很慢）")
        clip = audio

    c = WorkerClient()
    try:
        ready = c.wait_for("ready", timeout=60)
        print(f"\n[1] 握手: {ready}")
        if not ready:
            print("  [失败] worker 未就绪")
            return 1

        # ---- 转写 ----
        c.job += 1
        job = str(c.job)
        print(f"\n[2] 转写 job={job} …")
        c.send({
            "id": job,
            "cmd": "transcribe",
            "audio": clip,
            "language": "auto",
            "model": "turbo",
            "compute_type": "int8",
            "beam_size": 5,
            "vad_filter": True,
        })

        segments = []
        errors = []
        t0 = time.time()

        def on_ev(m):
            if m.get("type") == "segment" and m.get("id") == job:
                segments.append(m)
            elif m.get("type") == "error" and m.get("id") == job:
                errors.append(m)

        done = c.wait_for("done", timeout=1800, on_event=on_ev)
        if errors:
            print(f"  [错误] {errors[0].get('message')}")
            if errors[0].get("detail"):
                print(errors[0]["detail"][:500])
            return 1
        if not done:
            print("  [失败] 没有收到 done")
            return 1

        print(f"  OK: {done['segments']} 段，语种 {done['language']}，"
              f"耗时 {done['elapsed_sec']}s（{done['speed_x']}× 实时）")
        print("  前 5 段原文：")
        for s in segments[:5]:
            print(f"    [{s['start_ms']:>6}ms] {s['text']}")

        # ---- 翻译 ----
        texts = [s["text"] for s in segments]
        c.job += 1
        mjob = str(c.job)
        print(f"\n[3] 翻译 job={mjob}（{len(texts)} 段，{done['language']} → zh）…")
        c.send({
            "id": mjob,
            "cmd": "translate",
            "texts": texts,
            "source": done["language"],
            "target": "zh",
            "model": "nllb",
            "batch_size": 16,
        })
        terr = []

        def on_ev2(m):
            if m.get("type") == "error" and m.get("id") == mjob:
                terr.append(m)

        tr = c.wait_for("translated", timeout=900, on_event=on_ev2)
        if terr:
            print(f"  [错误] {terr[0].get('message')}")
            if terr[0].get("detail"):
                print(terr[0]["detail"][:500])
            return 1
        if not tr:
            print("  [失败] 没有收到 translated")
            return 1

        print(f"  OK: {len(tr['texts'])} 段译文，耗时 {tr.get('elapsed_sec')}s")
        print("  双语对照（前 5 段）：")
        for src, dst in list(zip(texts, tr["texts"]))[:5]:
            print(f"    原: {src}")
            print(f"    中: {dst}")
            print()

        print("=" * 70)
        print("协议测试通过：转写 + 翻译 全链路正常")
        return 0
    finally:
        c.close()


if __name__ == "__main__":
    sys.exit(main())
