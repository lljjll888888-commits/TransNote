# -*- coding: utf-8 -*-
"""端到端验证「翻译模型设置真的生效」（用户 2026-09 的 ⑤，分发前换掉 NLLB）。

为什么需要它：翻译模型从写死的 nllb 改成设置项之后，最容易出的错是
"设置看着有、实际没传下去"（这个项目里出现过同类问题：设置项加了但参数没发）。
所以这里真跑两遍：把设置设成 nllb 翻一次、再设成 m2m100 翻一次，
从数据库里把**两次的译文**取出来比对，并断言译文确实不同、日志里模型名对得上。

全程用**临时数据目录**（TRANSNOTE_DATA_DIR 指向 temp），不碰用户真实数据。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_mt_model_switch.py
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
#: 跑 Python 子进程（实时翻译）用的解释器：就是当前这个 venv 的
PY = sys.executable

FAILURES = []
VIDEO = "tn-verify-mt"

LINES = [
    "la forza di gravità è una forza fondamentale della natura",
    "le tre leggi del moto di Newton si studiano a scuola",
    "il dominio della funzione è l insieme dei numeri reali",
    "la corrente elettrica e la tensione si misurano con il tester",
]


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def bootstrap(data):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    subprocess.run([EXE, "--run-analysis", "chapters", "bootstrap", "--force"],
                   capture_output=True, env=env, timeout=300,
                   encoding="utf-8", errors="replace")


def link_models(data):
    """把**真实数据目录里的 models** 用目录联接挂进临时数据目录。

    为什么必须这么做：翻译要真加载模型（GB 级），复制一份既慢又浪费；
    而 Rust 起 worker 时会**硬写** `TN_MODELS_DIR = <数据目录>/models`，
    靠环境变量指过去没用。Windows 的目录联接（mklink /J）免管理员、瞬时完成。
    """
    real = os.path.join(ROOT, "data", "models")   # ROOT 就是 app\，models 在 app\data\models
    dst = os.path.join(data, "models")
    if os.path.exists(dst) or not os.path.isdir(real):
        return
    r = subprocess.run(["cmd", "/c", "mklink", "/J", dst, real],
                       capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        print(f"  （建立模型目录联接失败：{r.stdout.strip()} {r.stderr.strip()}）")


def seed(db):
    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) VALUES (?,?,?,?,1,?,?,?,?)",
        (VIDEO, "翻译模型自检", f"local://{VIDEO}", len(LINES), len(LINES), "it",
         "2026-09-25 10:00:00", "2026-09-25 10:00:00"),
    )
    for i, t in enumerate(LINES):
        c.execute(
            "INSERT OR REPLACE INTO transcript_segments"
            "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,?,?,?,?,'refined')",
            (VIDEO, i, i * 15000, i * 15000 + 14000, t),
        )
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES ('setting:target_lang','zh') "
        "ON CONFLICT(key) DO UPDATE SET value='zh'"
    )
    c.commit()
    c.close()


def set_mt(db, alias):
    c = sqlite3.connect(db)
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES ('setting:mt_model',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (alias,),
    )
    c.commit()
    c.close()


def run_translate(data):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    p = subprocess.run([EXE, "--translate", VIDEO], capture_output=True, env=env, timeout=900)
    return (
        p.returncode,
        p.stdout.decode("utf-8", "replace"),
        p.stderr.decode("utf-8", "replace"),
    )


def translations(db):
    c = sqlite3.connect(db)
    c.text_factory = lambda b: b.decode("utf-8", "replace")
    rows = [
        r[0]
        for r in c.execute(
            "SELECT translation FROM transcript_segments WHERE video_id=? AND source='refined' "
            "ORDER BY seg_index",
            (VIDEO,),
        )
    ]
    c.close()
    return rows


def main():
    # 行缓冲：这个脚本要跑好几遍真模型（分钟级），被重定向到文件时如果按块缓冲，
    # 中途出问题就只看到一个空文件（实测排查时被坑过）。每行都刷出来最省事。
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except AttributeError:
        pass
    if not os.path.isfile(EXE):
        print(f"找不到 exe：{EXE}")
        return 2
    tmp = tempfile.mkdtemp(prefix="tn-mt-")
    data = os.path.join(tmp, "data")
    os.makedirs(data, exist_ok=True)
    db = os.path.join(data, "data.db")
    try:
        bootstrap(data)
        link_models(data)
        seed(db)

        print("== 1) 默认（nllb）翻译一遍 ==")
        code, out, err = run_translate(data)
        check(code == 0, f"翻译成功（exit={code}）")
        if code != 0:
            # 失败时把 stderr 打出来：不然只看到"exit=1"没法定位
            print("   stderr 尾部：")
            for line in err.strip().splitlines()[-6:]:
                print("     | " + line[:150])
        check("模型 nllb" in out, f"日志里写明用的模型是 nllb（实际：{out.strip()[:60]}）")
        nllb = translations(db)
        check(len(nllb) == len(LINES) and all(nllb), f"四段都有译文（{nllb}）")

        print("\n== 2) 把设置改成 m2m100 再翻一遍（--force 覆盖）==")
        set_mt(db, "m2m100")
        code, out, err = run_translate(data)
        check(code == 0, f"翻译成功（exit={code}）")
        check("模型 m2m100" in out, f"日志里写明用的模型是 m2m100（实际：{out.strip()[:60]}）")
        m2m = translations(db)
        check(len(m2m) == len(LINES) and all(m2m), "四段都有译文")

        print("\n== 3) 两次译文必须不同（否则说明设置根本没传下去）==")
        same = sum(1 for a, b in zip(nllb, m2m) if a == b)
        check(same < len(LINES), f"至少有一段译文不同（相同 {same}/{len(LINES)} 段）")
        for i, (a, b) in enumerate(zip(nllb, m2m)):
            print(f"   {i + 1}. 原文：{LINES[i]}")
            print(f"      nllb  ：{a}")
            print(f"      m2m100：{b}")

        print("\n== 4) 越界值要回落默认（不能把未知别名丢给 worker）==")
        set_mt(db, "不存在的模型")
        code, out, err = run_translate(data)
        check(code == 0, "越界值仍然翻译成功（回落到默认）")
        check("模型 nllb" in out, f"越界值回落成 nllb（实际：{out.strip()[:60]}）")

        print("\n== 5) 实时路径也要拿到同一个模型设置 ==")
        # 实时翻译是 asr_worker 起的子进程，模型名走 record_start 的 mt_model 字段
        # → TN_MT_MODEL 环境变量。这里做**静态一致性检查**（真跑实时需要麦克风）：
        worker = open(os.path.join(ROOT, "runtime", "asr_worker.py"), encoding="utf-8").read()
        check('getattr(RECORDER, "mt_model"' in worker and '"TN_MT_MODEL"' in worker,
              "asr_worker 把 RECORDER.mt_model 传给了实时翻译子进程")
        check("_xlate_dir_name" in worker,
              "实时翻译的\"模型是否安装\"检查按所选模型解析目录（否则换模型后会误报未安装）")
        rec = open(os.path.join(ROOT, "src-tauri", "src", "record.rs"), encoding="utf-8").read()
        check('"mt_model"' in rec, "record_start 载荷里带了 mt_model")
        asr = open(os.path.join(ROOT, "src-tauri", "src", "asr.rs"), encoding="utf-8").read()
        check('"model": mt_model' in asr, "批量翻译载荷里带了所选模型")
        front = open(os.path.join(ROOT, "src", "SettingsView.tsx"), encoding="utf-8").read()
        check("mtModel" in front and "m2m100" in front, "设置页有「翻译模型」这一行")

        # ---- 6) 实时翻译子进程**真的按设置换模型**（审计发现的漏洞）----
        #
        # 以前 live_translate.py 硬编码 NLLB 目录名、只认 NLLB 的写法，
        # 用户把翻译模型切成 m2m100 之后实时那条路照样加载 NLLB ——
        # 设置看着生效、实际没换，分发时的许可问题也因此没被真正解决。
        print("\n== 6) 实时翻译子进程真的按 TN_MT_MODEL 换模型（nllb / m2m100 各跑一句）==")
        for alias in ("nllb", "m2m100"):
            p = subprocess.run(
                [PY, os.path.join(ROOT, "runtime", "live_translate.py")],
                input='{"index":1,"text":"la forza di gravità e la tensione"}\n{"cmd":"quit"}\n',
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                env={**os.environ,
                     "TN_LIVE_MODELS_DIR": os.path.join(ROOT, "data", "models"),
                     "TN_MT_MODEL": alias,
                     "PYTHONUTF8": "1"},
                cwd=os.path.join(ROOT, "runtime"), timeout=600,
            )
            zh = ""
            for line in (p.stdout or "").splitlines():
                if '"live_translation"' in line:
                    zh = json.loads(line).get("zh") or ""
            check(bool(zh) and any("\u4e00" <= ch <= "\u9fff" for ch in zh),
                  f"{alias}：实时路径给出了中文（{zh[:24]}）")
            check(f"加载翻译模型 {alias}" in (p.stderr or ""),
                  f"{alias}：日志里写明加载的是 {alias}（不是写死的 nllb）")

        # ---- 7) 语言表不能再跑偏（审计就是靠这个发现实时翻译少 10 种语言的）----
        print("\n== 7) 语言码表只有一份，且覆盖设置页能选的全部语言 ==")
        sys.path.insert(0, os.path.join(ROOT, "runtime"))
        import mt_lang  # noqa: E402

        settings_rs = open(
            os.path.join(ROOT, "src-tauri", "src", "settings.rs"), encoding="utf-8"
        ).read()
        m = re.search(r"TARGET_LANGS[^=]*=\s*\[(.*?)\]", settings_rs, re.S)
        ui_langs = set(re.findall(r'"([a-z\-]{2,5})"', m.group(1))) if m else set()
        missing = sorted(x for x in ui_langs if x not in mt_lang.NLLB_LANG)
        check(bool(ui_langs), f"从 settings.rs 解析出界面可选语言（{len(ui_langs)} 种）")
        check(not missing, f"mt_lang.NLLB_LANG 覆盖全部界面语言（缺：{missing or '无'}）")
        for f in ("asr_worker.py", "live_translate.py"):
            src = open(os.path.join(ROOT, "runtime", f), encoding="utf-8").read()
            check("import mt_lang" in src, f"{f} 从共用模块取语言表（不再各存一份）")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print()
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过（设置 → worker → 译文 端到端，含越界回落与实时路径一致性）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
