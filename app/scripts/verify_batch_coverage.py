"""批量生成的逐项覆盖校验（用户要求的"生成完成后逐项校验覆盖情况"）。

模拟界面点「生成分析」做的事：**并发**发起 4 类目标语言版 + 3 类原文版，
然后逐项检查数据库里到底有没有落库，并把失败项的日志打出来。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_batch_coverage.py <video_id> [--clean]
    --clean  先删掉该内容已有的分析（制造"全都没生成"的初始状态）
"""
import concurrent.futures
import os
import sqlite3
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")

#: 期望产出的完整清单（术语表没有原文版 —— 词典性质）
EXPECTED = [
    ("chapters", "章节·目标语言"),
    ("glossary", "术语表·目标语言"),
    ("summary", "摘要·目标语言"),
    ("structure", "精讲·目标语言"),
    ("chapters@orig", "章节·原文"),
    ("summary@orig", "摘要·原文"),
    ("structure@orig", "精讲·原文"),
]


def rows(video_id):
    c = sqlite3.connect(DB)
    out = {k: (m, t) for k, m, t in c.execute(
        "SELECT kind, model, created_at FROM analyses WHERE video_id=?", (video_id,))}
    c.close()
    return out


FORCE = "--force" in sys.argv


def run_one(video_id, kind):
    p = subprocess.run(
        [EXE, "--run-analysis", kind, video_id] + (["--force"] if FORCE else []),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "TRANSNOTE_DATA_DIR": DATA,
             "TRANSNOTE_RUNTIME_DIR": os.path.join(ROOT, "runtime"),
             "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
    )
    err = "\n".join(
        l for l in (p.stderr or "").splitlines()
        if any(k in l for k in ("失败", "error", "Error", "超时", "timeout", "tokens in="))
    )
    return kind, p.returncode, err


def main():
    if len(sys.argv) < 2:
        print("用法: verify_batch_coverage.py <video_id> [--clean]")
        return 2
    video = sys.argv[1]
    clean = "--clean" in sys.argv

    if clean:
        c = sqlite3.connect(DB)
        n = c.execute("DELETE FROM analyses WHERE video_id=?", (video,)).rowcount
        c.commit()
        c.close()
        print(f"已清空 {video} 的 {n} 条分析（制造全缺状态）")

    print(f"\n并发发起 {len(EXPECTED)} 项（与界面「生成分析」同一条链路）…")
    results = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(EXPECTED)) as ex:
        for kind, code, err in ex.map(lambda k: run_one(video, k), [k for k, _ in EXPECTED]):
            results[kind] = (code, err)
            print(f"  {kind:16} exit={code}")

    have = rows(video)
    print("\n=== 逐项覆盖情况 ===")
    missing = []
    for kind, label in EXPECTED:
        if kind in have:
            model, created = have[kind]
            print(f"  ✅ {label:16} ({kind:14}) {model} {created}")
        else:
            missing.append((kind, label))
            print(f"  ❌ {label:16} ({kind:14}) **缺失**")
    extra = [k for k in have if k not in [x for x, _ in EXPECTED]]
    if extra:
        print(f"  （额外的键：{extra}）")

    if missing:
        print("\n=== 缺失项的错误日志 ===")
        for kind, label in missing:
            code, err = results.get(kind, ("?", ""))
            print(f"  [{label}] exit={code}")
            for line in err.splitlines()[-6:]:
                print(f"      {line}")
    print("\n" + ("全部 7 项齐全 ✅" if not missing else f"缺 {len(missing)} 项 ❌"))
    return 0 if not missing else 1


if __name__ == "__main__":
    sys.exit(main())
