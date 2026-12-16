"""端到端验证「思考档位」这个设置项真的生效（用户 2026-09 新增）。

为什么需要它：思考档位是**成本开关**，但它最终落在 HTTP 请求体的两个字段上
（`reasoning_effort` / `thinking`）。只看设置页截图或只看代码，
都无法证明"用户选了 off，请求里真的没再带思考参数"——
设置项假作用的先例这个项目里已经有过一次（见 verify_auto_chapters.py 的开头）。

所以这里跑**真链路**：真的起 exe、真的发 HTTP、真的解析响应、真的记账。
唯一的替身是那个本地假服务（mock_openai_server.py），它会把收到的
思考参数原样打印出来，于是"发出去的到底是什么"变成了可断言的事实。

全程使用**临时数据目录**（TRANSNOTE_DATA_DIR 指向 temp），不碰用户的真实数据。

用法：
  runtime\\venv\\Scripts\\python.exe scripts\\verify_thinking_levels.py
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))   # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")
PY = sys.executable
MOCK = os.path.join(ROOT, "scripts", "mock_openai_server.py")

FAILURES = []

# 12 段够触发"章节"（下限 40 字），也够 mock 切出几个章节。
# 提到模块级：场景 5 要用它**精确重建**程序该发出的那份数据，
# 好和假服务实测的前缀重合度对比。
TRANSCRIPT_LINES = [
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


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)
    return cond


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def seed(db, video_id, base_url):
    """建一条录音 + 一段转写稿 + 把 AI 设置指到假服务。"""
    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) "
        "VALUES (?,?,?,?,1,?,?,?,?)",
        (video_id, "思考档位自检", f"local://{video_id}", 12, 12, "it",
         "2026-09-20 10:00:00", "2026-09-20 10:00:00"),
    )
    # 12 段够触发"章节"（下限 40 字），也够 mock 切出几个章节
    lines = TRANSCRIPT_LINES
    for i, t in enumerate(lines):
        c.execute(
            "INSERT OR REPLACE INTO transcript_segments"
            "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,?,?,?,?,'refined')",
            (video_id, i, i * 15000, i * 15000 + 14000, t),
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


def seed_bad_video(db, video_id, base_url):
    """再造一条"转写稿里带魔力标记"的录音：假服务看到这个标记会返回**救不回来**的输出，
    用来验证"解析失败 → 把模型原文落盘 → 错误信息里给出路径"这条诊断链路。"""
    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) VALUES (?,?,?,?,1,?,?,?,?)",
        (video_id, "垃圾输出自检", f"local://{video_id}", 1, 1, "it",
         "2026-09-20 10:00:00", "2026-09-20 10:00:00"),
    )
    c.execute(
        "INSERT OR REPLACE INTO transcript_segments"
        "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,0,0,14000,?,'refined')",
        (video_id, "MAGICGARBAGE questa lezione parla dell impero carolingio e delle sue strutture"),
    )
    c.commit()
    c.close()


def seed_long_video(db, video_id, base_url, n=960):
    """造一条**够长**的转写稿：让摘要真的走"多分块 + 合并"（≥3 个阶段）。

    为什么要它：重试计数跨阶段累加这个 bug，只有在多阶段时才会显形。
    12 条的小稿子只有 1 块，走不到合并阶段，测不出来。
    ⚠️ 2026-10-15 起稿子 ≤ 6 万字（analysis::SUMMARY_WHOLE_MAX_CHARS）时摘要整节一次出，
    所以默认造 960 段（约 6.6 万字）才会走分块；传 n=240（约 1.7 万字）就是"一般长度的课"。
    """
    c = sqlite3.connect(db)
    c.execute(
        "INSERT OR REPLACE INTO videometa"
        "(video_id,title,webpage_url,cue_count,has_transcript,transcript_segs,"
        " transcript_lang,created_at,updated_at) VALUES (?,?,?,?,1,?,?,?,?)",
        (video_id, "长稿自检", f"local://{video_id}", n, n, "it",
         "2026-09-20 10:00:00", "2026-09-20 10:00:00"),
    )
    for i in range(n):
        # 每段约 70 字符 → 960 段约 6.6 万字 → chunk_cues(6000) 切成十几块（+1 次合并）
        text = f"lezione numero {i} sulla storia medievale e sulle strutture del potere"
        c.execute(
            "INSERT OR REPLACE INTO transcript_segments"
            "(video_id,seg_index,start_ms,end_ms,text,source) VALUES (?,?,?,?,?,'refined')",
            (video_id, i, i * 15000, i * 15000 + 14000, text),
        )
    c.commit()
    c.close()


def set_thinking(db, value):
    c = sqlite3.connect(db)
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES ('setting:ai_thinking',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (value,),
    )
    c.commit()
    c.close()


def run_once(data, video_id, kind="chapters"):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    p = subprocess.run(
        [EXE, "--run-analysis", kind, video_id, "--force"],
        capture_output=True, env=env, timeout=300,
    )
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


REQ_RE = re.compile(
    r"model=(?P<model>\S+) reasoning_effort=(?P<reasoning_effort>\S+) "
    r"thinking=(?P<thinking>.*?) max_tokens=(?P<max_tokens>\S+) "
    r"temperature=(?P<temperature>\S+)$"
)


def seed_chat_with_image(data, video_id):
    """直接按 chat.json 的格式造一份"已经上传了一张图"的对话记录。

    为什么不用界面/命令上传：`chat_upload` 是 Tauri 命令，无界面入口没有它；
    而这里要验证的是**拼上下文**的行为（图片是否自成一条消息、历史是否被污染），
    所以直接把落盘格式写出来即可 —— 格式就是 ChatRecord 的序列化结果。
    """
    d = os.path.join(data, "ChatRecords", video_id)
    files = os.path.join(d, "files")
    os.makedirs(files, exist_ok=True)
    png = bytes.fromhex(
        "89504e470d0a1a0a0000000d494844520000000100000001080600000"
        "01f15c4890000000a49444154789c63000100000500010d0a2db4000000"
        "0049454e44ae426082"
    )
    # 故意撑到 ~300KB（base64 后 ~400k 字符）：图片是整条提示词里最贵的一块，
    # 用一个 70 字节的小图测不出"位置放错会丢多少前缀"。
    png = png + os.urandom(300_000)
    with open(os.path.join(files, "lavagna.png"), "wb") as f:
        f.write(png)
    rec = {
        "video_id": video_id,
        "title": "思考档位自检",
        "created_at": "2026-09-20T10:00:00",
        "updated_at": "2026-09-20T10:00:00",
        "messages": [],
        "files": [{
            "name": "lavagna.png",
            "stored": "lavagna.png",
            "size": len(png),
            "kind": "image",
            "note": "PNG 1x1（自检用）",
            "chars": 0,
            "added_at": "2026-09-20T10:00:00",
        }],
    }
    with open(os.path.join(d, "chat.json"), "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False)


def run_chat_once(data, video_id, question):
    """无界面提一个问题（走与界面完全相同的链路：拼上下文 → 调模型 → 落库）"""
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data
    p = subprocess.run(
        [EXE, "--chat-ask", video_id, question],
        capture_output=True, env=env, timeout=300,
    )
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def mock_requests(log_path):
    """把假服务打印的请求行解析成 dict（每行一个请求）。

    thinking 的值可能是 `{'type': 'disabled'}`（含空格），所以它必须
    单独用非贪婪匹配整段抓出来，不能按空白切词。
    """
    if not os.path.isfile(log_path):
        return []
    out = []
    with open(log_path, "r", encoding="utf-8", errors="replace") as f:
        for line in f:
            m = REQ_RE.search(line.strip())
            if m:
                out.append(m.groupdict())
    return out


def main():
    if not os.path.isfile(EXE):
        print(f"找不到 exe：{EXE}\n先跑 app\\scripts\\build.ps1")
        return 2

    data = os.path.join(tempfile.gettempdir(), "transnote-verify-thinking")
    if os.path.isdir(data):
        shutil.rmtree(data, ignore_errors=True)
    os.makedirs(data)
    db = os.path.join(data, "data.db")
    video_id = "tn-verify-thinking"
    port = free_port()
    base_url = f"http://127.0.0.1:{port}/v1"
    mock_log = os.path.join(data, "mock.log")

    print("== 准备：起本地假服务（会把收到的思考参数打印出来） ==")
    log = open(mock_log, "w", encoding="utf-8")
    srv = subprocess.Popen([PY, MOCK, str(port)], stdout=log, stderr=subprocess.STDOUT)
    time.sleep(1.5)

    try:
        print(f"   假服务 http://127.0.0.1:{port}/v1")
        print(f"   临时数据目录 {data}")

        # 先跑一次让程序自己建表（此时还没有转写稿，报错是预期的）
        env = dict(os.environ)
        env["TRANSNOTE_DATA_DIR"] = data
        subprocess.run([EXE, "--run-analysis", "chapters", "bootstrap", "--force"],
                       capture_output=True, env=env, timeout=300)
        seed(db, video_id, base_url)

        # ---- 场景 1：auto（默认档）→ 章节应当落到 low ----
        print("\n== 场景 1：思考档位 = auto（章节属'有实测依据'的分类，应降档） ==")
        set_thinking(db, "auto")
        code, out, err = run_once(data, video_id)
        check(code == 0, f"分析成功（exit={code}）")
        check("思考档位 auto → low" in err, "日志里写明 auto 解析成了 low")
        check('"chapters"' in out, "返回了章节 JSON")
        # 命中/未命中都必须被采集。2026-09 起这两个数只在**统一的那一行**里打印
        # （ai::note_usage），所以这里按新格式取。
        hits = re.search(r"本次调用：输入 (\d+) token（命中 (\d+) / 未命中 (\d+)", err)
        check(hits is not None, "从 usage 里读到了缓存命中/未命中字段")
        if hits:
            total, hit, miss = (int(hits.group(i)) for i in (1, 2, 3))
            check(hit > 0 and miss > 0, f"命中/未命中都被采集（hit={hit} miss={miss}）")
            check(hit + miss == total, f"命中+未命中 = 输入总量（{hit}+{miss}≠{total}）")
        # 2026-09：逐次调用也要打命中率（不只算总账）——出问题的往往是某一次
        per_call = re.search(r"本次调用：输入 (\d+) token（命中 (\d+) / 未命中 (\d+)，命中率 (\d+)%）", err)
        check(per_call is not None, "每次调用都打了一行含命中率的日志")
        if per_call:
            check(per_call.group(4) == "70", f"逐次命中率算对（{per_call.group(4)}%）")
        check("前缀缓存命中率" in err, "成本行里给出了命中率")
        check("70%" in err, "命中率算对了（假服务固定回 7:3）")
        # 2026-09-29 起：这条录音在本进程里的**第一次**调用是"建缓存"，按定义不可能命中，
        # 单列成「建缓存的首次调用」、不计入「可共享的调用命中率」（用户被那个 0% 误导过，见 ai::note_call）。
        # 这里每次分析都是新进程、只调一次 → 只能看到"建缓存"那一笔，看不到可共享样本。
        # （原断言"成本行里有可共享命中率"与这个设计矛盾，自 2026-09-29 起就一直是红的；
        #   可共享命中率本身的算法由 ai.rs 的单元测试守着。）
        check("建缓存的首次调用" in err, "首次调用单列为「建缓存」（不混进可共享命中率）")
        check("可共享的调用命中率" not in err, "只有一次调用时没有可共享样本，不硬算")
        check("思考档位改为" not in err, "没有出现无关的档位提示")
        check("模型 deepseek-flash" in err, "逐次日志里带上了模型名")
        # 重试数不能超过调用数（真机日志里出现过"6 次调用、其中重试 10 次"）
        m_calls = re.search(r"累计 (\d+) 次模型调用（其中重试 (\d+) 次）", err)
        check(m_calls is not None, "成本行里有调用次数与重试次数")
        if m_calls:
            n_calls, n_retry = int(m_calls.group(1)), int(m_calls.group(2))
            check(n_retry < n_calls, f"重试次数必须小于调用次数（{n_retry} < {n_calls}）")

        reqs = mock_requests(mock_log)
        check(len(reqs) >= 1, f"假服务收到了请求（{len(reqs)} 次）")
        if reqs:
            r = reqs[-1]
            check(r.get("reasoning_effort") == "low", f"请求里 reasoning_effort=low（实际 {r.get('reasoning_effort')}）")
            check(r.get("thinking") == "None", "没有发 thinking 参数（low 档用 effort 表达）")
            # max_tokens：2026-09 真机故障后**撤掉**（语义不明，见 analysis.rs 的说明）。
            # 这条断言就是防止有人"顺手再加回来"。
            check(r.get("max_tokens") == "None", f"不再发送 max_tokens（实际 {r.get('max_tokens')}）")
            check(r.get("temperature") == "None", "不再发无效的 temperature")
        # ---- 场景 2：off → 应当只发 thinking=disabled，且不再发 effort ----
        print("\n== 场景 2：思考档位 = off（显式关闭思考） ==")
        set_thinking(db, "off")
        n_before = len(mock_requests(mock_log))
        code, out, err = run_once(data, video_id)
        check(code == 0, f"分析成功（exit={code}）")
        check("思考档位 off → off" in err, "日志里写明 off 解析成了 off")
        reqs = mock_requests(mock_log)
        check(len(reqs) > n_before, "假服务又收到了请求")
        if len(reqs) > n_before:
            r = reqs[-1]
            # 假服务打印的是 Python dict 形式：{'type': 'disabled'}（含空格）
            check("disabled" in r.get("thinking", ""), f"发了 thinking=disabled（实际 {r.get('thinking')}）")
            check(r.get("reasoning_effort") == "None", "关闭思考时不再发 reasoning_effort（两个参数语义冲突）")

        # ---- 场景 3：max → 用户显式选的档位必须压过 auto 路由 ----
        print("\n== 场景 3：思考档位 = max（显式选择必须压过 auto 路由） ==")
        set_thinking(db, "max")
        n_before = len(mock_requests(mock_log))
        code, out, err = run_once(data, video_id)
        check(code == 0, f"分析成功（exit={code}）")
        check("思考档位 max → max" in err, "日志里写明 max 就是 max")
        reqs = mock_requests(mock_log)
        if len(reqs) > n_before:
            r = reqs[-1]
            check(r.get("reasoning_effort") == "max", f"请求里 reasoning_effort=max（实际 {r.get('reasoning_effort')}）")

        # ---- 场景 4：档位变化必须让缓存键失效（不然会拿到别的档位的结果） ----
        print("\n== 场景 4：换档位后缓存键应当变化 ==")
        c = sqlite3.connect(db)
        rows = c.execute(
            "SELECT cache_key FROM analyses WHERE video_id=? AND kind='chapters'",
            (video_id,),
        ).fetchall()
        c.close()
        keys = [r[0] for r in rows if r[0]]
        check(len(keys) >= 1, f"缓存键已落库（{len(keys)} 条）")
        if keys:
            # 键格式现在是 v3（analysis_flow.rs 的 generate_analysis_sync；v2→v3 时这里没跟着改，一直是红的）
            check(keys[-1].startswith("v3|"), f"缓存键是当前版本 v3（{keys[-1][:24]}…）")
            check("|max|" in keys[-1], "缓存键里带了思考档位")

        # ---- 场景 5：两类分析必须共享整份转写稿作为前缀（省钱的关键） ----
        #
        # 这是本次改动里最值钱的一条断言。DeepSeek 的缓存只认前缀，
        # 命中价是未命中的 1/50，所以真正决定成本的不是"发了什么参数"，
        # 而是"两次请求从第 0 个 token 起有多少是逐字节相同的"。
        # 只看代码很容易自欺（"我把任务挪到最后了呀"），所以这里让假服务
        # 实测两次请求的最长公共前缀，再和整份转写稿的长度对比。
        print("\n== 场景 5：章节与术语表共享整份转写稿前缀 ==")
        set_thinking(db, "auto")
        n_before = len(mock_requests(mock_log))
        code, out, err = run_once(data, video_id, "chapters")
        check(code == 0, f"章节生成成功（exit={code}）")
        code, out, err = run_once(data, video_id, "glossary")
        check(code == 0, f"术语表生成成功（exit={code}）")

        # 假服务算出来的前缀重合度（每行一次请求）
        lcps = []
        syss = []
        with open(mock_log, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                m = re.search(r"prefix_common=(\d+) prev_len=(\d+) cur_len=(\d+)", line)
                if m:
                    lcps.append(tuple(int(x) for x in m.groups()))
        check(len(lcps) >= 1, f"假服务算出了前缀重合度（{len(lcps)} 次）")

        # 精确重建"程序应当发出的那份数据"，用来对比
        doc = "课程转写稿（共 12 段）：\n\n" + "".join(
            f"[{i * 15 // 60:02d}:{i * 15 % 60:02d}] {t}\n"
            for i, t in enumerate(TRANSCRIPT_LINES)
        )
        if lcps:
            common, prev_len, cur_len = lcps[-1]
            check(
                common >= len(doc),
                f"两次请求共享了整份转写稿前缀（实测 {common} ≥ 文档 {len(doc)}）",
            )
            check(
                common >= prev_len * 0.5,
                f"共享部分占上一次提示词的 {common}/{prev_len}（应超过一半）",
            )
        else:
            check(False, "没拿到前缀重合度")
        reqs = mock_requests(mock_log)
        check(len(reqs) >= n_before + 2, "章节与术语表各发了一次请求")
        if len(reqs) >= n_before + 2:
            check(reqs[-2]["model"] == reqs[-1]["model"], "两次请求用同一个模型（缓存按模型分桶）")

        # ---- 场景 6：多轮对话必须逐字重放历史（否则每轮都全价重读资料） ----
        #
        # 这是对话侧的核心命题：第 2 轮请求的前缀，应当把第 1 轮**整条**都盖住
        # （第 1 轮以"本轮提问"结尾，第 2 轮把它原样重放进历史）。
        # 老写法做不到：上一轮发出的用户消息里混了"其它录音摘要"，
        # 而历史里存的是纯问题，重放时那条消息就不一样了 → 前缀从那里断开。
        print("\n== 场景 6：多轮对话的历史被逐字重放 ==")
        n_before = len(mock_requests(mock_log))
        code, out, err = run_chat_once(data, video_id, "这节课讲了什么？")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"第 1 轮提问成功（exit={code}）")
        # 对话路径以前只记账不显示：成本行必须真的出现在输出里
        check("前缀缓存命中率" in out, "对话路径也给出了成本/命中率行")
        check("本次调用：输入" in err, "对话路径也逐次打印了命中率")
        code, out, err = run_chat_once(data, video_id, "再详细说说第三条定律。")
        check(code == 0, f"第 2 轮提问成功（exit={code}）")

        with open(mock_log, "r", encoding="utf-8", errors="replace") as f:
            chat_lcps = [
                tuple(int(x) for x in re.search(
                    r"prefix_common=(\d+) prev_len=(\d+) cur_len=(\d+)", line).groups())
                for line in f
                if "prefix_common=" in line
            ]
        total_reqs = len(mock_requests(mock_log))
        check(total_reqs >= n_before + 2, f"对话发出了两次请求（共 {total_reqs}）")
        check(len(chat_lcps) >= 1, "拿到了对话的前缀重合度")
        if chat_lcps:
            common, prev_len, cur_len = chat_lcps[-1]
            check(
                common >= prev_len * 0.95,
                f"第 2 轮把第 1 轮整条前缀都盖住了（{common}/{prev_len}，应当≈100%）",
            )
            check(cur_len > prev_len, "第 2 轮确实带着历史（比第 1 轮更长）")

        # ---- 场景 7：带图片的多轮，前缀仍必须逐字对齐 ----
        #
        # 这是老写法真正会翻车的地方：图片原先拼在"提问那条消息"里，
        # 而历史里只存纯文本提问 → 第 2 轮重放那条消息时内容变了，
        # 前缀从那里断开，于是每一轮都按未命中价重读整份资料。
        print("\n== 场景 7：带图片的多轮对话前缀仍逐字对齐 ==")
        seed_chat_with_image(data, video_id)
        n_before = len(mock_requests(mock_log))
        code, out, err = run_chat_once(data, video_id, "黑板上写了什么？")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"带图第 1 轮成功（exit={code}）")
        code, out, err = run_chat_once(data, video_id, "那个公式怎么读？")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"带图第 2 轮成功（exit={code}）")

        with open(mock_log, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        img_lines = [ln for ln in lines if "image_msgs=" in ln][-2:]
        check(
            len(img_lines) == 2 and "image_msgs=1" in img_lines[0],
            "第 1 轮带上了图片",
        )
        check(
            "img_at=" in img_lines[0] and "image_msgs=0" in img_lines[1],
            "第 2 轮**不再重复发送**图片（策略：只发当轮）",
        )
        # 图片必须是最后一条消息（放在前面会让第 2 轮的前缀在那个位置断掉）
        first = img_lines[0] if img_lines else ""
        m_struct = re.search(r"n_msgs=(\d+) image_msgs=(\d+) img_at=(-?\d+) image_chars=(\d+)", first)
        if m_struct:
            n_msgs, n_img, img_at, img_chars_first = (int(m_struct.group(i)) for i in (1, 2, 3, 4))
            check(n_img == 1 and img_at == n_msgs - 1, f"图片是最后一条消息（img_at={img_at}, n={n_msgs}）")
            check(img_chars_first > 100_000, f"测试用的图片足够大（{img_chars_first} 字符）")
        else:
            check(False, "没拿到第 1 轮的消息结构")

        lcp2 = [
            tuple(int(x) for x in re.search(
                r"prefix_common=(\d+) prev_len=(\d+) cur_len=(\d+) image_chars=(\d+)", ln).groups())
            for ln in lines if "prefix_common=" in ln and "image_chars=" in ln
        ]
        check(len(lcp2) >= 1, "拿到了带图片的前缀重合度")
        if lcp2 and m_struct:
            common, prev_len, _cur, _img2 = lcp2[-1]
            lost = prev_len - common
            # "只发当轮"的正确形状：**只有图片那一段**没被共享，其余全共享。
            check(
                lost >= img_chars_first,
                f"第 2 轮确实没再带上图片（未共享 {lost} ≥ 图片 {img_chars_first}）",
            )
            check(
                lost <= img_chars_first + 400,
                f"除图片外没丢别的前缀（未共享 {lost}，图片本身 {img_chars_first}）",
            )

        # ---- 场景 8：模型输出被截断时必须能救回来（2026-09 真机故障回归） ----
        #
        # 故障现场：精讲/术语表报"模型没有返回可解析的 JSON"，
        # 而原始输出是**中途断掉的嵌套 JSON**（`{ [ { [ {` 形状，缺所有闭括号）。
        # 两个原因：分析路径用了没有修补步骤的解析器；而修补函数本身
        # 补括号的顺序也是错的（先补完所有 ] 再补所有 }，交错嵌套下必错）。
        # 假服务现在对"精讲"就返回这种截断输出，这里断言它必须被救回来。
        print("\n== 场景 8：截断的嵌套 JSON 必须被修补（真机故障回归） ==")
        n_before = len(mock_requests(mock_log))
        code, out, err = run_once(data, video_id, "structure")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"精讲生成成功（截断输被修补，exit={code}）")
        # 2026-10-15 起精讲是讲义格式（sections → blocks → items，比原来的 flows → steps 更深）
        check('"sections"' in out, "救回来了讲义的 sections")
        check("加洛林帝国的行政控制流程" in out, "内容正确（标题对上了）")
        check("将帝国划分为伯爵领" in out, "内容正确（步骤文本对上了）")
        check("伯爵代表国王管理地方" in out, "断在字符串中间的那一句也救回来了")
        check(len(mock_requests(mock_log)) > n_before, "确实发出了一次请求")

        # ---- 场景 9：救不回来的时候，必须留下可诊断的现场 ----
        #
        # 这次故障最耗时间的不是修，而是**判断到底怎么了**：输出被截断？
        # 模型加了前言？编码问题？只看错误信息里那 400 字永远判断不了。
        # 所以解析失败时会把模型原文整段落盘，并把路径写进错误信息。
        print("\n== 场景 9：解析失败时把模型原文落盘（诊断可用） ==")
        bad_vid = video_id + "-bad"
        seed_bad_video(db, bad_vid, base_url)
        code, out, err = run_once(data, bad_vid, "chapters")
        check(code != 0, f"垃圾输出应当失败（exit={code}）")
        check("完整原文已存到" in err, "错误信息里给出了原文落盘路径")
        check("原始输出共" in err and "结尾" in err, "错误信息里带了长度与结尾片段")
        m = re.search(r"完整原文已存到 (.+?)(?:（|$)", err.strip())
        dumped = m.group(1).strip() if m else ""
        check(bool(dumped) and os.path.isfile(dumped), f"落盘文件真的存在（{dumped}）")
        if dumped and os.path.isfile(dumped):
            content = open(dumped, "r", encoding="utf-8", errors="replace").read()
            check("MAGIC" not in content or "这不是 JSON" in content, "落盘的是模型原文")
            check("散文" in content, "原文内容完整（不是被截断的片段）")

        # ---- 场景 10：多阶段调用（摘要分块）的重试计数不能跨阶段累加 ----
        #
        # 真机日志里出现过"6 次调用（其中重试 10 次）"—— 荒唐数字。
        # 原因是 attempts 在整个 kind 内累加，而摘要一次生成会走 N+1 个阶段，
        # 每个阶段都把自己当时的累计值记了一遍。这条用例专门盯它：
        # 摘要必须走 ≥3 个阶段（多分块），且重试数必须是 0。
        print("\n== 场景 10：多阶段调用的重试计数不跨阶段累加 ==")
        long_vid = video_id + "-long"
        seed_long_video(db, long_vid, base_url)
        code, out, err = run_once(data, long_vid, "summary")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"长稿摘要生成成功（exit={code}）")
        stages = len(re.findall(r"摘要：第 \d+ 次调用模型", err))
        check(stages >= 2, f"确实走了多个阶段（{stages} 次）")
        m_calls = re.search(r"累计 (\d+) 次模型调用（其中重试 (\d+) 次）", err)
        check(m_calls is not None, "长稿摘要也给出了成本行")
        if m_calls:
            n_calls, n_retry = int(m_calls.group(1)), int(m_calls.group(2))
            check(n_retry == 0, f"一次没重试就该是 0（实际 {n_retry}）—— 跨阶段累加会让它变成 {stages - 1}")
        # 摘要的分块/合并输入天生互不相同 → 不该被算进"可共享"的命中率
        check(
            "可共享的调用命中率" not in err,
            "摘要全是分块类调用时不该报「可共享的命中率」（没有这种样本）",
        )

        # ---- 场景 10b：一般长度的课，摘要整节一次出（2026-10-15 省钱改动） ----
        #
        # 原来一律按 6000 字分块：一节 35 分钟的课要 5 次调用、分块调用还吃不到前缀缓存。
        # 现在 ≤ 6 万字整节一次调用（与精讲同一个前缀），老师强调也在这一次里出。
        print("\n== 场景 10b：一般长度的课摘要整节一次出 ==")
        mid_vid = video_id + "-mid"
        seed_long_video(db, mid_vid, base_url, n=240)
        n_before = len(mock_requests(mock_log))
        code, out, err = run_once(data, mid_vid, "summary")
        if code != 0:
            print("   stderr:", " | ".join(err.strip().splitlines()[-3:]))
        check(code == 0, f"摘要生成成功（exit={code}）")
        stages = len(re.findall(r"摘要：第 \d+ 次调用模型", err))
        check(stages == 1, f"只调了 1 次模型（实际 {stages} 次；分块会是 4 次以上）")
        check(len(mock_requests(mock_log)) - n_before == 1, "假服务确实只收到 1 个请求")
        check("整节课一次出的摘要" in out, "走的是整节摘要（不是分块合并）")
        check('"emphasis"' in out and "老师强调过的内容" in out, "老师强调也在这一次里给出了")
    finally:
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except Exception:
            srv.kill()
        log.close()

    print()
    if FAILURES:
        print(f"FAILED（{len(FAILURES)} 项）：")
        for f in FAILURES:
            print(f"  - {f}")
        return 1
    print("全部通过：思考档位真的决定了发往 API 的参数，且成本/命中率被如实记账。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
