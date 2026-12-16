# -*- coding: utf-8 -*-
"""体检：找出已经存在库里的"退化译文"（如「字母字母字母…」「，，，，」）。

为什么需要：
  截图里那一句不是孤例 —— NLLB 在贪心/beam3 下遇到**断句片段**会陷入复读循环，
  而且旧参数生成的结果**已经存进数据库**了。改完代码只影响"之后翻译的"，
  已经存下来的坏译文必须重新翻译一遍才会好。
  所以先扫一遍：哪些录音、多少句坏了、坏在哪。

只读，不写库。用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\scan_bad_translations.py
"""
import os
import re
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
DB = os.path.join(ROOT, "data", "data.db")
sys.path.insert(0, os.path.join(ROOT, "runtime"))

from mt_quality import is_degenerate  # noqa: E402

#: 只看汉字/字母，避免标点干扰判断
SPACE = re.compile(r"[\s,，。.、;；:：!！?？…\-—\"'“”‘’()（）]+")


def show(s, n=60):
    s = SPACE.sub(" ", s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def main():
    if not os.path.exists(DB):
        print(f"找不到数据库：{DB}")
        return 2
    uri = "file:" + DB.replace("\\", "/") + "?mode=ro"
    c = sqlite3.connect(uri, uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")

    titles = dict(c.execute("SELECT video_id, title FROM videometa"))

    print("=" * 78)
    print("已存库的退化译文体检（只读）")
    print("=" * 78)

    total_bad = 0
    for table, sql in (
        (
            "transcript_segments（转写译文）",
            "SELECT video_id, source, seg_index, text, translation FROM transcript_segments "
            "WHERE translation IS NOT NULL AND translation <> '' ORDER BY video_id, seg_index",
        ),
        (
            "caption_cues（平台字幕译文）",
            "SELECT video_id, '', idx, text, translation FROM caption_cues "
            "WHERE translation IS NOT NULL AND translation <> '' ORDER BY video_id, idx",
        ),
    ):
        try:
            rows = list(c.execute(sql))
        except sqlite3.OperationalError as e:
            print(f"\n{table}：跳过（{e}）")
            continue
        bad = [r for r in rows if is_degenerate(r[4])[0]]
        total_bad += len(bad)
        print(f"\n【{table}】共 {len(rows)} 条译文，其中退化 {len(bad)} 条")
        per = {}
        for r in bad:
            per.setdefault(r[0], []).append(r)
        for vid, items in sorted(per.items(), key=lambda kv: -len(kv[1])):
            print(f"  · {titles.get(vid, '(已删除)')}  [{vid}]  坏 {len(items)} 条")
            for r in items[:3]:
                why = is_degenerate(r[4])[1]
                print(f"      原文：{show(r[3], 70)}")
                print(f"      译文：{show(r[4], 40)}   ← {why}")
    c.close()

    print("\n" + "=" * 78)
    if total_bad:
        print(f"结论：**共 {total_bad} 条退化译文**。")
        print("分两种，别一概而论：")
        print("  · 源文没说重复、译文却复读 → 模型坏了，要修")
        print("    （app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\repair_bad_translations.py --apply）")
        print("  · 源文自己就在重复（\"No no no no\" → 「没有,没有,没有,没有」）→ 这是**忠实**的，")
        print("    默认不动（修了反而丢信息）")
    else:
        print("结论：没有发现退化译文。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
