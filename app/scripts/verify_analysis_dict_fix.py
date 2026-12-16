# -*- coding: utf-8 -*-
"""验「AI 分析不要照抄听写错误」（用户 2026-10-03 第四件事）。

为什么要真调 API：这条需求的对象就是**模型的行为** ——
"上下文能确定就改对、不确定就别编、同一术语全篇统一"没有任何静态检查能证明，
只能拿一段**故意写错**的转写稿喂进去，看四种分析产物里到底写的是哪个词。

做法：
  1. 复制一份真实数据库到临时目录（里面带 AI 配置），**不动用户数据**；
  2. 插一条内容 + 一段手工构造的转写稿：里面有 6 处"机器常见听写错误"
　　 （重音、大小写、同音词、专有名词、专业术语拼写），外加 1 个**无法判断**的怪词；
  3. 在设置里写一份课程词表（模拟用户维护的权威写法）；
  4. 依次跑 章节 / 摘要 / 精讲 / 术语表（`--run-analysis`），检查：
       · 错误写法**不再出现**、正确写法出现（能确定的那几处）；
       · 无法判断的怪词**没有被编造成别的词**（保留原样，或标成"疑似识别错误"）；
       · **原始转写一个字都没变**（分析产物不许回写转写稿）。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_analysis_dict_fix.py
  ... --kinds chapters,summary,structure,glossary
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
REAL_DB = os.path.join(ROOT, "data", "data.db")

# 课程词表（模拟用户在设置里维护的"权威写法"）
DICT = """induzione elettromagnetica
derivata parziale
forza di gravità
Pitagora
Leibniz
byte
"""

# 故意写错的转写稿：每条 = (时间戳, 文本)。
# 右边注释是"正确的写法"，也就是期望分析产物里出现的东西。
SCRIPT = [
    (0, "Allora, oggi parliamo della forza di gravita e di come si calcola."),          # gravità
    (9000, "Il teorema di pitagora si usa per trovare l'ipotenusa."),                    # Pitagora
    (18000, "Un bite è composto da otto bit, questo è importante."),                     # byte（bite 是"咬"）
    (27000, "La formula di Lipnitz per le derivate parziali è questa."),                 # Leibniz
    (36000, "L'induzione eletromagnetica si studia con la legge di Faraday."),           # elettromagnetica
    (45000, "Poi c'è il teorema di Zzzt che il professore ha citato senza spiegare."),   # 无法判断 → 不许编
    (54000, "Ricordate: la derivata parziale si indica con il simbolo di del."),         # 本来就对
]

# (错误写法, 期望出现的正确写法) —— 上下文足以确定的。
# ⚠️ 比较是**大小写敏感**的：`pitagora → Pitagora` 这类只差大小写的错误，
# 用不敏感比较会把正确写法自己当成"错误还在"（第一版就踩了这个坑）。
CASES = [
    ("gravita", "gravità"),
    ("pitagora", "Pitagora"),
    ("bite", "byte"),
    ("Lipnitz", "Leibniz"),
    ("eletromagnetica", "elettromagnetica"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kinds", default="chapters,summary,structure,glossary")
    ap.add_argument("--keep", action="store_true", help="保留临时目录（排查用）")
    a = ap.parse_args()

    if not os.path.exists(EXE):
        print(f"找不到程序：{EXE}（先跑 app\\scripts\\build.ps1）")
        return 2
    if not os.path.exists(REAL_DB):
        print(f"找不到数据库：{REAL_DB}（AI 配置在里面）")
        return 2

    tmp = tempfile.mkdtemp(prefix="tn-dict-fix-")
    data = os.path.join(tmp, "data")
    os.makedirs(data, exist_ok=True)
    shutil.copy(REAL_DB, os.path.join(data, "data.db"))  # 带 AI 配置；只读副本，不动用户数据

    video = "dict-fix-test"
    c = sqlite3.connect(os.path.join(data, "data.db"))
    c.execute(
        "INSERT OR REPLACE INTO videometa (video_id, title, webpage_url, duration_sec, "
        "has_transcript, audio_path, created_at, updated_at) VALUES (?,?,?,?,1,'',?,?)",
        (video, "纠错用例（人工构造）", f"local://{video}", 60.0,
         "2026-10-03T09:00:00Z", "2026-10-03T09:00:00Z"),
    )
    c.execute("DELETE FROM transcript_segments WHERE video_id=?", (video,))
    c.execute("DELETE FROM analyses WHERE video_id=?", (video,))
    for i, (ms, text) in enumerate(SCRIPT):
        c.execute(
            "INSERT INTO transcript_segments (video_id, source, seg_index, start_ms, end_ms, text) "
            "VALUES (?,?,?,?,?,?)",
            (video, "refined", i, ms, ms + 8000, text),
        )
    # 设置存在 schema_meta 表里（key/value），不是单独的 settings 表
    c.execute("INSERT OR REPLACE INTO schema_meta (key, value) VALUES ('setting:ai_dict', ?)", (DICT,))
    c.commit()
    raw_before = list(c.execute(
        "SELECT seg_index, text FROM transcript_segments WHERE video_id=? ORDER BY seg_index", (video,)))
    c.close()

    print(f"临时数据目录：{data}")
    print(f"课程词表：{DICT.strip().replace(chr(10), ' / ')}")
    print(f"转写稿 {len(SCRIPT)} 段（其中 {len(CASES)} 处是故意写错的）\n")

    fails = []
    outputs = {}
    for kind in [k.strip() for k in a.kinds.split(",") if k.strip()]:
        env = dict(os.environ)
        env["TRANSNOTE_DATA_DIR"] = data
        env["TRANSNOTE_RUNTIME_DIR"] = os.path.join(ROOT, "runtime")
        env["PYTHONIOENCODING"] = "utf-8"
        p = subprocess.run([EXE, "--run-analysis", kind, video, "--force"],
                           env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=900)
        out = (p.stdout or "") + (p.stderr or "")
        outputs[kind] = out
        print(f"── {kind}：退出码 {p.returncode}")
        if p.returncode != 0:
            fails.append(f"{kind} 跑失败")
            print("   " + out.strip()[-300:])

    all_text = "\n".join(outputs.values())

    print("\n① 能确定的听写错误有没有被纠正：")
    for wrong, right in CASES:
        # 大小写敏感：只差大小写的错误（pitagora/Pitagora）必须精确比对
        bad = wrong in all_text
        good = right in all_text
        ok = good and not bad
        print(f"   {'OK  ' if ok else '失败'} {wrong!r} → {right!r}"
              f"（错误写法还在？{bad}；正确写法出现？{good}）")
        if not ok:
            fails.append(f"{wrong}→{right}")

    print("\n② 无法判断的怪词不许被编造：")
    invented = "Zzzt" not in all_text and ("zzzt" not in all_text.lower())
    if invented:
        print("   失败 输出里完全看不到 Zzzt —— 那个词被换成了别的东西（编造）")
        fails.append("编造了 Zzzt")
    else:
        print("   OK   原词保留（没有被编造成别的词）")

    print("\n③ 原始转写不许被分析产物改动：")
    c = sqlite3.connect(os.path.join(data, "data.db"))
    raw_after = list(c.execute(
        "SELECT seg_index, text FROM transcript_segments WHERE video_id=? ORDER BY seg_index", (video,)))
    c.close()
    same = raw_before == raw_after
    print(f"   {'OK  ' if same else '失败'} 转写稿逐字节一致（{len(raw_before)} 段）")
    if not same:
        fails.append("转写稿被改动")

    print("\n④ 各分类产物里实际出现的相关词（人眼复核用）：")
    for kind, out in outputs.items():
        hits = []
        for w in ["gravità", "gravita", "Pitagora", "pitagora", "byte", "bite",
                  "Leibniz", "Lipnitz", "elettromagnetica", "eletromagnetica"]:
            n = out.count(w)
            if n:
                hits.append(f"{w}×{n}")
        print(f"   {kind:10s} {' '.join(hits) if hits else '（没有出现这些词）'}")

    if a.keep:
        print(f"\n临时目录保留在：{tmp}")
    else:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + ("全部通过 ✅" if not fails else f"不通过 ❌：{fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
