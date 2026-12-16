# -*- coding: utf-8 -*-
"""数出"连续一模一样的段"（whisper 在没听清的片段上会成串重复同一句）。

为什么要有它：用户 2026-09-30 截图「44:14 起连续 7 条 se è 0 / 如果是0」——
**这是数据层的问题，不是界面问题**，所以判据必须能对着库里的真实数据复算。
本脚本做两件事：
  1. 统计每个内容里"连续重复段"的处数与最长次数（= 问题的规模）；
  2. **干跑** Rust 侧那条合并规则（`models::merge_identical_neighbors`），
     把"合并后会少多少段、哪几处会被合并"打出来 —— 改代码前后都能跑，用来对比。

规则与 Rust 侧逐条对齐（别只改一边）：
  · 归一化：去首尾空白、去句末标点、转小写；
  · 只有**紧挨着**（间隔 ≤ 3000ms）且归一化后完全相同的才合并；
  · 合并后文字取第一条，时间 = [第一条.start, 最后一条.end]。空文本不参与。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\probe_duplicate_segments.py
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\probe_duplicate_segments.py --video-id <录音编号>
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\probe_duplicate_segments.py --source realtime
"""
import argparse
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


def merge(segs):
    """与 Rust 的 merge_identical_neighbors 同逻辑（segs = [(start, end, text), ...]）"""
    out = []
    for start, end, text in segs:
        if out and norm(out[-1][2]) == norm(text) and norm(text) and start <= out[-1][1] + MAX_GAP_MS:
            out[-1] = (out[-1][0], max(out[-1][1], end), out[-1][2])
        else:
            out.append((start, end, text))
    return out


def runs(segs):
    """连续重复段：(起始毫秒, 文字, 出现次数)"""
    out, i = [], 0
    while i < len(segs):
        j = i + 1
        while j < len(segs) and norm(segs[j][2]) == norm(segs[i][2]) and norm(segs[i][2]):
            if segs[j][0] > segs[j - 1][1] + MAX_GAP_MS:
                break
            j += 1
        if j - i >= 2:
            out.append((segs[i][0], segs[i][2], j - i))
        i = j
    return out


def fmt(ms):
    return f"{ms // 60000:02d}:{(ms // 1000) % 60:02d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video-id", default="")
    ap.add_argument("--source", default="refined", help="refined（精校）/ realtime（实时）")
    ap.add_argument("--top", type=int, default=8, help="每个内容最多打印几处")
    a = ap.parse_args()

    c = sqlite3.connect(f"file:{DB.replace(chr(92), '/')}?mode=ro", uri=True)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    vids = (
        [(a.video_id, "")]
        if a.video_id
        else list(c.execute(
            "SELECT video_id, title FROM videometa WHERE transcript_segs > 0 "
            "ORDER BY created_at DESC"))
    )
    worst = []
    for vid, title in vids:
        if not title:
            row = c.execute("SELECT title FROM videometa WHERE video_id=?", (vid,)).fetchone()
            title = row[0] if row else vid
        segs = [(int(s), int(e), t or "") for s, e, t in c.execute(
            "SELECT start_ms, end_ms, text FROM transcript_segments "
            "WHERE video_id=? AND source=? ORDER BY seg_index", (vid, a.source))]
        if not segs:
            continue
        rs = runs(segs)
        merged = merge(segs)
        print(f"\n=== 「{title[:40]}」({vid})  {len(segs)} 段 → 合并后 {len(merged)} 段"
              f"（少 {len(segs) - len(merged)} 段）；连续重复 {len(rs)} 处 ===")
        for ms, text, n in rs[: a.top]:
            print(f"   [{fmt(ms)}] ×{n}  {text[:70]}")
        if len(rs) > a.top:
            print(f"   …还有 {len(rs) - a.top} 处")
        if rs:
            worst.append((max(n for _, _, n in rs), len(segs) - len(merged), title[:34]))
    c.close()

    print("\n【问题最严重的内容（最长重复次数 / 可减少段数）】")
    for n, cut, title in sorted(worst, reverse=True)[:6]:
        print(f"  最长 ×{n}   可少 {cut} 段   「{title}」")
    return 0


if __name__ == "__main__":
    sys.exit(main())
