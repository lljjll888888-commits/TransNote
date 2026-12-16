# -*- coding: utf-8 -*-
"""核对：实时路径手写的 M2M100 分词，与 HF 的 M2M100Tokenizer 是否逐 token 一致。

为什么必须单独核对
------------------
实时翻译（live_translate.py）为了省掉 `import transformers` 的 **12.5 秒**启动开销，
用 `sentencepiece` 手写了 M2M100 的分词：`__src__` 标记 + SP 分词 + 句尾 `</s>`。
如果这套手工分词与 HF 的不一致，译文会**悄悄变差**（不报错、也没人看得出来），
所以这里拿真实句子逐条比对 token 序列 —— 一致才算这套实现可信。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_live_mt_tokenizer.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
sys.path.insert(0, os.path.join(ROOT, "runtime"))
import mt_lang as ml  # noqa: E402

MODEL = os.path.join(ROOT, "data", "models", "translate", "m2m100-418M-ct2")

#: 覆盖：短句、术语密集、长句、含撇号/重音、方位（都是编的句子）
SENTS = [
    "la forza di gravita e la tensione",
    "le tre leggi del moto di Newton si studiano a scuola",
    "il dominio della funzione e l insieme dei numeri reali",
    "buongiorno a tutti, oggi parliamo della codifica binaria",
    "C'è un gatto che dorme, perché qui, vicino alla finestra, è più caldo",
    "il teorema di Pitagora e la derivata di una funzione",
]

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def main():
    if not os.path.isdir(MODEL):
        print(f"模型不在：{MODEL}")
        return 2
    ml.patch_sentencepiece_unicode_paths()
    import sentencepiece as spm

    sp = spm.SentencePieceProcessor()
    if not sp.Load(os.path.join(MODEL, "sentencepiece.bpe.model")):
        print("sentencepiece 打不开模型（含中文路径的兼容补丁没生效？）")
        return 2

    from transformers import M2M100Tokenizer

    hf = M2M100Tokenizer.from_pretrained(MODEL)
    hf.src_lang = "it"

    print("== 逐句比对 token 序列（手工 SP 实现 vs HF 的 M2M100Tokenizer）==")
    for s in SENTS:
        mine = [ml.M2M100_MARKER.format("it")] + sp.encode(s, out_type=str) + ["</s>"]
        theirs = hf.convert_ids_to_tokens(hf.encode(s))
        same = mine == theirs
        check(same, f"{s[:46]}")
        if not same:
            print(f"     我：{mine[:14]}")
            print(f"     HF：{theirs[:14]}")

    print("\n== 反向：SP 解码与 HF 解码结果一致 ==")
    # 两边都要去掉**源语言标记 `__it__`**：HF 的 encode 会加上它（src_lang 设过），
    # 而实时路径解码的是**假设译文**（里面本来就没有源语言标记）。
    # 第一版忘了剥它，SP 把 "__it__" 当普通文本解出来，于是误报"不一致"。
    for s in SENTS[:3]:
        ids = hf.encode(s)
        toks = [
            t for t in hf.convert_ids_to_tokens(ids)
            if t not in ("</s>", "<s>", "<pad>") and not t.startswith("__")
        ]
        mine = sp.decode(toks)
        theirs = hf.decode(ids, skip_special_tokens=True)
        theirs = theirs.replace(ml.M2M100_MARKER.format("it"), "").strip()
        check(mine.strip() == theirs.strip(), f"解码一致：{s[:30]} → {mine.strip()[:30]}")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败")
        return 1
    print("全部通过：实时路径的 M2M100 分词与 HF 逐 token 一致。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
