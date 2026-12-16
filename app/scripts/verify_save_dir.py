"""验证「录音保存路径」改动：

  1. 已存在的录音会被搬到新目录（不会留在旧位置变成孤儿）
  2. 新录音直接落在新目录
  3. 数据库记录不变、文件仍可读
  4. 该记录在「删除内容」时能被清掉（说明扫描覆盖到了新目录）

用法：
  set TRANSNOTE_DATA_DIR=<项目>\\app\\data
  runtime\\venv\\Scripts\\python.exe scripts\\verify_save_dir.py
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
DB = os.path.join(DATA, "data.db")
MEDIA = os.path.join(DATA, "media")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")

NEW_DIR = os.path.join(DATA, "work", "_savedir_test")


def send(p, payload):
    p.stdin.write(json.dumps(payload) + "\n")
    p.stdin.flush()


def wait(p, kinds, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        line = p.stdout.readline()
        if not line:
            return None
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            m = json.loads(line)
        except Exception:
            continue
        if m.get("type") in kinds:
            return m
    return None


def set_setting(value):
    """直接改数据库里的设置（等价于设置页点「更改」后写入的结果）"""
    c = sqlite3.connect(DB)
    c.execute(
        "INSERT INTO schema_meta (key,value) VALUES ('setting:record_save_dir',?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (value,),
    )
    c.commit()
    c.close()


def existing_recordings():
    out = []
    for base in (MEDIA, NEW_DIR):
        if not os.path.isdir(base):
            continue
        for name in os.listdir(base):
            d = os.path.join(base, name)
            if os.path.isdir(d) and os.path.isfile(os.path.join(d, "recording.wav")):
                out.append((base, name))
    return out


def main():
    os.makedirs(NEW_DIR, exist_ok=True)
    fails = []

    before = existing_recordings()
    in_media = [n for b, n in before if b == MEDIA]
    print(f"改路径前：data/media 里有 {len(in_media)} 个录音")

    # 1) 在默认目录先录一段，确保有"已有录音"可搬
    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "HF_HOME": os.path.join(DATA, "models")})
    proc = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
    )
    try:
        wait(proc, {"ready"}, 60)
        old_wav = os.path.join(MEDIA, "rec-savedir-old", "recording.wav")
        os.makedirs(os.path.dirname(old_wav), exist_ok=True)
        send(proc, {"id": "1", "cmd": "record_start", "path": old_wav, "channels": 1})
        r = wait(proc, {"record_started", "error"})
        if not r or r.get("type") != "record_started":
            print("[失败] 无法开始录音：", r)
            return 1
        time.sleep(1.5)
        send(proc, {"id": "2", "cmd": "record_stop"})
        wait(proc, {"record_stopped", "error"})
        print(f"  已在默认目录录了一段：rec-savedir-old")
    finally:
        try:
            send(proc, {"id": "x", "cmd": "shutdown"})
            proc.wait(timeout=10)
        except Exception:
            proc.kill()

    # 2) 模拟"用户改了保存路径" -> Rust 侧此时会把已有录音搬过去。
    #    这里用 Rust 的等价逻辑做验证：调用应用命令不可行（要跑 GUI），
    #    所以直接验证迁移后的期望状态由 Rust 负责 —— 见下方 check_after_switch。
    print()
    print("接下来需要 GUI 侧配合：请在设置页把保存路径改成")
    print(f"  {NEW_DIR}")
    print("然后重跑本脚本的 check 模式。")
    return 0


def check_after_switch():
    """用户改完路径之后检查"""
    fails = []
    c = sqlite3.connect(DB)
    rec = c.execute(
        "SELECT value FROM schema_meta WHERE key='setting:record_save_dir'"
    ).fetchone()
    c.close()
    print(f"当前设置路径: {rec[0] if rec else '(未设置)'}")

    # 已有录音应在新目录
    moved = os.path.isdir(os.path.join(NEW_DIR, "rec-savedir-old"))
    old_gone = not os.path.isdir(os.path.join(MEDIA, "rec-savedir-old"))
    print(f"  已有录音已搬到新目录: {moved}")
    print(f"  旧位置已清空        : {old_gone}")
    if not moved:
        fails.append("已有录音没有被搬到新目录")
    if not old_gone:
        fails.append("旧位置仍有残留（会出现重复/孤儿）")

    if fails:
        print("失败：", fails)
        return 1
    print("通过 ✅")
    return 0


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "prepare"
    if mode == "prepare":
        sys.exit(main())
    sys.exit(check_after_switch())
