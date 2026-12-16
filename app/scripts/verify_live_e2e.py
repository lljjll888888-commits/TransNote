"""验收测试：完整走一遍"上课"流程（含暂停/继续）——**不出声**。

覆盖 P6-a 的全部要求：
  录音 + 实时字幕并行 → 暂停（字幕应停）→ 继续 → 结束 → 精校稿落库

音频从哪来？
-----------
用 worker 的 **test_source** 入口：把音频文件按真实速度灌进录音队列，
走的是与真麦克风完全同一条路径（队列 → 写 WAV + 喂实时字幕子进程）。

为什么不放扬声器让麦克风收（这是踩过的坑）：
  * 系统音量≈0 时麦克风只录到底噪 → 字幕全空，会误判成程序坏了
    （实测就是这么浪费了一轮：录到的峰值只有 300/32767）
  * 会**打扰正在用电脑的人**（放了好几遍意大利语音频）
  * 结论受物理环境/音量影响，不可复现
test_source 只在测试协议里存在，正式界面的请求里永远没有这个字段。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_live_e2e.py
"""
import json
import os
import subprocess
import sys
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
OUT = os.path.join(DATA, "work", "_livee2e")
SRC = os.path.join(DATA, "media", os.environ.get("TRANSNOTE_TEST_VIDEO", "demo"), "audio.mp4")


def main():
    os.makedirs(OUT, exist_ok=True)
    wav = os.path.join(OUT, "class.wav")
    if not os.path.isfile(SRC):
        print(f"[失败] 测试音频不存在：{SRC}")
        return 2

    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": os.path.join(DATA, "models"),
        "TN_MODELS_DIR": os.path.join(DATA, "models"),
    })

    p = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
    )
    logs = []
    threading.Thread(
        target=lambda: [logs.append(l.rstrip()) for l in p.stderr], daemon=True
    ).start()

    live = []
    partials = []
    results = {}
    lock = threading.Lock()

    def reader():
        for line in p.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                m = json.loads(line)
            except Exception:
                continue
            t = m.get("type")
            if t == "live_segment":
                m["_t"] = time.time()  # 到达墙钟：用来量"感知延迟"
                with lock:
                    live.append(m)
            elif t == "live_partial":
                m["_t"] = time.time()
                with lock:
                    partials.append(m)
            elif t in ("ready", "record_started", "record_paused", "record_resumed",
                       "record_stopped", "error"):
                with lock:
                    results[t] = m

    threading.Thread(target=reader, daemon=True).start()

    def send(o):
        p.stdin.write(json.dumps(o) + "\n")
        p.stdin.flush()

    def wait(kind, timeout=90):
        end = time.time() + timeout
        while time.time() < end:
            with lock:
                if kind in results:
                    return results[kind]
            if p.poll() is not None:
                return {"type": "__exited__"}
            time.sleep(0.2)
        return {"type": "__timeout__"}

    def count():
        with lock:
            return len(live)

    def wait_quiet(seconds=5.0, limit=45.0):
        """等实时稿"追平"：连续 seconds 秒没有新片段就算追平。

        实时稿天生滞后（模型加载 + 每轮推理都要时间），不等它就会把
        "停顿时才吐出来的上一段音频"误判成"暂停期间产生的字幕"。
        """
        t_end = time.time() + limit
        last, quiet_since = -1, time.time()
        while time.time() < t_end:
            n = count()
            if n != last:
                last, quiet_since = n, time.time()
            elif time.time() - quiet_since >= seconds:
                return n
            time.sleep(0.5)
        return last

    def wait_more(than, limit=45.0):
        t_end = time.time() + limit
        while time.time() < t_end:
            if count() > than:
                return count()
            time.sleep(0.5)
        return count()

    fails = []
    file_dur_for_check = 0.0
    try:
        if wait("ready", 60).get("type") != "ready":
            print("[失败] worker 未就绪")
            return 1

        print("=== ① 开始录音（测试音源=音频文件，全程不出声）===")
        send({
            "id": "1", "cmd": "record_start", "path": wav, "channels": 1, "live": True,
            "test_source": {"path": SRC, "offset_sec": 0, "seconds": 120},
        })
        r = wait("record_started")
        if r.get("type") != "record_started":
            print("[失败] record_start:", r)
            return 1
        t_start = time.time()
        print(f"    已开始，实时字幕={'开' if r.get('live') else '关'}，音源={r.get('device')}")

        # 第一段：应该能出字幕（证明"录音 → 实时字幕"这条链路是通的）
        n1 = wait_more(0, limit=30)
        print(f"    第 1 段：实时字幕片段数 = {n1}")
        if n1 == 0:
            fails.append("录音 30 秒内没有任何实时字幕（录音→实时字幕链路不通）")

        print("=== ② 暂停（音频仍在灌，但不应再产生字幕）===")
        send({"id": "2", "cmd": "record_pause"})
        t_pause = time.time()
        if wait("record_paused").get("type") != "record_paused":
            fails.append("暂停失败")
        drained = wait_quiet(seconds=15.0, limit=75)
        print(f"    暂停后实时稿追平于 {drained} 段，再观察 6 秒…")
        time.sleep(6)
        during = count()
        print(f"    暂停期间实时字幕片段数 = {during}（应与追平值一致）")
        if during != drained:
            fails.append(f"暂停期间仍新增了 {during - drained} 条字幕（暂停没生效）")

        print("=== ③ 继续 ===")
        send({"id": "3", "cmd": "record_resume"})
        t_resume = time.time()
        if wait("record_resumed").get("type") != "record_resumed":
            fails.append("继续失败")
        n3 = wait_more(during, limit=45)
        print(f"    继续后实时字幕片段数 = {n3}（应大于 {during}）")
        if n3 <= during:
            fails.append("继续后没有新的实时字幕")

        print("=== ④ 结束录音 ===")
        send({"id": "4", "cmd": "record_stop"})
        t_stop = time.time()
        st = wait("record_stopped")
        if st.get("type") != "record_stopped":
            fails.append(f"结束录音失败：{st}")
            print("    ", st)
            st = {}
        else:
            print(f"    报告时长={st.get('duration_sec')}s  暂停={st.get('paused_sec')}s")

        # 文件校验
        if os.path.isfile(wav):
            with wave.open(wav, "rb") as w:
                file_dur = w.getnframes() / w.getframerate()
            file_dur_for_check = file_dur
            total_wall = t_stop - t_start
            # 「暂停有没有被录进去」用**墙上时间**判：录到的时长必须明显短于
            # 总墙上时间，且短出来的部分至少覆盖那次暂停。
            # （不再用"文件应≈非暂停墙上时间"当判据：测试音源是 Python 线程按
            #  真实速度喂的，模型加载那几秒它会被 CPU 抢走，喂进来的音频天然
            #  比墙上时间少一点 —— 那是测试环境的事，不是录音逻辑的事。）
            fed = None
            for l in logs:
                if "测试音源" in l and "已送" in l and "s）" in l:
                    try:
                        fed = float(l.split("已送")[1].split("s")[0].strip())
                    except Exception:  # noqa: BLE001
                        pass
            print(
                f"    文件时长={file_dur:.1f}s  总墙上={total_wall:.1f}s  "
                f"暂停={st.get('paused_sec')}s  音源已送={fed if fed is not None else '?'}s"
            )
            if file_dur > total_wall - 0.8 * float(st.get("paused_sec") or 0):
                fails.append(
                    f"文件时长 {file_dur:.1f}s 接近/超过总墙上时间减去暂停，暂停可能被录进去了"
                )
            if fed is not None and abs(file_dur - fed) > 0.8:
                fails.append(
                    f"文件时长 {file_dur:.1f}s 与音源送出的 {fed:.1f}s 不一致（写了不该写的帧？）"
                )
            if abs(file_dur - float(st.get("duration_sec") or 0)) > 0.6:
                fails.append("报告时长与文件实际时长不一致")
        else:
            fails.append("录音文件不存在")

        send({"id": "x", "cmd": "shutdown"})
        time.sleep(1)
    finally:
        if p.poll() is None:
            p.kill()

    print()
    print("=== 实时字幕全文 ===")
    with lock:
        snapshot = list(live)
        snap_partial = list(partials)
    for s in snapshot:
        lag = (s["_t"] - t_start) - s["start_ms"] / 1000
        print(f"    [{s['start_ms']/1000:6.1f}s] (确认滞后 {lag:4.1f}s) {s['text']}")

    # 感知延迟：从"这句话说完"到"界面上出现字"的时间。
    # 未定稿那行是用户实际先看到的，所以两个都量。
    def latency(m):
        return (m["_t"] - t_start) - (m.get("start_ms") or 0) / 1000

    seg_lat = sorted(latency(s) for s in snapshot)
    par_lat = sorted(latency(p) for p in snap_partial if (p.get("text") or "").strip())
    if seg_lat:
        print(f"    确认字幕滞后：中位 {seg_lat[len(seg_lat)//2]:.1f}s（最快 {seg_lat[0]:.1f}s）")
    if par_lat:
        print(f"    未定稿（先看到的字）滞后：中位 {par_lat[len(par_lat)//2]:.1f}s（最快 {par_lat[0]:.1f}s）")

    joined = " ".join(s["text"] for s in snapshot)
    ts = [s["start_ms"] for s in snapshot]
    if ts != sorted(ts):
        fails.append("实时字幕时间戳不是单调递增")
    # 实时稿不能跑到录音时长之外（否则说明"没被录进去的音频"也进了实时稿）
    if ts and file_dur_for_check and ts[-1] > (file_dur_for_check + 3.0) * 1000:
        fails.append(
            f"实时稿最后时间戳 {ts[-1]/1000:.1f}s 超出录音时长 {file_dur_for_check:.1f}s"
        )
    if len(joined) < 20:
        fails.append(f"实时稿总字符数只有 {len(joined)}，基本没转出东西")

    if fails:
        print()
        print("=== worker 关键日志 ===")
        for l in logs:
            if any(k in l for k in ("[test", "[live", "实时字幕", "[stop", "录音结束",
                                    "Traceback", "Fatal", "错误", "失败")):
                print("   ", l)

    print()
    print("=" * 62)
    if fails:
        print("有失败项：")
        for f in fails:
            print("  - " + f)
        return 1
    print("通过 ✅ 上课流程（含暂停/继续）端到端可用（静音测试）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
