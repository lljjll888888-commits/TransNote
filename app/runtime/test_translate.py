#!/usr/bin/env python3
"""
翻译功能自测：直接加载模型，验证 it->zh 和 en->zh 的质量与速度。

不依赖 Rust 侧，可独立运行：
    set TN_MODELS_DIR=%LOCALAPPDATA%\\local.transnote.desktop\\models
    runtime\\venv\\Scripts\\python.exe runtime\\test_translate.py
"""

import os
import sys
import time

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

if not os.environ.get("TN_MODELS_DIR"):
    local = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    os.environ["TN_MODELS_DIR"] = os.path.join(
        local, "local.transnote.desktop", "models"
    )

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import asr_worker as w  # noqa: E402

# 取自用户实际看到的字幕（海绵宝宝意大利语版）+ 课堂场景句子
CASES = {
    "it": [
        "Ecco, il mio capolavoro è finito.",
        "Stupendo!",
        "Cosa stai combinando?",
        "Quella specie di pericolo ambulante che cosa aspetti a chiudere l'acqua?",
        "Buongiorno Squidward, come va la caccia?",
        "Oggi parleremo della forza di gravità e delle leggi di Newton.",
        "Ricordatevi che questo argomento sarà nella verifica di venerdì.",
    ],
    "en": [
        "Force equals mass times acceleration.",
        "And acceleration is the derivative of velocity with respect to time.",
        "This is very important for your exam.",
        "Let's look at a little bit of physics.",
    ],
}


def main():
    root = w.models_root()
    print(f"模型根目录: {root}")
    tdir = w.translate_dir(w.TRANSLATE_MODELS["m2m100"])
    print(f"翻译模型  : {tdir}")
    print(f"模型存在  : {os.path.isfile(os.path.join(tdir, 'model.bin'))}")
    print()

    if not os.path.isfile(os.path.join(tdir, "model.bin")):
        print("[失败] 翻译模型不存在，请先运行 convert_translate_model.py")
        return 1

    # 对照组：用一张物理术语表看能否修正 mass / laws 之类的错译
    glossary = [
        ["mass", "质量"],
        ["acceleration", "加速度"],
        ["force", "力"],
        ["velocity", "速度"],
        ["laws", "定律"],
        ["gravity", "重力"],
        ["exam", "考试"],
        ["verifica", "测验"],
    ]

    for lang, texts in CASES.items():
        for model in ("nllb", "m2m100"):
            label = f"{lang} -> zh   [{model}]"
            print("=" * 72)
            print(f"  {label}   ({len(texts)} 句)")
            print("=" * 72)

            captured = []

            def fake_emit(obj):
                captured.append(obj)

            real_emit = w.emit
            w.emit = fake_emit
            try:
                t0 = time.time()
                w.handle_translate({
                    "id": "selftest",
                    "cmd": "translate",
                    "texts": texts,
                    "source": lang,
                    "target": "zh",
                    "model": model,
                    "batch_size": 16,
                })
                elapsed = time.time() - t0
            finally:
                w.emit = real_emit

            translated = None
            for m in captured:
                if m.get("type") == "translated":
                    translated = m["texts"]
                elif m.get("type") == "error":
                    print(f"  [错误] {m.get('message')}")
                    if m.get("detail"):
                        print(m["detail"][:600])
                    translated = None
                    break

            if translated is None:
                print("  [跳过] 未拿到译文")
                print()
                continue

            for src, dst in zip(texts, translated):
                print(f"  原文: {src}")
                print(f"  译文: {dst}")
            print()
            print(f"  耗时 {elapsed:.2f}s（{len(texts)} 句，{elapsed/len(texts)*1000:.0f} ms/句）")
            print()

    print("=" * 72)
    print("翻译自测完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
