# -*- coding: utf-8 -*-
"""翻译质量探针：复现"字母字母字母…"这种退化输出，并试出能修住它的解码参数。

用户 2026-09-25 截图：一句没说完整的意大利语课堂原话（真实内容，不写在这里）
  译文 字母字母字母字母字母字母…（同一个词无限重复）

为什么要有这个脚本：
  "译文退化"是**解码问题**，不是模型不支持中文。只改参数看不出效果，
  必须拿真实句子跑一遍、把每种参数的输出并排打出来，才能说清哪一组能修住、
  哪一组会把别的句子弄坏（翻译这东西，改一个参数经常是"修好一句、坏掉三句"）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\probe_translate_quality.py
"""
import os
import re
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
MODEL = os.path.join(ROOT, "data", "models", "translate", "nllb-200-distilled-600M-ct2")

NLLB_LANG = {
    "zh": "zho_Hans", "en": "eng_Latn", "it": "ita_Latn", "es": "spa_Latn",
    "fr": "fra_Latn", "de": "deu_Latn", "pt": "por_Latn", "ja": "jpn_Jpan",
    "ko": "kor_Hang", "ru": "rus_Cyrl",
}

#: 编的句子，第一句和截图里那句的断句形状一样（缺主语、词重复）
CASES = [
    ("断句片段", "lettura intendo quella che ha un ritmo lento veloce che diventa la lettura"),
    ("同段前半句", "quindi quando diciamo lettura intendo quella che ha un ritmo"),
    ("完整句", "oggi parliamo di come una lingua usa lettere grandi e lettere piccole"),
    ("短句", "buongiorno a tutti"),
    ("人名/专名", "Squidward come va la caccia"),
    ("长句", "la forza di gravità è una forza fondamentale della natura e Newton ha formulato tre leggi del moto molto importanti"),
]

#: 退化检测：把一个短片段重复很多次（"字母字母字母…"）判为坏了
def degenerate(s: str):
    if not s:
        return False, "空"
    # 去重后极短、而原串很长 → 就是复读
    uniq = len(set(s))
    if len(s) >= 12 and uniq <= max(4, len(s) // 8):
        return True, f"字符种类只有 {uniq} 种 / 长度 {len(s)}"
    # 最短循环节重复 ≥4 次
    for n in range(1, min(8, len(s) // 4) + 1):
        unit = s[:n]
        if unit * (len(s) // n) == s[: n * (len(s) // n)] and len(s) // n >= 4:
            return True, f"「{unit}」重复 {len(s) // n} 次"
    return False, ""


def load():
    import ctranslate2
    import tokenizers

    tok = tokenizers.Tokenizer.from_file(os.path.join(MODEL, "tokenizer.json"))
    tr = ctranslate2.Translator(MODEL, device="cpu", inter_threads=1, intra_threads=4)
    return tok, tr


def run(tok, tr, text, src="it", **kw):
    src_code = NLLB_LANG[src]
    tgt = NLLB_LANG["zh"]
    tokens = [src_code] + tok.encode(text).tokens
    out = tr.translate_batch([tokens], target_prefix=[[tgt]], max_batch_size=1, **kw)
    hyp = out[0].hypotheses[0]
    if hyp and hyp[0] == tgt:
        hyp = hyp[1:]
    ids = [i for i in (tok.token_to_id(t) for t in hyp) if i is not None]
    return tok.decode(ids, skip_special_tokens=True).strip()


VARIANTS = [
    ("现状·实时路径 beam1", dict(beam_size=1)),
    ("现状·批量路径 beam3", dict(beam_size=3)),
    ("beam5", dict(beam_size=5)),
    ("beam5+不复读三元组", dict(beam_size=5, no_repeat_ngram_size=3)),
    ("beam3+复读惩罚1.2", dict(beam_size=3, repetition_penalty=1.2)),
    ("beam5+复读惩罚1.2+三元组", dict(beam_size=5, repetition_penalty=1.2, no_repeat_ngram_size=3)),
    ("beam1+三元组（实时也想修）", dict(beam_size=1, no_repeat_ngram_size=3)),
    ("beam1+复读惩罚1.2", dict(beam_size=1, repetition_penalty=1.2)),
]


def main():
    if not os.path.isdir(MODEL):
        print(f"模型不在：{MODEL}")
        return 2
    tok, tr = load()
    print(f"模型：{MODEL}\n")

    # 先确认 ctranslate2 支持哪些参数（不同版本差别很大）
    import ctranslate2

    print(f"ctranslate2 {ctranslate2.__version__}")
    try:
        tr.translate_batch(
            [[NLLB_LANG["it"], "ciao"]],
            target_prefix=[[NLLB_LANG["zh"]]],
            beam_size=1,
            no_repeat_ngram_size=3,
            repetition_penalty=1.2,
        )
        print("参数支持：no_repeat_ngram_size / repetition_penalty ✅\n")
    except Exception as e:  # noqa: BLE001
        print(f"参数支持：❌ {e}\n")

    for label, text in CASES:
        print("=" * 78)
        print(f"【{label}】{text}")
        for vlabel, kw in VARIANTS:
            t0 = time.time()
            try:
                zh = run(tok, tr, text, **kw)
            except Exception as e:  # noqa: BLE001
                print(f"  {vlabel:26s} 报错：{e}")
                continue
            dt = time.time() - t0
            bad, why = degenerate(zh)
            flag = "❌退化" if bad else "  ok  "
            print(f"  {vlabel:26s} {flag} {zh}   ({dt*1000:.0f}ms{('，' + why) if why else ''})")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
