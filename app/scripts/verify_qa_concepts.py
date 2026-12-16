# -*- coding: utf-8 -*-
"""端到端验证「自己标记不懂的地方 + AI 归纳」与「知识点清单」（用户 2026-09 的 ③）。

为什么必须端到端跑：这条链路的每一环都可能悄悄失效 ——
  标记有没有真的落库、答疑是不是**只发了标记的段落**（发整篇就白花钱）、
  时间戳能不能点回原文、标记改了缓存会不会失效、没有标记时会不会白白发请求。
单测（analysis.rs / db.rs）各管一环，这里把整条链路走一遍。

全程用**临时数据目录** + 本地假服务（mock_openai_server.py），不碰用户真实数据、不花钱。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_qa_concepts.py
"""
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
PY = sys.executable
MOCK = os.path.join(ROOT, "scripts", "mock_openai_server.py")

FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


LINES = [
    "buongiorno a tutti oggi parliamo della forza di gravità",
    "la forza di gravità è una forza fondamentale della natura",
    "Newton ha formulato tre leggi del moto molto importanti",
    "la prima legge si chiama principio di inerzia",
    "la seconda legge lega forza massa e accelerazione",
    "la terza legge dice che ogni azione ha una reazione uguale",
    "adesso vediamo un esempio pratico con un piano inclinato",
    "calcoliamo la componente della forza lungo il piano",
    "il risultato dipende dall angolo di inclinazione",
    "per casa esercitatevi sugli esercizi del capitolo quattro",
    "la prossima lezione parleremo di energia cinetica",
    "grazie e arrivederci alla prossima settimana",
]
VIDEO = "tn-verify-qa"


def seed(db, base_url, marks):
    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) VALUES (?,?,?,?,1,?,?,?,?)",
        (VIDEO, "答疑自检", f"local://{VIDEO}", len(LINES), len(LINES), "it",
         "2026-09-25 10:00:00", "2026-09-25 10:00:00"),
    )
    for i, t in enumerate(LINES):
        c.execute(
            "INSERT OR REPLACE INTO transcript_segments"
            "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,?,?,?,?,'refined')",
            (VIDEO, i, i * 15000, i * 15000 + 14000, t),
        )
    for i in marks:
        c.execute(
            "INSERT OR REPLACE INTO marks(video_id,seg_index,source,note,created_at) "
            "VALUES (?,?,'refined',NULL,?)",
            (VIDEO, i, "2026-09-25 10:00:00"),
        )
    for k, v in {
        "setting:ai_enabled": "true",
        "setting:ai_api_key": "test-key-not-real",
        "setting:ai_base_url": base_url,
        "setting:ai_model": "deepseek-flash",
        "setting:target_lang": "zh",
    }.items():
        c.execute(
            "INSERT INTO schema_meta (key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (k, v),
        )
    c.commit()
    c.close()


def run(data, kind, force=True):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    cmd = [EXE, "--run-analysis", kind, VIDEO]
    if force:
        cmd.append("--force")
    p = subprocess.run(cmd, capture_output=True, env=env, timeout=300)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def stored(db, kind):
    c = sqlite3.connect(db)
    row = c.execute(
        "SELECT payload, model, created_at FROM analyses WHERE video_id=? AND kind=?",
        (VIDEO, kind),
    ).fetchone()
    c.close()
    return row


def anchors(db):
    c = sqlite3.connect(db)
    rows = [r[0] for r in c.execute(
        "SELECT start_ms FROM transcript_segments WHERE video_id=? AND source='refined'", (VIDEO,))]
    c.close()
    return set(rows)


def main():
    tmp = tempfile.mkdtemp(prefix="tn-qa-")
    data = os.path.join(tmp, "data")
    os.makedirs(data, exist_ok=True)
    db = os.path.join(data, "data.db")
    port = free_port()
    base_url = f"http://127.0.0.1:{port}/v1"
    mock_log = os.path.join(data, "mock.log")

    print("== 准备：起本地假服务 + 临时数据目录 ==")
    log = open(mock_log, "w", encoding="utf-8")
    env_mock = dict(os.environ)
    # 让假服务把收到的 user 原文落盘：自检要靠它证明"没标记的段落没发出去"
    env_mock["TN_MOCK_USER_DUMP"] = os.path.join(tmp, "user_dump.txt")
    srv = subprocess.Popen([PY, MOCK, str(port)], stdout=log, stderr=subprocess.STDOUT, env=env_mock)
    time.sleep(1.5)
    try:
        # 先跑一次让程序自己建表（还没有内容，报错是预期的）
        env = dict(os.environ)
        env["TRANSNOTE_DATA_DIR"] = data
        subprocess.run([EXE, "--run-analysis", "chapters", "bootstrap", "--force"],
                       capture_output=True, env=env, timeout=300)

        # ---- 场景 1：没有标记时，答疑必须**拒绝并且不发请求** ----
        print("\n== 场景 1：没标记就点答疑 → 应给可操作的提示，且不调用模型 ==")
        seed(db, base_url, marks=[])
        code, out, err = run(data, "qa")
        check(code != 0, "没有标记时报错退出（没有硬着头皮生成）")
        check("标记" in (out + err), "错误信息里告诉用户先去标记")
        log.flush()
        body = open(mock_log, encoding="utf-8", errors="replace").read()
        check("stage=qa" not in body, "确认**没有**把请求发出去（假服务没收到 qa）")

        # ---- 场景 2：标记 3 段 → 只发这 3 段（+上下文） ----
        print("\n== 场景 2：标记 3 段 → 答疑只发标记段，且能解析存库 ==")
        c = sqlite3.connect(db)
        c.execute("DELETE FROM marks WHERE video_id=?", (VIDEO,))
        c.commit()
        c.close()
        seed(db, base_url, marks=[2, 6, 9])
        code, out, err = run(data, "qa")
        check(code == 0, f"生成成功（exit={code}）")
        payload = stored(db, "qa")
        check(payload is not None, "结果已存进 analyses(kind=qa)")
        if payload:
            d = json.loads(payload[0])
            items = d.get("items") or []
            check(len(items) == 3, f"逐条讲解 3 处标记（实得 {len(items)}）")
            check(bool(d.get("advice")), "给了复习建议")
            check(all(i.get("explain") for i in items), "每条都有讲解")
            real = anchors(db)
            refs = [ms for i in items for ms in (i.get("refs_ms") or [])]
            check(refs and all(ms in real for ms in refs),
                  f"时间戳都能点回原文（{refs[:3]} 都落在真实锚点上）")
            pts = [i.get("point", "") for i in items]
            check(any("Newton" in p or "prima legge" in p or "esercizi" in p for p in pts),
                  f"point 是被标记那几句的原文（实得 {pts[0][:30] if pts else ''}）")
        log.flush()
        body = open(mock_log, encoding="utf-8", errors="replace").read()
        qa_lines = [l for l in body.splitlines() if "qa_marks=" in l]
        check(bool(qa_lines), "假服务收到的是 qa 阶段")
        if qa_lines:
            n = int(re.search(r"qa_marks=(\d+)", qa_lines[-1]).group(1))
            check(n == 3, f"请求里正好 3 处标记（实得 {n}）—— 没有整篇发出去")
        # 直接看发出去的 user 原文：只该有 标记段 + 前后各一段，
        # **没标记也没挨着标记**的段落必须不出现（这才叫"只发标记段"）。
        dump = os.path.join(tmp, "user_dump.txt")
        sent = open(dump, encoding="utf-8", errors="replace").read() if os.path.exists(dump) else ""
        check(bool(sent), "抓到了发出去的 user 原文（用于核对发了哪几段）")
        if sent:
            # 标记在第 2/6/9 段 → 各带前后一段 = 1,2,3 / 5,6,7 / 8,9,10
            for i in (0, 4, 11):
                check(LINES[i] not in sent, f"没标记的第 {i} 段没有被发出去")
            for i in (2, 6, 9):
                check(LINES[i] in sent, f"标记的第 {i} 段确实发出去了")

        # ---- 场景 3：标记没变 → 命中缓存；标记变了 → 必须重算 ----
        print("\n== 场景 3：标记指纹进缓存键：没变就命中，变了就重算 ==")
        code, out, err = run(data, "qa", force=False)
        check(code == 0, "不带 --force 再跑一次成功")
        check("命中缓存" in (out + err) or '"cached": true' in out.replace(" ", ""),
              "标记没变 → 命中缓存（零模型调用）")
        seed(db, base_url, marks=[2, 6, 9, 11])
        code, out, err = run(data, "qa", force=False)
        check(code == 0, "标记增加后再跑成功")
        check("命中缓存" not in (out + err), "标记变了 → **不再**命中缓存（会重新生成）")
        payload = stored(db, "qa")
        d = json.loads(payload[0]) if payload else {}
        check(len(d.get("items") or []) == 4, f"重算后是 4 处标记（实得 {len(d.get('items') or [])}）")

        # ---- 场景 4：知识点清单 ----
        print("\n== 场景 4：知识点清单（AI 版）能生成、能存、时间戳可点 ==")
        code, out, err = run(data, "concepts")
        check(code == 0, f"生成成功（exit={code}）")
        payload = stored(db, "concepts")
        check(payload is not None, "结果已存进 analyses(kind=concepts)")
        if payload:
            d = json.loads(payload[0])
            items = d.get("items") or []
            check(len(items) >= 3, f"至少几条知识点（实得 {len(items)}）")
            check(all(i.get("name") for i in items), "每条都有名称")
            check(any(i.get("level") for i in items), "带等级分类（基础/重点/易错）")
            real = anchors(db)
            refs = [ms for i in items for ms in (i.get("refs_ms") or [])]
            check(all(ms in real for ms in refs), "时间戳都落在真实锚点上")

        # ---- 场景 5：新产物能进复习文档（导出链路也要认得它们）----
        # 2026-10-25 起一次只导一类（同界面「导出」跟着当前标签）：知识点、答疑各导一份
        print("\n== 场景 5：答疑 / 知识点各自能导出成复习文档 ==")
        env = dict(os.environ)
        env["TRANSNOTE_DATA_DIR"] = data
        mds = {}
        for kind in ("concepts", "qa"):
            out_md = os.path.join(tmp, f"review-{kind}.md")
            p = subprocess.run(
                [EXE, "--export-analysis", "md", VIDEO, out_md, kind],
                capture_output=True, env=env, timeout=300,
            )
            check(p.returncode == 0, f"导出 {kind}.md 成功（exit={p.returncode}）")
            mds[kind] = open(out_md, encoding="utf-8", errors="replace").read() if os.path.exists(out_md) else ""
        check("*知识点*" in mds["concepts"], "知识点那份的眉题是「知识点」")
        check("*答疑*" in mds["qa"] and "### 标记 1" in mds["qa"], "答疑那份的眉题是「答疑」，逐条「标记 n」")
        md = mds["concepts"] + "\n" + mds["qa"]
        if payload:  # 场景 4 的结果
            d = json.loads(payload[0])
            first = (d.get("items") or [{}])[0].get("name", "")
            check(bool(first) and first in md, f"知识点内容进了文档（{first}）")
        qa_payload = stored(db, "qa")
        if qa_payload:
            qd = json.loads(qa_payload[0])
            ex = (qd.get("items") or [{}])[0].get("explain", "")[:12]
            check(bool(ex) and ex in md, "答疑讲解进了文档")
            check(bool(qd.get("advice")) and qd["advice"][:10] in md, "复习建议进了文档")

        # ---- 场景 6：两类的标记/产物互不干扰 ----
        print("\n== 场景 6：marks 表只属于这条内容；删内容时级联清掉 ==")
        c = sqlite3.connect(db)
        n = c.execute("SELECT COUNT(*) FROM marks WHERE video_id=?", (VIDEO,)).fetchone()[0]
        # ⚠️ Python 的 sqlite3 默认 **不开外键**（PRAGMA foreign_keys 默认 0），
        # 不显式打开的话这里删 videometa 不会级联 —— 我第一版就栽在这，
        # 误以为"级联坏了"。程序自己的连接是开着的（db::open 每连接都开，
        # Rust 侧有 marks_round_trip_and_cascade 专门钉住这件事）。
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("DELETE FROM videometa WHERE video_id=?", (VIDEO,))
        c.commit()
        left = c.execute("SELECT COUNT(*) FROM marks WHERE video_id=?", (VIDEO,)).fetchone()[0]
        c.close()
        check(n == 4, f"删之前有 4 条标记（实得 {n}）")
        check(left == 0, f"删内容后标记被级联清掉（还剩 {left}）")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except Exception:  # noqa: BLE001
            srv.kill()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（端到端：标记 → 只发标记段 → 解析 → 存库 → 缓存失效 → 级联删除）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
