# -*- coding: utf-8 -*-
"""断言译文质量闸门真的修住了「字母字母字母…」，而且没把正常句子弄坏。

为什么要有它（而不是只看 probe 的输出）：
  翻译参数最坑的地方是"修好一句、坏掉三句"。所以这里既断言**坏句不再退化**，
  也断言**一批正常句子照常翻对**（回归），并且两条路径（实时参数 / 批量参数）
  都要过 —— 它们是不同的参数组，只测一条会漏。

⚠️ 为什么每句都要**重复跑多次**：
  实测同一个模型、同一句、同一组参数，**有时复读有时不复读** ——
  CTranslate2 多线程下逐位有浮动，贪心解码在"两个候选几乎同分"时会翻向哪边
  取决于线程调度，一旦翻进复读盆地就出「字母字母字母…」。
  这正是用户"偶尔某一行是乱码"的原因，也说明**只跑一次的测试是假绿**：
  能拦住的只有"结构性不可能复读"（禁重复 3-gram），所以这里对同一句跑多轮，
  要求**一次退化都不能出现**。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_translate_quality.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
sys.path.insert(0, os.path.join(ROOT, "runtime"))

MODEL = os.path.join(ROOT, "data", "models", "translate", "nllb-200-distilled-600M-ct2")
from mt_quality import BATCH_OPTS, LIVE_OPTS, is_degenerate, max_decoding_length  # noqa: E402

#: 每句重复跑多少轮（见文件顶部：退化是概率性的，跑一次不算数）
ROUNDS = 6

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


#: 和用户截图那句形状一样的断句片段（编的）+ 另外两个实测会退化的句子（探针里跑出来的）
BAD_CASES = [
    ("断句片段", "lettura intendo quella che ha un ritmo lento veloce che diventa la lettura"),
    ("专名/短句", "Squidward come va la caccia"),
    ("纯数字片段", "prendiamo 1 1 0 1"),
]

#: 正常句子：译文不许变成空、也不许退化，并且要含中文
GOOD_CASES = [
    ("问候", "buongiorno a tutti", ["您好", "大家", "早上"]),
    ("完整句", "oggi parliamo di come una lingua usa lettere grandi e lettere piccole", ["字母", "文字", "系统"]),
    ("物理", "la forza di gravità è una forza fondamentale della natura", ["重力", "力量", "自然"]),
    ("数学", "il dominio della funzione è l insieme dei numeri reali", ["定义域", "函数", "实数", "数"]),
    ("指令", "aprite il libro a pagina trentuno", ["书", "页", "打", "翻"]),
]


def has_cjk(s):
    return any("\u4e00" <= ch <= "\u9fff" for ch in s)


def main():
    if not os.path.isdir(MODEL):
        print(f"模型不在：{MODEL}")
        return 2
    import ctranslate2
    import tokenizers

    print(f"ctranslate2 {ctranslate2.__version__}，模型 {os.path.basename(MODEL)}\n")
    tok = tokenizers.Tokenizer.from_file(os.path.join(MODEL, "tokenizer.json"))
    tr = ctranslate2.Translator(MODEL, device="cpu", inter_threads=1, intra_threads=4)

    def run(text, opts, src="it"):
        tgt = "zho_Hans"
        tokens = [f"{src}_Latn"] + tok.encode(text).tokens
        kw = dict(opts)
        kw["max_decoding_length"] = max_decoding_length(len(tokens))
        out = tr.translate_batch([tokens], target_prefix=[[tgt]], **kw)
        hyp = out[0].hypotheses[0]
        if hyp and hyp[0] == tgt:
            hyp = hyp[1:]
        ids = [i for i in (tok.token_to_id(t) for t in hyp) if i is not None]
        return tok.decode(ids, skip_special_tokens=True).strip()

    print(f"① 旧行为（beam1 贪心 + 不限长，即修复前的实时参数）跑 {ROUNDS} 轮：")
    print("   目的是确认这些句子**确实会**退化 —— 但它是概率性的，")
    print("   这次抽到几次就报几次，抽到 0 次也照实说（不拿它当断言）。")
    for label, text in BAD_CASES:
        hits = 0
        sample = ""
        for _ in range(ROUNDS):
            old = run(text, dict(beam_size=1, max_batch_size=1))
            bad, why = is_degenerate(old)
            if bad:
                hits += 1
                sample = sample or f"{old[:26]}…（{why}）"
        print(f"   {label}：{hits}/{ROUNDS} 轮退化{'，例：' + sample if hits else '（本轮没抽到）'}")

    print(f"\n② 新参数·实时路径（LIVE_OPTS）跑 {ROUNDS} 轮：一次退化都不能有")
    live_ms = []
    for label, text in BAD_CASES:
        bads = []
        outs = []
        for _ in range(ROUNDS):
            t0 = time.time()
            zh = run(text, LIVE_OPTS)
            live_ms.append((time.time() - t0) * 1000)
            outs.append(zh)
            if is_degenerate(zh)[0]:
                bads.append(zh)
        print(f"   {label}：{outs[0]}")
        check(not bads, f"{label} 实时参数 {ROUNDS} 轮全部不退化")
        check(all(o.strip() for o in outs), f"{label} 实时参数下每轮都有译文（不是空）")

    print(f"\n③ 新参数·批量路径（BATCH_OPTS）跑 {ROUNDS} 轮：一次退化都不能有")
    for label, text in BAD_CASES:
        bads = []
        first = ""
        for _ in range(ROUNDS):
            zh = run(text, BATCH_OPTS)
            first = first or zh
            if is_degenerate(zh)[0]:
                bads.append(zh)
        print(f"   {label}：{first}")
        check(not bads, f"{label} 批量参数 {ROUNDS} 轮全部不退化")

    print("\n④ 回归：正常句子照样翻对（不许「修好一句、坏掉三句」）")
    for opts_name, opts in (("实时", LIVE_OPTS), ("批量", BATCH_OPTS)):
        for label, text, hints in GOOD_CASES:
            zh = run(text, opts)
            bad, why = is_degenerate(zh)
            hit = any(h in zh for h in hints)
            print(f"  [{opts_name}] {label}：{zh}")
            check(bool(zh.strip()), f"[{opts_name}] {label} 有译文")
            check(not bad, f"[{opts_name}] {label} 不退化")
            check(has_cjk(zh), f"[{opts_name}] {label} 译成中文")
            check(hit, f"[{opts_name}] {label} 关键词命中（{'/'.join(hints)}）")

    print("\n⑤ 真实实时翻译进程的接线（live_translate.LiveTranslator 的兜底阶梯）")
    # 上面 ② 是"直接调 CTranslate2"，这一段才是**app 真正用的那个类**：
    # 它内部还会"退化→换参数重试→仍坏就丢弃"，接线错了上面全绿也没用。
    os.environ["TN_LIVE_MODELS_DIR"] = os.path.join(ROOT, "data", "models")
    sys.path.insert(0, os.path.join(ROOT, "runtime"))
    import importlib

    import live_translate

    importlib.reload(live_translate)
    lt = live_translate.LiveTranslator().load()
    for label, text in BAD_CASES:
        bads = []
        first = ""
        for _ in range(3):
            zh = lt.translate(text, "it")
            first = first or zh
            if is_degenerate(zh)[0]:
                bads.append(zh)
        print(f"  {label}：{first}")
        check(not bads, f"{label} 走 LiveTranslator 3 轮全部不退化")
        check(bool(first.strip()), f"{label} 走 LiveTranslator 有译文")

    print("\n⑥ 退化判据自身的「不漏不误」")
    for s, want in (
        ("字母字母字母字母字母字母", True),
        ("没有 没有 没有 没有", True),
        ("，，，，，，，，，，", True),
        ("点点点点点点点点点点点点点点点点点点点点", True),
        ("重力是自然界的基本力量", False),
        ("", False),
        ("没有没有", False),  # 太短：正常口语也会重复两次，不判
        # 回归：长意大利语句子只有 23 种字符，**不能**被判成退化
        # （第一版判据就是这么误判的，结果两句真坏的译文被当成"照实翻"跳过）
        (
            "Il treno parte alle otto e mezza, la fermata dopo e tra venti minuti, "
            "poi si cambia linea, e chi vuole scendere prima deve premere il pulsante "
            "vicino alla porta, altrimenti il treno prosegue fino alla stazione centrale.",
            False,
        ),
        ("这是一个小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小小", True),
    ):
        got, why = is_degenerate(s)
        check(got == want, f"is_degenerate({s[:12]!r}) == {want}（判成 {got}：{why or 'ok'}）")

    print(f"\n实时参数下坏句耗时：{', '.join(f'{ms:.0f}ms' for ms in live_ms)}")
    print(f"（旧参数下这些句子要 6~9 秒，因为复读会一直生成到上限）")
    check(max(live_ms) < 3000, f"实时参数下坏句耗时可控（最慢 {max(live_ms):.0f}ms < 3000ms）")

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
