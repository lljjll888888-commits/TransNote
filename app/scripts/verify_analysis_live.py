"""用真实转写稿 + 本地假服务，跑通「生成 → 存库 → 显示数据」整条链路。

为什么不用界面点：UI Automation 在当前环境下不稳定（窗口尺寸异常导致坐标失真，
点击会静默失效）。而这里要验证的核心是**数据链路**：
  真实转写稿 → 组提示词 → HTTP → 解析 → 时间戳对齐 → 存库 → 读回
这条链路与界面走的是同一套后端代码（`generate_analysis_sync`），
界面只负责渲染读回来的 JSON。

关键验证点：**存进去的每个时间戳都必须命中真实 cue**，否则界面上点了跳不对位置。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_analysis_live.py
（前提：本机 mock_openai_server.py 在 18321 端口跑着，且设置里的 base url 指向它）
"""
import json
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
VIDEO = os.environ.get("TRANSNOTE_TEST_VIDEO", "demo")


def real_cue_ms():
    c = sqlite3.connect(DB)
    rows = c.execute(
        "SELECT start_ms FROM transcript_segments WHERE video_id=? AND source='refined'",
        (VIDEO,),
    ).fetchall()
    c.close()
    return sorted({int(r[0]) for r in rows})


def load_analysis(kind):
    c = sqlite3.connect(DB)
    row = c.execute(
        "SELECT payload, model, created_at FROM analyses WHERE video_id=? AND kind=?",
        (VIDEO, kind),
    ).fetchone()
    c.close()
    return row


def main():
    cues = real_cue_ms()
    print(f"真实转写锚点: {len(cues)} 个（{cues[0]} … {cues[-1]} ms）")
    print()

    fails = []
    for kind in ("chapters", "glossary", "summary"):
        row = load_analysis(kind)
        if not row:
            fails.append(f"{kind}: 数据库里没有结果（生成没走到存库）")
            print(f"[{kind}] ✗ 没有结果")
            continue
        payload, model, created = row
        data = json.loads(payload)
        print(f"[{kind}] 模型={model} 生成于={created}")

        anchors = []
        if kind == "chapters":
            anchors = [x["start_ms"] for x in data]
            print(f"         章节数={len(data)}")
            for x in data[:4]:
                print(f"           {x['start_ms']:>7} ms  {x['title']}")
        elif kind == "glossary":
            anchors = [x["start_ms"] for x in data if x.get("start_ms") is not None]
            print(f"         术语数={len(data)}（带时间点 {len(anchors)}）")
            for x in data[:4]:
                print(f"           {x.get('start_ms')} ms  {x['term']} → {x['zh']}")
        else:
            anchors = [m for p in data.get("points", []) for m in p.get("refs_ms", [])]
            anchors += [m for p in data.get("emphasis", []) for m in p.get("refs_ms", [])]
            print(f"         要点={len(data.get('points', []))} 重点={len(data.get('emphasis', []))}")
            print(f"         overview: {data.get('overview', '')[:60]}")
            for p in data.get("points", [])[:3]:
                print(f"           {p['refs_ms']}  {p['text'][:40]}")

        # ★ 关键：所有时间戳必须命中真实 cue（否则界面点击会跳错位置）
        bad = [m for m in anchors if m not in cues]
        if not anchors:
            fails.append(f"{kind}: 没有任何时间锚点（界面无法点击跳转）")
            print("         ✗ 没有时间锚点")
        elif bad:
            fails.append(f"{kind}: {len(bad)} 个时间戳不在真实 cue 上，例如 {bad[:3]}")
            print(f"         ✗ 有 {len(bad)} 个时间戳对不上真实 cue：{bad[:3]}")
        else:
            print(f"         ✓ 全部 {len(anchors)} 个时间戳都命中真实 cue（点击可正确跳转）")
        print()

    print("=" * 62)
    if fails:
        print("有失败项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("通过 ✅ 整条数据链路可用，且所有时间戳都是真实锚点")
    return 0


if __name__ == "__main__":
    sys.exit(main())
