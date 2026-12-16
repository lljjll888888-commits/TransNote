# -*- coding: utf-8 -*-
"""验证「语言课：主语言 + 第二语言」真的在跟着老师换语言（英语课场景）。

为什么必须造音频、真跑一遍：
  用户的原话是"如果是一节课是英语课呢？老师肯定会说英语和第二个语言给学生讲课"。
  这条需求最容易做成"设置项加了一个下拉框、实际什么都没变"——
  本机没有"英语课夹杂中文"的现成素材，所以用系统 TTS（Zira 英语 / Huihui 中文）
  造一段**中英交替**的课堂音频，再让 **真实的 asr_worker / live_transcribe** 去转写：

  对照组（language2=none，等于没配第二语言）vs 实验组（language2=zh）
  比的是：中文那一段到底有没有被当成中文转写出来。

  分界时间是**算出来的**（先分别量两个 wav 的时长再拼接），
  所以断言能精确到"第 36 秒以后那一段"，不是含糊地看整体。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_bilingual_asr.py            # 只测批量（录音/文件）
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_bilingual_asr.py --live      # 连实时字幕一起测
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
LIVE = os.path.join(ROOT, "runtime", "live_transcribe.py")
MODELS = os.path.join(ROOT, "data", "models")
PS1 = os.path.join(ROOT, "scripts", "make_bilingual_test_audio.ps1")

CJK = re.compile(r"[\u4e00-\u9fff]")
FAILURES = []


def check(cond, what):
    print(f"  {'OK  ' if cond else 'FAIL'} {what}")
    if not cond:
        FAILURES.append(what)


def wav_info(path):
    with wave.open(path, "rb") as f:
        return f.getnframes() / f.getframerate(), f.getframerate(), f.getnchannels(), f.getsampwidth()


def make_audio(outdir):
    en, zh = os.path.join(outdir, "en.wav"), os.path.join(outdir, "zh.wav")
    if not (os.path.exists(en) and os.path.exists(zh)):
        print("用系统 TTS 生成中英课堂音频…")
        subprocess.run(
            ["powershell", "-ExecutionPolicy", "Bypass", "-File", PS1, "-OutDir", outdir, "-Seconds", "50"],
            check=True,
        )
    en_s = wav_info(en)
    zh_s = wav_info(zh)
    assert en_s[1:] == zh_s[1:], f"两段音频格式必须一致：{en_s[1:]} vs {zh_s[1:]}"
    mixed = os.path.join(outdir, "mixed.wav")
    with wave.open(en, "rb") as a, wave.open(zh, "rb") as b, wave.open(mixed, "wb") as o:
        o.setnchannels(a.getnchannels())
        o.setsampwidth(a.getsampwidth())
        o.setframerate(a.getframerate())
        o.writeframes(a.readframes(a.getnframes()))
        o.writeframes(b.readframes(b.getnframes()))
    return mixed, en_s[0], zh_s[0]


def run_worker_jobs(mixed, boundary, jobs, timeout=1800):
    """一个 worker 进程里依次跑多个转写任务（模型只加载一次）"""
    env = dict(os.environ)
    env.update(
        {
            "TN_LIVE_MODELS_DIR": MODELS,
            "TN_MODELS_DIR": MODELS,
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    p = subprocess.Popen(
        [PY, WORKER],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        cwd=os.path.join(ROOT, "runtime"),
    )
    results = {}
    logs = []
    try:
        # 等 ready
        while True:
            line = p.stdout.readline()
            if not line:
                raise RuntimeError("worker 提前退出")
            if line.strip().startswith("{") and json.loads(line).get("type") == "ready":
                break
        for job in jobs:
            ident = job["id"]
            segs = []
            done = None
            p.stdin.write(json.dumps(job, ensure_ascii=False) + "\n")
            p.stdin.flush()
            t0 = time.time()
            while time.time() - t0 < timeout:
                line = p.stdout.readline()
                if not line:
                    raise RuntimeError("worker 提前退出")
                line = line.strip()
                if not line.startswith("{"):
                    continue
                m = json.loads(line)
                if m.get("id") != ident:
                    continue
                if m.get("type") == "segment":
                    segs.append(m)
                elif m.get("type") == "done":
                    done = m
                    break
                elif m.get("type") == "error":
                    done = m
                    break
            results[ident] = (segs, done)
    finally:
        try:
            p.stdin.write(json.dumps({"cmd": "shutdown"}) + "\n")
            p.stdin.flush()
        except Exception:  # noqa: BLE001
            pass
        try:
            p.wait(timeout=60)
        except Exception:  # noqa: BLE001
            p.kill()
        logs = (p.stderr.read() or "").splitlines()
    return results, logs


def summarize(segs, boundary):
    head = [s for s in segs if s["start_ms"] < boundary * 1000]
    tail = [s for s in segs if s["start_ms"] >= boundary * 1000]
    def cjk(items):
        return sum(len(CJK.findall(s["text"])) for s in items)
    def latin(items):
        return sum(len(re.findall(r"[A-Za-z]{2,}", s["text"])) for s in items)
    return head, tail, cjk(head), latin(head), cjk(tail), latin(tail)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", action="store_true", help="连实时字幕那条路径一起测")
    ap.add_argument("--skip-batch", action="store_true", help="跳过批量部分（只测实时，省时间）")
    ap.add_argument(
        "--pace",
        choices=("real", "burst", "tiny", "both"),
        default="real",
        help="实时路径喂音频的方式：real=按真实速度（默认，最接近上课）；"
        "burst=一口气塞满（复现'机器跟不上、缓冲积压'）；"
        "tiny=塞满且把缓冲压到 8 秒（强制触发'缓冲滑过未提交部分'的重新对齐）；"
        "both=real+burst",
    )
    args = ap.parse_args()

    tmp = tempfile.mkdtemp(prefix="tn-bilingual-")
    mixed, en_sec, zh_sec = make_audio(tmp)
    boundary = en_sec
    print(f"\n测试音频：英语 {en_sec:.1f}s + 中文 {zh_sec:.1f}s = {en_sec + zh_sec:.1f}s")
    print(f"中英分界：第 {boundary:.1f} 秒\n")

    if not args.skip_batch:
        verify_batch(mixed, boundary, en_sec, zh_sec)
    if args.live:
        paces = ("real", "burst") if args.pace == "both" else (args.pace,)
        for pc in paces:
            verify_live(mixed, en_sec + zh_sec, pace=pc)
    print("\n" + "=" * 70)
    if FAILURES:
        print(f"{len(FAILURES)} 项失败：")
        for f in FAILURES:
            print("  - " + f)
        return 1
    print("全部通过。")
    return 0


def verify_batch(mixed, boundary, en_sec, zh_sec):
    jobs = [
        {"cmd": "transcribe", "id": "A", "audio": mixed, "model": "turbo",
         "language": "auto", "language2": "none", "model_dir": MODELS},
        {"cmd": "transcribe", "id": "B", "audio": mixed, "model": "turbo",
         "language": "en", "language2": "none", "model_dir": MODELS},
        {"cmd": "transcribe", "id": "C", "audio": mixed, "model": "turbo",
         "language": "en", "language2": "zh", "model_dir": MODELS},
    ]
    print("跑真实 worker：")
    print("  A = language=auto（**加第二语言之前**的老行为：每个窗口自己猜）")
    print("  B = language=en 钉死英语（设置了「课程语言」、没设第二语言）")
    print("  C = language=en + language2=zh（本次要验的双语模式）")
    t0 = time.time()
    results, logs = run_worker_jobs(mixed, boundary, jobs)
    print(f"跑完，用时 {time.time() - t0:.0f}s\n")

    print("=" * 70)
    print("【批量转写（录音 / 文件分析走的就是这条）】")
    stats = {}
    for ident, label in (
        ("A", "A 自动猜（旧行为）"),
        ("B", "B 钉死英语"),
        ("C", "C 英语 + 第二语言中文"),
    ):
        segs, done = results.get(ident, ([], None))
        if done is None or done.get("type") != "done":
            check(False, f"{label} 正常返回 done（实际 {done}）")
            continue
        h, tl, hc, hl, tc, tlc = summarize(segs, boundary)
        stats[ident] = (hc, hl, tc, tlc, len(segs))
        print(f"\n{label}：共 {len(segs)} 段")
        print(f"    英语那半段（0~{boundary:.0f}s）：{len(h)} 段，汉字 {hc}、英文词 {hl}")
        print(f"    中文那半段（{boundary:.0f}s 之后）：{len(tl)} 段，汉字 {tc}、英文词 {tlc}")
        for s in tl[:2]:
            print(f"      · [{s['start_ms']/1000:5.1f}s] {s['text'][:58]}")
        check(len(segs) > 0, f"{label} 有转写结果")

    print("\n【结论性断言】")
    if "C" in stats:
        chc, chl, ctc, ctl, _ = stats["C"]
        check(chl >= 20, f"C 把英语那半段转成了英文（英文词 {chl}）")
        check(ctc >= 8, f"C 把中文那半段转成了汉字（{ctc} 个汉字）")
    # 机制断言：**每个 45 秒段落只决定一次语言**（这是设计，也是它的边界）
    chunk_lines = [l for l in logs if "[双语]" in l]
    expect_chunks = int((en_sec + zh_sec) // 45) + 1
    check(
        len(chunk_lines) == expect_chunks,
        f"双语判定是**按 45 秒段落**做的：{len(chunk_lines)} 次 ≈ 音频 {en_sec + zh_sec:.0f}s 的 {expect_chunks} 段",
    )
    check(any("→ zh" in l for l in chunk_lines), "中文那一段被判成 zh（受限判定只在 {英语,中文} 里挑）")
    for l in chunk_lines:
        print(f"    | {l.strip()[:110]}")


def verify_live(mixed, total_sec, pace="real"):
    """实时字幕那条路径（独立子进程：吃 16k 单声道 PCM，吐 JSON 行）

    ⚠️ `pace` 必须默认按**真实速度**喂（0.2 秒音频 / 0.2 秒墙钟）。
    第一版图快、把 73 秒音频 7 秒就灌完，结果测出来"字幕卡死"——
    其实是**测试方式不真实**：实时路径只在"缓冲又长了 ≥1 秒"时才跑一轮，
    灌完就不再涨，于是它把没看过的音频搁在那儿不动了。
    按真实速度喂才是上课时的样子。（`pace="burst"` 用来复现"机器跟不上"的那种卡死，
    专门验证新加的重新对齐能不能救回来。）
    """
    print("\n" + "=" * 70)
    print(f"【实时字幕（上课时屏幕上滚的那条）· 喂音频速度：{pace}】")
    import threading

    import numpy as np

    with wave.open(mixed, "rb") as f:
        rate = f.getframerate()
        pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(np.float32)
    idx = np.linspace(0, len(pcm) - 1, int(len(pcm) * 16000 / rate))
    pcm16 = np.interp(idx, np.arange(len(pcm)), pcm).astype(np.int16).tobytes()

    env = dict(os.environ)
    env.update({
        "TN_LIVE_MODELS_DIR": MODELS,
        "TN_LIVE_LANG": "en",
        "TN_LIVE_LANG2": "zh",
        "TN_LIVE_RATE": "16000",
        "TN_LIVE_CHANNELS": "1",
        "TN_LIVE_MODEL": os.environ.get("TN_LIVE_MODEL", "base"),
        "PYTHONUTF8": "1",
    })
    if pace == "tiny":
        # 缓冲压到 8 秒：喂得比推理快时，缓冲会立刻滑过"还没看过的音频"，
        # 强制走「落后太多 → 重新对齐」那条分支
        env["TN_LIVE_BUFFER"] = "8"
    p = subprocess.Popen(
        [PY, LIVE], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env, cwd=os.path.join(ROOT, "runtime"),
    )
    segs = []
    state = {"ready": False, "err": ""}

    def pump():
        # ⚠️ 注意：这里改的是 state 字典里的值，**不能**直接给外层变量赋值
        # （Python 闭包里赋值会变成局部变量 —— 第一版就栽在这，ready 永远是 False）
        while True:
            line = p.stdout.readline()
            if not line:
                return
            try:
                m = json.loads(line.decode("utf-8", "replace"))
            except Exception:  # noqa: BLE001
                continue
            t = m.get("type")
            if t == "live_ready":
                state["ready"] = True
            elif t == "live_segment":
                segs.append(m)
            elif t == "live_error":
                state["err"] = m.get("message") or ""

    th = threading.Thread(target=pump, daemon=True)
    th.start()
    t0 = time.time()
    while not state["ready"] and time.time() - t0 < 90:
        time.sleep(0.2)
    check(state["ready"], f"实时字幕进程就绪（{time.time() - t0:.0f}s）")
    if state["err"]:
        print("    实时错误：", state["err"])

    step = 3200 * 2  # 0.2s @16k mono int16
    gap = 0.2 if pace == "real" else 0.02
    tf = time.time()
    for i in range(0, len(pcm16), step):
        try:
            p.stdin.write(pcm16[i : i + step])
            p.stdin.flush()
        except Exception:  # noqa: BLE001
            break
        time.sleep(gap)
    print(f"  喂完 {total_sec:.0f}s 音频，用时 {time.time() - tf:.0f}s（{'真实速度' if pace == 'real' else '塞满缓冲'}）")
    # 喂完要等它把窗口跑完（base 在本机约 2.6s/窗口）
    deadline = time.time() + (240 if pace == "real" else 180)
    while time.time() < deadline:
        got = max((s.get("end_ms", 0) for s in segs), default=0) / 1000.0
        if got >= total_sec * 0.85:
            break
        time.sleep(1.0)
    try:
        p.stdin.close()
    except Exception:  # noqa: BLE001
        pass
    th.join(timeout=30)
    try:
        p.wait(timeout=30)
    except Exception:  # noqa: BLE001
        p.kill()
    err = (p.stderr.read() or b"").decode("utf-8", "replace")

    all_text = " ".join(s.get("text", "") for s in segs)
    cjk = len(CJK.findall(all_text))
    covered = max((s.get("end_ms", 0) for s in segs), default=0) / 1000.0
    print(f"  实时字幕出稿 {len(segs)} 段，覆盖到 {covered:.0f}s / 共 {total_sec:.0f}s，其中汉字 {cjk} 个")
    for s in segs[:10]:
        print(f"    · [{s.get('start_ms',0)/1000:5.1f}s] {s.get('text','')[:56]}")
    check(len(segs) >= 3, f"实时字幕出了稿（{len(segs)} 段）")
    check(cjk >= 4, f"实时字幕里出现中文（{cjk} 个汉字）——第二语言在实时路径也生效")
    if pace == "real":
        check(covered >= total_sec * 0.6, f"覆盖到音频六成以上（{covered:.0f}s / {total_sec:.0f}s）")
    elif pace == "burst":
        # 塞满缓冲 = 模拟"机器跟不上、积压了一堆音频"：
        # 修之前它**永久卡死**（实测只出到 27 秒就再也不出字），现在要求它把积压跑完
        check(covered >= total_sec * 0.6, f"积压后仍把音频跑到七成（{covered:.0f}s）")
    else:  # tiny：强制触发"缓冲滑过未提交部分"的重新对齐
        check(covered > 0, f"缓冲被挤爆时仍能出稿（覆盖 {covered:.0f}s）")
        check("落后太多" in err, "日志里说明了「落后太多、已重新对齐」")
    for l in err.splitlines():
        if any(k in l for k in ("语言", "→", "异常", "失败", "错误", "落后", "切到")):
            print(f"    | {l.strip()[:130]}")


if __name__ == "__main__":
    sys.exit(main())
