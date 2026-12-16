# -*- coding: utf-8 -*-
"""修掉**已经存进数据库**的退化译文（「字母字母字母…」那种）。

为什么不是"改完代码就行了"
--------------------------
改解码参数只影响**之后**翻译的内容。用户库里已经有 44 条退化译文
（`scan_bad_translations.py` 的体检结果），它们不会自己变好，
而重新翻译整条录音要好几分钟（40 分钟的课 ~500 段 × 0.5 秒）——
其实真正坏的只有那几条，**只重译坏的**就够了。

安全约束（动用户数据，必须守规矩）
--------------------------------
1. **默认只是扫描**，一个字都不写；要真修必须显式 `--apply`；
2. `--apply` 之前先**备份整个数据库**（data.db + wal + shm 一起复制，
   文件名带时间戳），备份失败就中止；
3. **只改**"当前译文判为退化"的那些行；正常的译文一行都不碰；
4. 重新翻译后仍然退化的行**保持原样**（不写空、不写新的坏数据），并列入报告；
5. 结束打印逐行清单：改了哪些、跳过哪些、为什么。

用法（在项目根目录，先看后修）：
    app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\repair_bad_translations.py
    app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\repair_bad_translations.py --apply
"""
import argparse
import os
import shutil
import sqlite3
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
DB = os.path.join(ROOT, "data", "data.db")
MODEL = os.path.join(ROOT, "data", "models", "translate", "nllb-200-distilled-600M-ct2")
sys.path.insert(0, os.path.join(ROOT, "runtime"))

from mt_quality import (  # noqa: E402
    BATCH_OPTS,
    RETRY_OPTS,
    is_degenerate,
    looks_like_source_loop,
    max_decoding_length,
    translate_with_fallback,
)

NLLB_LANG = {
    "zh": "zho_Hans", "en": "eng_Latn", "it": "ita_Latn", "es": "spa_Latn",
    "fr": "fra_Latn", "de": "deu_Latn", "pt": "por_Latn",
}


def show(s, n=58):
    s = (s or "").replace("\n", " ").strip()
    return s if len(s) <= n else s[:n] + "…"


class Mt:
    """按批量路径的参数重译（与 app 里用的是同一套 mt_quality 参数 + 同一套三层兜底）"""

    def __init__(self):
        import ctranslate2
        import tokenizers

        self.tok = tokenizers.Tokenizer.from_file(os.path.join(MODEL, "tokenizer.json"))
        self.tr = ctranslate2.Translator(MODEL, device="cpu", inter_threads=1, intra_threads=4)

    def _one(self, text, opts, src):
        tgt = NLLB_LANG["zh"]
        src_code = NLLB_LANG.get((src or "it").lower(), NLLB_LANG["it"])
        tokens = [src_code] + self.tok.encode(text).tokens
        kw = dict(opts)
        kw["max_batch_size"] = 1
        kw["max_decoding_length"] = max_decoding_length(len(tokens))
        out = self.tr.translate_batch([tokens], target_prefix=[[tgt]], **kw)
        hyp = out[0].hypotheses[0]
        if hyp and hyp[0] == tgt:
            hyp = hyp[1:]
        ids = [i for i in (self.tok.token_to_id(t) for t in hyp) if i is not None]
        return self.tok.decode(ids, skip_special_tokens=True).strip()

    def __call__(self, text, src):
        """和 app 里**同一个兜底阶梯**：主参数 → 更狠参数 → 长句按逗号切分"""
        return translate_with_fallback(
            lambda t, opts: self._one(t, opts, src),
            text,
            primary=BATCH_OPTS,
            retry=RETRY_OPTS,
        )


def rows_to_fix(c):
    """列出所有译文退化的行，并区分**真坏**与**照实翻**。

    为什么要分：有些源文自己就在重复（"No, no, no, no." / "base, base, base"），
    译成「没有,没有,没有,没有」其实是**忠实**的，不是模型坏了 ——
    这种默认**不动**（改了反而丢信息）。真正要修的是"源文没说重复、译文却在复读"。
    """
    out = []
    q = (
        "SELECT s.video_id, s.seg_index, s.text, s.translation, s.source, "
        "       COALESCE(m.transcript_lang, '') "
        "FROM transcript_segments s LEFT JOIN videometa m ON m.video_id = s.video_id "
        "WHERE s.translation IS NOT NULL AND s.translation <> '' ORDER BY s.video_id, s.seg_index"
    )
    for vid, idx, text, zh, source, lang in c.execute(q):
        bad, why = is_degenerate(zh)
        if not bad:
            continue
        src_rep = looks_like_source_loop(text)[0]
        out.append(("transcript_segments", vid, idx, text, zh, source, lang, why, src_rep))
    try:
        q2 = (
            "SELECT c2.video_id, c2.idx, c2.text, c2.translation, "
            "       COALESCE(m.detected_lang, '') "
            "FROM caption_cues c2 LEFT JOIN videometa m ON m.video_id = c2.video_id "
            "WHERE c2.translation IS NOT NULL AND c2.translation <> '' ORDER BY c2.video_id, c2.idx"
        )
        for vid, idx, text, zh, lang in c.execute(q2):
            bad, why = is_degenerate(zh)
            if not bad:
                continue
            src_rep = looks_like_source_loop(text)[0]
            out.append(("caption_cues", vid, idx, text, zh, "", lang, why, src_rep))
    except sqlite3.OperationalError:
        pass
    return out


def backup():
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dst = f"{DB}.bak-{stamp}"
    shutil.copy2(DB, dst)
    for suf in ("-wal", "-shm"):
        if os.path.exists(DB + suf):
            shutil.copy2(DB + suf, dst + suf)
    return dst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="真的写库（默认只扫描）")
    ap.add_argument("--limit", type=int, default=0, help="最多修多少条（0=全部，调试用）")
    ap.add_argument(
        "--force-faithful",
        action="store_true",
        help="连「源文自己就重复」的那些也改（默认不动：那种译文是忠实的）",
    )
    ap.add_argument("--db", default=DB, help="数据库路径（默认用户数据目录里的 data.db）")
    args = ap.parse_args()
    globals()["DB"] = args.db

    if not os.path.exists(DB):
        print(f"找不到数据库：{DB}")
        return 2
    c = sqlite3.connect(DB)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    titles = dict(c.execute("SELECT video_id, title FROM videometa"))

    todo = rows_to_fix(c)
    real = [r for r in todo if not r[8]]      # 真坏：源文没说重复，译文却复读
    faithful = [r for r in todo if r[8]]      # 源文自己就重复 → 照实翻，默认不动
    print("=" * 78)
    print(f"退化译文：{len(todo)} 条 = 真坏 {len(real)} 条 + 源文重复（照实翻）{len(faithful)} 条")
    print("（只扫描，不写库）" if not args.apply else "（即将写库）")
    print("=" * 78)
    for tag, group in (("【真坏·会修】", real), ("【源文重复·默认不动】", faithful)):
        if not group:
            continue
        print(f"\n{tag}")
        for table, vid, idx, text, zh, source, lang, why, _rep in group:
            print(f"· {titles.get(vid, vid)}  [{table} #{idx}{'/' + source if source else ''}]")
            print(f"    原文：{show(text, 70)}")
            print(f"    旧译：{show(zh, 30)}   ← {why}")
    if not real:
        print("\n没有需要修的（真坏 0 条）。")
        return 0
    if not args.apply:
        print("\n以上只是体检。要真的重译「真坏」那些行，加 --apply：")
        print("  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\repair_bad_translations.py --apply")
        print("（源文重复的那些不会动；要一起改加 --force-faithful）")
        return 0
    if not os.path.isdir(MODEL):
        print(f"翻译模型不在：{MODEL}")
        return 2

    b = backup()
    print(f"\n已备份数据库：{b}")

    mt = Mt()
    fixed = skipped = failed = untouched = 0
    items = real + (faithful if args.force_faithful else [])
    untouched = 0 if args.force_faithful else len(faithful)
    if args.limit:
        items = items[: args.limit]
    for table, vid, idx, text, zh, source, lang, why, _rep in items:
        try:
            new = mt(text, lang)
        except Exception as e:  # noqa: BLE001
            print(f"· 重译失败（{e}）：{show(text, 40)}")
            failed += 1
            continue
        bad, why2 = is_degenerate(new)
        if bad or not new.strip():
            print(f"· 重译后还是不行（{why2 or '空'}），**保持原样**：{show(text, 40)}")
            skipped += 1
            continue
        if table == "transcript_segments":
            c.execute(
                "UPDATE transcript_segments SET translation = ?3 "
                "WHERE video_id = ?1 AND seg_index = ?2 AND source = ?4",
                (vid, idx, new, source),
            )
        else:
            c.execute(
                "UPDATE caption_cues SET translation = ?2 WHERE video_id = ?1 AND idx = ?3",
                (vid, new, idx),
            )
        print(f"· 修好：{show(text, 40)}")
        print(f"        {show(zh, 26)}  →  {new}")
        fixed += 1
    c.commit()
    c.close()

    print("\n" + "=" * 78)
    print(f"修好 {fixed} 条，仍不行保持原样 {skipped} 条，出错 {failed} 条"
          + (f"，跳过（源文重复、照实翻）{untouched} 条" if untouched else ""))
    print(f"备份在：{b}（要回退就把 data.db 覆盖回去）")
    print("注意：改的是数据库里的旧译文；界面重新打开那条录音即可看到新译文。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
