r"""搬迁后验证：从项目内 data/models 加载翻译模型并真的翻译一句。

用法：
  set TRANSNOTE_DATA_DIR=<PROJECT>/app/data
  runtime\venv\Scripts\python.exe scripts\verify_translate.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")

if not os.environ.get("TN_MODELS_DIR"):
    os.environ["TN_MODELS_DIR"] = os.path.join(DATA, "models")
os.environ.setdefault("HF_HOME", os.environ["TN_MODELS_DIR"])
os.environ.setdefault("PYTHONUTF8", "1")

sys.path.insert(0, os.path.join(ROOT, "runtime"))

print("模型根目录:", os.environ["TN_MODELS_DIR"])
print("whisper :", os.path.isdir(os.path.join(os.environ["TN_MODELS_DIR"], "hub")))
print()

import asr_worker as w  # noqa: E402

ok = True
for alias in ("nllb", "m2m100"):
    name = w.TRANSLATE_MODELS.get(alias, alias)
    path = w.translate_dir(name)
    exists = os.path.isfile(os.path.join(path, "model.bin"))
    print("=" * 70)
    print(f"{alias:8} -> {path}")
    print(f"{'':8}    model.bin 存在: {exists}")
    if not exists:
        ok = False
        continue

    try:
        t0 = time.time()
        tr = w.get_translator(alias)
        load_s = time.time() - t0

        captured = []
        real_emit = w.emit
        w.emit = lambda obj: captured.append(obj)
        try:
            t1 = time.time()
            w.handle_translate({
                "id": "verify",
                "cmd": "translate",
                "texts": [
                    "Oggi parleremo della forza di gravità e delle leggi di Newton.",
                    "Force equals mass times acceleration.",
                ],
                "source": "it",
                "target": "zh",
                "model": alias,
                "batch_size": 8,
            })
            ms = (time.time() - t1) * 1000
        finally:
            w.emit = real_emit

        err = next((m for m in captured if m.get("type") == "error"), None)
        if err:
            print(f"{'':8}    [失败] {err.get('message')}")
            ok = False
        else:
            texts = next(m["texts"] for m in captured if m.get("type") == "translated")
            print(f"{'':8}    加载 {load_s:.1f}s   翻译 {ms:.0f}ms")
            for t in texts:
                print(f"{'':8}    -> {t}")
    except Exception as e:
        print(f"{'':8}    [异常] {type(e).__name__}: {e}")
        ok = False

print("=" * 70)
print("结果:", "全部通过" if ok else "有失败项")
sys.exit(0 if ok else 1)
