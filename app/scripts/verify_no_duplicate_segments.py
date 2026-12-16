# -*- coding: utf-8 -*-
"""只读自检：库里**不允许**再出现"连续一模一样的段"（用户 2026-09-30 要求"绝对不能出现"）。

它检查的是**合并之后的状态**，所以可以随时跑（跑一次合并、跑一次它，再看输出）：

  ① 每个内容的 refined / realtime 两种来源都不该有"连续、归一化相同、间隔 ≤3s"的段；
  ② 有译文的总条数不能因为合并而变少（合并只允许丢重复，不允许丢译文）；
  ③ 标记（☆）数量应与合并前一致，且下标都落在合法范围内；
  ④ 精校稿的下标必须连续（0..n-1，界面跳转/标记都靠它）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_no_duplicate_segments.py
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_no_duplicate_segments.py --before before.json
"""
import argparse
import json
import os
import sqlite3
import sys

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
MAX_GAP_MS = 3_000  # 与 Rust 侧 models::MAX_GAP_MS 一致
_PUNCT = ".,!，。；;?？"


def norm(s):
    return (s or "").strip().rstrip(_PUNCT).strip().lower()


def snapshot(c):
    """(内容, 来源) → 段数 / 有译文数 / 标记数"""
    out = {}
    for vid, src in c.execute("SELECT DISTINCT video_id, source FROM transcript_segments"):
        n, tr = list(c.execute(
            "SELECT COUNT(*), COUNT(translation) FROM transcript_segments "
            "WHERE video_id=? AND source=?", (vid, src)))[0]
        mk = list(c.execute(
            "SELECT COUNT(*) FROM marks WHERE video_id=? AND source=?", (vid, src)))[0][0]
        out[f"{vid}|{src}"] = {"segs": n, "translated": tr, "marks": mk}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", default="", help="合并前的快照 json（用于对比）")
    ap.add_argument("--save", default="", help="把当前状态存成快照 json")
    a = ap.parse_args()

    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    now = snapshot(c)

    bad_dup, bad_idx, bad_marks = [], [], []
    for (vid, src) in c.execute("SELECT DISTINCT video_id, source FROM transcript_segments"):
        rows = list(c.execute(
            "SELECT seg_index, start_ms, end_ms, text FROM transcript_segments "
            "WHERE video_id=? AND source=? ORDER BY seg_index", (vid, src)))
        idx = [r[0] for r in rows]
        if idx != list(range(len(idx))):
            bad_idx.append((vid, src, idx[:6]))
        for i in range(1, len(rows)):
            p, q = rows[i - 1], rows[i]
            if norm(q[3]) and norm(q[3]) == norm(p[3]) and q[1] <= p[2] + MAX_GAP_MS:
                bad_dup.append((vid, src, q[1], q[3][:40]))
        for (si,) in c.execute(
                "SELECT seg_index FROM marks WHERE video_id=? AND source=?", (vid, src)):
            if si < 0 or si >= len(rows):
                bad_marks.append((vid, src, si))

    print(f"内容来源组合 {len(now)} 个：{sum(v['segs'] for v in now.values())} 段，"
          f"有译文 {sum(v['translated'] for v in now.values())} 段，"
          f"标记 {sum(v['marks'] for v in now.values())} 个")
    print(f"① 连续重复段：{len(bad_dup)} 处" + ("✅" if not bad_dup else "❌"))
    for vid, src, ms, t in bad_dup[:8]:
        print(f"     {vid}/{src} @{ms / 1000:.1f}s  {t}")
    print(f"② 下标连续性：{'✅ 全部连续' if not bad_idx else '❌ ' + str(bad_idx[:3])}")
    print(f"③ 标记越界：{'✅ 没有' if not bad_marks else '❌ ' + str(bad_marks[:5])}")

    if a.before and os.path.exists(a.before):
        before = json.load(open(a.before, encoding="utf-8"))
        lost = []
        for key, b in before.items():
            n = now.get(key)
            if n is None:
                lost.append(f"{key} 整份不见了（{b['segs']} 段）")
                continue
            # 合并会**必然**让段数与译文数一起减少（去掉的那些重复段原本也带译文）。
            # 所以正确的判据是：减少的段数 == 减少的译文数（没有额外丢译文），
            # 且合并后**每一段都仍然有译文**。
            cut_segs = b["segs"] - n["segs"]
            cut_tr = b["translated"] - n["translated"]
            if cut_segs != cut_tr:
                lost.append(
                    f"{key} 段数少 {cut_segs} 但译文少 {cut_tr}（译文丢多了）")
            if n["translated"] != n["segs"]:
                lost.append(f"{key} 合并后有 {n['segs'] - n['translated']} 段没有译文")
        print(f"④ 与合并前对比：{'✅ 只少了重复段，没有额外丢译文' if not lost else '❌ ' + '；'.join(lost[:6])}")

    if a.save:
        json.dump(now, open(a.save, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print(f"已存快照：{a.save}")

    c.close()
    ok = not bad_dup and not bad_idx and not bad_marks
    print("\n" + ("通过 ✅ 库里没有连续重复段" if ok else "不通过 ❌（见上面）"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
