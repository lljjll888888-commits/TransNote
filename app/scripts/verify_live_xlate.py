"""单独验证实时翻译子进程：发一句、多久回一句。

用来把"翻译慢"这件事从整条链路里隔离出来（是不是子进程本身慢，
还是 worker 转发/排队慢）。

用法：runtime\\venv\\Scripts\\python.exe scripts\\verify_live_xlate.py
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
SCRIPT = os.path.join(ROOT, "runtime", "live_translate.py")

TEXTS = [
    "Dite un po, ragazzi, avete portato il quaderno?",
    "Ci piace leggere, di solito la sera.",
    "Oggi parliamo della dinamica dei fluidi.",
    "Il teorema di Bernoulli mette in relazione pressione e velocita.",
    "Per favore aprite il libro a pagina venti.",
]


def main():
    env = dict(os.environ)
    env["TN_LIVE_MODELS_DIR"] = os.path.join(DATA, "models")
    env.setdefault("TN_MT_THREADS", "4")
    p = subprocess.Popen(
        [PY, "-u", SCRIPT], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    sent = {}
    t0 = time.time()
    ready = [False]

    def rd():
        for line in p.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            m = json.loads(line)
            if m.get("type") == "live_xlate_ready":
                ready[0] = True
                print(f"  [就绪] 载入+预热共 {time.time() - t0:.1f}s", flush=True)
            elif m.get("type") == "live_translation":
                i = m.get("index")
                print(f"  [{i}] 发出后 {time.time() - sent[i]:.2f}s -> {m.get('zh')}", flush=True)
            elif m.get("type") == "live_xlate_error":
                print("  [错误]", m.get("message"), flush=True)

    threading.Thread(target=rd, daemon=True).start()
    for i, t in enumerate(TEXTS):
        sent[i] = time.time()
        p.stdin.write(json.dumps({"index": i, "text": t, "lang": "it"}, ensure_ascii=False) + "\n")
        p.stdin.flush()
        time.sleep(2.0)
    time.sleep(4)
    p.stdin.close()
    try:
        p.wait(timeout=10)
    except Exception:
        p.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
