r"""端到端验证：用项目内 data/ 里的模型，对缓存里的一段真实录音做「转写 + 翻译」。

这条链路和 app 里点「转写这段录音 → 翻译为中文」走的是同一套代码
（asr_worker 的 transcribe / translate 命令），所以能验证搬迁后模型确实可用。

协议（与 asr_worker 一致）：
  transcribe: {"id","cmd":"transcribe","audio","model","language","model_dir"}
              → segment* / progress* / done | error
  translate : {"id","cmd":"translate","texts","source","target","model"}
              → translated | error

用法：
  set TRANSNOTE_DATA_DIR=<PROJECT>/app/data
  runtime\venv\Scripts\python.exe scripts\verify_pipeline.py [音频路径]
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")

PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")

AUDIO_EXT = (".wav", ".m4a", ".webm", ".mp3", ".mp4", ".opus", ".flac")


def find_audio():
    media = os.path.join(DATA, "media")
    best = None
    for dirpath, _dirs, files in os.walk(media):
        for f in files:
            if f.lower().endswith(AUDIO_EXT):
                p = os.path.join(dirpath, f)
                size = os.path.getsize(p)
                if best is None or size > best[1]:
                    best = (p, size)
    return best


def send(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def read_until(proc, terminal, timeout=2400, collect=("segment",)):
    """读协议消息直到 terminal 里任一类型出现，返回 (terminal_msg, collected)。"""
    got = {k: [] for k in collect}
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            return None, got
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        t = msg.get("type")
        if t in got:
            got[t].append(msg)
        if t in terminal:
            return msg, got
    return None, got


def main():
    audio = sys.argv[1] if len(sys.argv) > 1 else None
    if not audio:
        found = find_audio()
        if not found:
            print("缓存里没有音频文件，无法验证")
            return 2
        audio, size = found
        print(f"选用缓存音频: {audio}  ({size / 1024 / 1024:.1f} MB)")

    print(f"模型目录   : {MODELS}")
    print()

    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": MODELS,
        "TN_MODELS_DIR": MODELS,
        "HF_HUB_DISABLE_SYMLINKS_WARNING": "1",
    })

    proc = subprocess.Popen(
        [PY, "-u", WORKER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    try:
        # 等 ready
        ready, _ = read_until(proc, {"ready"}, timeout=30, collect=())
        print(f"worker ready: {bool(ready)}  {ready.get('python') if ready else ''}")
        print()

        print("=" * 72)
        print("① 本地 whisper 转写")
        print("=" * 72)
        t0 = time.time()
        send(proc, {
            "id": "v1", "cmd": "transcribe", "audio": audio,
            "model": "turbo", "language": "auto", "model_dir": MODELS,
        })
        terminal, got = read_until(proc, {"done", "error"}, collect=("segment",))
        dt = time.time() - t0

        if terminal is None:
            print("  [失败] 超时，没有收到 done")
            return 1
        if terminal.get("type") == "error":
            print("  [失败]", terminal.get("message"))
            return 1

        segs = got.get("segment", [])
        print(f"  语种: {terminal.get('language')}   "
              f"段数: {terminal.get('segments')}   "
              f"音频时长: {terminal.get('duration_sec'):.1f}s   "
              f"耗时: {dt:.1f}s")
        for s in segs[:3]:
            print(f"    [{s['start_ms']:>7}ms] {s['text'][:88]}")

        texts = [s["text"] for s in segs][:8]
        if not texts:
            print("  [失败] 没有任何段")
            return 1
        lang = terminal.get("language") or "it"

        print()
        print("=" * 72)
        print(f"② 本地 NLLB 翻译（{lang} → zh）")
        print("=" * 72)
        t1 = time.time()
        send(proc, {
            "id": "v2", "cmd": "translate", "texts": texts,
            "source": lang, "target": "zh", "model": "nllb", "batch_size": 8,
        })
        term2, got2 = read_until(proc, {"translated", "error"}, collect=())
        dt2 = time.time() - t1
        if term2 is None or term2.get("type") == "error":
            print("  [失败]", (term2 or {}).get("message", "超时"))
            return 1

        for a, b in zip(texts, term2["texts"]):
            print(f"  原文: {a}")
            print(f"  译文: {b}")
        print(f"  耗时: {dt2:.1f}s")

        print()
        print("=" * 72)
        print("结果: 转写 + 翻译 全部跑通 ✅")
        print("=" * 72)
        return 0
    finally:
        try:
            send(proc, {"id": "x", "cmd": "shutdown"})
            proc.wait(timeout=10)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
