"""造一段一次性测试录音，用来验证「改保存路径」的迁移。

用法（先设好要放在哪个根下）：
  python scripts\\make_test_recording.py <目标根目录> [会话名]
"""
import json
import os
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.environ.get("TRANSNOTE_DATA_DIR") or os.path.join(ROOT, "data")
PY = os.path.join(ROOT, "runtime", "venv", "Scripts", "python.exe")
WORKER = os.path.join(ROOT, "runtime", "asr_worker.py")


def main():
    root = sys.argv[1]
    name = sys.argv[2] if len(sys.argv) > 2 else "rec-mig-test"
    target = os.path.join(root, name, "recording.wav")
    os.makedirs(os.path.dirname(target), exist_ok=True)

    env = dict(os.environ)
    env.update({"PYTHONUTF8": "1", "HF_HOME": os.path.join(DATA, "models")})
    p = subprocess.Popen(
        [PY, "-u", WORKER], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env,
    )

    def wait(kinds, t=40):
        end = time.time() + t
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

    try:
        wait({"ready"}, 60)
        p.stdin.write(json.dumps({"id": "1", "cmd": "record_start", "path": target, "channels": 1}) + "\n")
        p.stdin.flush()
        r = wait({"record_started", "error"})
        if not r or r.get("type") != "record_started":
            print("失败：", r)
            return 1
        time.sleep(1.2)
        p.stdin.write(json.dumps({"id": "2", "cmd": "record_stop"}) + "\n")
        p.stdin.flush()
        wait({"record_stopped", "error"})
    finally:
        try:
            p.stdin.write(json.dumps({"id": "x", "cmd": "shutdown"}) + "\n")
            p.stdin.flush()
            p.wait(timeout=10)
        except Exception:
            p.kill()

    print(f"已造录音: {target}")
    print(f"存在: {os.path.isfile(target)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
