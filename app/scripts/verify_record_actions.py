"""验证录音的 开始/暂停/继续/结束/取消 五个动作（直接走 worker 协议）。

重点验证两个容易出错的地方：
  1. **暂停期间不得写入音频** —— 最终文件时长应约等于「录音中」的时间，
     而不是墙钟时间（暂停 3 秒，文件不该长 3 秒）。
  2. **暂停 → 继续只有一份文件**，不拆分、不丢已录内容。
另外验证取消录音会把文件删掉。

用法：
  set TRANSNOTE_DATA_DIR=<项目>\app\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_record_actions.py
"""
import json
import os
import subprocess
import sys
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
MODELS = os.path.join(DATA, "models")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")
OUTDIR = os.path.join(DATA, "work", "_rectest")


def send(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def wait_for(proc, kinds, timeout=30):
    """读协议消息直到出现 kinds 里的类型。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        line = proc.stdout.readline()
        if not line:
            return None
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            msg = json.loads(line)
        except Exception:
            continue
        if msg.get("type") in kinds:
            return msg
    return None


def cmd(proc, name, job, kinds, **extra):
    payload = {"id": job, "cmd": name}
    payload.update(extra)
    send(proc, payload)
    return wait_for(proc, kinds)


def wav_info(path):
    with wave.open(path, "rb") as w:
        return w.getnframes(), w.getframerate(), w.getnframes() / w.getframerate()


def main():
    os.makedirs(OUTDIR, exist_ok=True)
    env = dict(os.environ)
    env.update({
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "HF_HOME": MODELS,
        "TN_MODELS_DIR": MODELS,
    })

    proc = subprocess.Popen(
        [PY, "-u", WORKER],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    failures = []
    try:
        if wait_for(proc, {"ready"}, timeout=60) is None:
            print("[失败] worker 没就绪")
            return 1
        print("worker ready")

        # ---------- 1. 开始 → 暂停 → 继续 → 结束 ----------
        wav1 = os.path.join(OUTDIR, "a.wav")
        if os.path.isfile(wav1):
            os.remove(wav1)

        print("\n=== 场景 A：录 2s → 暂停 3s → 继续 2s → 结束 ===")
        r = cmd(proc, "record_start", "a1", {"record_started"}, path=wav1, device=None, channels=1)
        if not r:
            print("[失败] record_start 没有响应")
            return 1
        print(f"  已开始，设备={r.get('device')} 采样率={r.get('samplerate')}")

        time.sleep(2.0)
        t_pause = time.time()
        r = cmd(proc, "record_pause", "a2", {"record_paused", "error"})
        print(f"  暂停 -> {r.get('type')} paused={r.get('paused')} duration={r.get('duration_sec')}s")

        time.sleep(3.0)   # 这 3 秒不该进文件
        r = cmd(proc, "record_resume", "a3", {"record_resumed", "error"})
        print(f"  继续 -> {r.get('type')} paused={r.get('paused')} paused_sec={r.get('paused_sec')}s")

        time.sleep(2.0)
        r = cmd(proc, "record_stop", "a4", {"record_stopped", "error"})
        if r.get("type") != "record_stopped":
            print(f"[失败] record_stop: {r}")
            return 1

        wall = time.time() - t_pause + 4.0   # 约 4s 在录 + 3s 暂停 = 7s 墙钟
        frames, sr, dur = wav_info(wav1)
        print(f"  结束 -> 报告 duration={r.get('duration_sec')}s  paused_sec={r.get('paused_sec')}s")
        print(f"  文件实际: {frames} 帧 @ {sr}Hz = {dur:.2f}s")
        print(f"  墙钟约 {wall:.1f}s（含 3s 暂停）")

        if not (3.0 < dur < 5.5):
            failures.append(f"场景A 文件时长 {dur:.2f}s 不在 3~5.5s 内（暂停可能被写进了文件）")
        if abs(dur - float(r.get("duration_sec") or 0)) > 0.6:
            failures.append("场景A 报告的时长与文件实际时长不一致（>0.6s）")
        if abs(float(r.get("paused_sec") or 0) - 3.0) > 0.8:
            failures.append(f"场景A paused_sec={r.get('paused_sec')} 与实测暂停 3s 偏差过大")
        if failures:
            print("  !! " + " / ".join(failures))
        else:
            print("  ✅ 暂停时间没有被写进文件，报告的时长与文件一致")

        # ---------- 2. 暂停状态下直接结束 ----------
        wav2 = os.path.join(OUTDIR, "b.wav")
        if os.path.isfile(wav2):
            os.remove(wav2)
        print("\n=== 场景 B：录 1.5s → 暂停 → 直接结束 ===")
        cmd(proc, "record_start", "b1", {"record_started"}, path=wav2, device=None, channels=1)
        time.sleep(1.5)
        cmd(proc, "record_pause", "b2", {"record_paused", "error"})
        time.sleep(1.5)
        r = cmd(proc, "record_stop", "b3", {"record_stopped", "error"})
        if r.get("type") != "record_stopped":
            print(f"  [失败] 暂停状态下结束录音失败：{r}")
            failures.append("场景B 暂停状态下无法结束录音")
        else:
            frames2, sr2, dur2 = wav_info(wav2)
            print(f"  结束 -> duration={r.get('duration_sec')}s  文件实际 {dur2:.2f}s")
            if not (0.8 < dur2 < 2.6):
                failures.append(f"场景B 文件时长 {dur2:.2f}s 异常")
            else:
                print("  ✅ 暂停状态下也能正常收尾，文件合法")

        # ---------- 3. 取消 ----------
        wav3 = os.path.join(OUTDIR, "c.wav")
        if os.path.isfile(wav3):
            os.remove(wav3)
        print("\n=== 场景 C：录 1.5s → 取消（文件应被删除）===")
        cmd(proc, "record_start", "c1", {"record_started"}, path=wav3, device=None, channels=1)
        time.sleep(1.5)
        r = cmd(proc, "record_cancel", "c2", {"record_cancelled", "error"})
        print(f"  取消 -> {r.get('type')}")
        exists = os.path.isfile(wav3)
        print(f"  文件是否还在: {exists}")
        if r.get("type") != "record_cancelled":
            failures.append("场景C 取消录音没有成功返回")
        if exists:
            failures.append("场景C 取消后音频文件仍然存在")
        else:
            print("  ✅ 取消后文件已删除")

        # ---------- 4. 取消后能立刻重新开始 ----------
        wav4 = os.path.join(OUTDIR, "d.wav")
        print("\n=== 场景 D：取消后立刻重新开始 ===")
        r = cmd(proc, "record_start", "d1", {"record_started", "error"}, path=wav4, device=None, channels=1)
        if r.get("type") == "record_started":
            print("  ✅ 可以重新开始录音")
            cmd(proc, "record_cancel", "d2", {"record_cancelled", "error"})
        else:
            failures.append(f"场景D 取消后无法重新开始：{r}")
            print(f"  [失败] {r}")

    finally:
        try:
            send(proc, {"id": "x", "cmd": "shutdown"})
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    print("\n" + "=" * 60)
    if failures:
        print("有失败项：")
        for f in failures:
            print("  - " + f)
        return 1
    print("全部通过 ✅")
    return 0


if __name__ == "__main__":
    sys.exit(main())
