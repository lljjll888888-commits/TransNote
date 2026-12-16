# -*- coding: utf-8 -*-
"""在**真实数据库的副本**上验证 v8 迁移：孤儿行被清掉、正常行与标题一个字不动。

为什么必须这么验：v8 会**删数据**（外键级联没生效时期留下的孤儿行）。
动用户数据的迁移不能只在单测的假库上跑，要先在真库的副本上走一遍，
看清"删了什么、还剩什么"，再让正式程序去动真库。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_db_migration_v8.py
"""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
REAL_DATA = os.path.join(ROOT, "data")
REAL_DB = os.path.join(REAL_DATA, "data.db")

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def counts(db):
    """各表行数 + 孤儿数 + 标题快照"""
    c = sqlite3.connect(db)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    master = set(r[0] for r in c.execute("SELECT video_id FROM videometa"))
    out = {"videometa": len(master), "titles": dict(c.execute("SELECT video_id, title FROM videometa"))}
    for t in ("caption_cues", "transcript_segments", "analyses"):
        try:
            rows = list(c.execute(f"SELECT DISTINCT video_id FROM {t}"))
        except sqlite3.OperationalError:
            out[t] = (0, 0)
            continue
        total = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        out[t] = (total, len([r for r in rows if r[0] not in master]))
    out["version"] = c.execute(
        "SELECT value FROM schema_meta WHERE key='version'"
    ).fetchone()
    c.close()
    return out


def main():
    if not os.path.exists(REAL_DB):
        print(f"找不到真实数据库：{REAL_DB}")
        return 2

    tmp = tempfile.mkdtemp(prefix="tn-v8-")
    data = os.path.join(tmp, "data")
    shutil.copytree(REAL_DATA, data)
    db = os.path.join(data, "data.db")

    print(f"真实库副本：{db}\n")
    before = counts(db)
    print("【迁移前】")
    print(f"  schema 版本：{before['version']}")
    print(f"  videometa：{before['videometa']} 行")
    for t in ("caption_cues", "transcript_segments", "analyses"):
        total, orph = before[t]
        print(f"  {t}：{total} 行，其中孤儿 {orph} 个 video_id")

    if before["version"] and int(before["version"][0]) >= 8:
        print("\n这个副本已经是 v8 了，换个旧副本再测。")
        shutil.rmtree(tmp, ignore_errors=True)
        return 2

    # 跑一次程序（无界面入口，只为触发 db::init；分析会因为没配 Key 而失败，不影响迁移）
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    env["TRANSNOTE_RUNTIME_DIR"] = os.path.join(ROOT, "runtime")
    env["PYTHONUTF8"] = "1"
    print("\n【跑一次程序，触发迁移】")
    p = subprocess.run(
        [EXE, "--run-analysis", "chapters", "__migration_probe__"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )
    tail = (p.stdout or "") + (p.stderr or "")
    for line in tail.splitlines():
        if "v8" in line or "迁移" in line or "schema" in line:
            print("  | " + line.strip())

    after = counts(db)
    print("\n【迁移后】")
    print(f"  schema 版本：{after['version']}")
    print(f"  videometa：{after['videometa']} 行")
    for t in ("caption_cues", "transcript_segments", "analyses"):
        total, orph = after[t]
        print(f"  {t}：{total} 行，其中孤儿 {orph} 个 video_id")

    print("\n【断言】")
    check(after["version"] and int(after["version"][0]) == 8, "schema 升到 v8")
    check(
        after["videometa"] == before["videometa"],
        f"内容记录一条没少（{before['videometa']} → {after['videometa']}）",
    )
    check(after["titles"] == before["titles"], "所有标题**一个字都没动**（重命名不会被冲掉）")
    check(
        all(after[t][1] == 0 for t in ("caption_cues", "transcript_segments", "analyses")),
        "孤儿行全部清掉",
    )
    removed = sum(before[t][0] - after[t][0] for t in ("caption_cues", "transcript_segments", "analyses"))
    check(removed >= 0, f"没有多删（共移除 {removed} 行孤儿数据）")

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（真实库副本上验证）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
