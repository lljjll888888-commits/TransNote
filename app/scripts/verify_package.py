# -*- coding: utf-8 -*-
"""安装包自检：**只用装好的目录里的东西**能不能真的转写 + 翻译。

开发机上什么都有，少带一个依赖也发现不了，所以这里：
  1. 用安装目录里的 exe、Python、whisper 引擎；
  2. 开 `HF_HUB_OFFLINE=1`，缺东西会直接报错，不会偷偷联网补上；
  3. 数据放临时目录（模型目录用联接指过去），不往安装目录写任何东西。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_package.py --package <安装目录> [--models <模型目录>]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\

DEFAULT_AUDIO = os.path.join(tempfile.gettempdir(), "tn-bilingual-90s.wav")


def make_default_audio(out):
    """用 make_bilingual_test_audio.ps1（系统 TTS：英语 + 中文各约 45 秒）合成默认测试音频，拼成一个 wav。"""
    import wave
    tmp = tempfile.mkdtemp(prefix="tn-bilingual-")
    print(f"  （默认测试音频不存在，用系统朗读语音重新合成：{out}）")
    try:
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                        os.path.join(ROOT, "scripts", "make_bilingual_test_audio.ps1"),
                        "-OutDir", tmp, "-Seconds", "45"], check=True, capture_output=True)
        en, zh = os.path.join(tmp, "en.wav"), os.path.join(tmp, "zh.wav")
        with wave.open(en, "rb") as x, wave.open(zh, "rb") as y, wave.open(out, "wb") as o:
            if (x.getnchannels(), x.getsampwidth(), x.getframerate()) != (y.getnchannels(), y.getsampwidth(), y.getframerate()):
                print("  两段合成音频格式不一致，放弃合成")
                return
            o.setnchannels(x.getnchannels()); o.setsampwidth(x.getsampwidth()); o.setframerate(x.getframerate())
            o.writeframes(x.readframes(x.getnframes())); o.writeframes(y.readframes(y.getnframes()))
    except Exception as e:  # noqa: BLE001
        print(f"  合成测试音频失败：{e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--package", required=True, help="安装目录（TransNote.exe 所在的文件夹）")
    ap.add_argument("--models", default=os.path.join(ROOT, "data", "models"), help="已下载好的模型目录")
    ap.add_argument("--audio", default=DEFAULT_AUDIO)
    a = ap.parse_args()

    pkg = os.path.abspath(a.package)
    inner = os.path.join(pkg, "TransNote")
    appdir = os.path.join(inner, "app")
    rel = os.path.join(appdir, "src-tauri", "target", "release")
    runtime = os.path.join(appdir, "runtime")
    data = tempfile.mkdtemp(prefix="tn-verify-")
    models = os.path.join(data, "models")
    import _winapi
    _winapi.CreateJunction(os.path.abspath(a.models), models)
    # 2026-10-15：包里带的是独立 Python（runtime\\python\\），不是 venv（venv 搬不走，见 asr::python_exe）
    py = os.path.join(runtime, "python", "python.exe")
    exe = os.path.join(rel, "transnote-app.exe")

    fails = []

    def check(name, ok, detail=""):
        print(f"  {'OK  ' if ok else '失败'} {name}{('  ' + detail) if detail else ''}")
        if not ok:
            fails.append(name)

    print(f"安装目录：{pkg}\n")

    # ---------- ① 文件齐不齐 ----------
    print("① 必备文件：")
    for rel_path in [
        "TransNote.exe",
        os.path.join("TransNote", "app", "src-tauri", "target", "release", "transnote-app.exe"),
        os.path.join("TransNote", "app", "src-tauri", "target", "release", "yt-dlp.exe"),
        os.path.join("TransNote", "app", "src-tauri", "target", "release", "qjs.exe"),
        os.path.join("TransNote", "app", "runtime", "asr_worker.py"),
        os.path.join("TransNote", "app", "runtime", "python", "python.exe"),
        os.path.join("TransNote", "app", "runtime", "whisper", "whisper-server.exe"),
        os.path.join("TransNote", "app", "runtime", "fetch_models.py"),
        os.path.join("TransNote", "使用说明.html"),
        "LICENSE.txt",
        "THIRD-PARTY-NOTICES.txt",
    ]:
        check(rel_path, os.path.exists(os.path.join(pkg, rel_path)))

    # ---------- ② 包里不带模型和数据 ----------
    print("\n② 包里没有模型、数据库、录音：")
    stray = [os.path.join(r, f) for r, _d, fs in os.walk(pkg) for f in fs
             if f.lower().endswith((".db", ".wav", ".m4a")) and "site-packages" not in r]
    check("没有数据库 / 录音", not stray, str(stray[:3]))
    check("没有模型目录", not os.path.isdir(os.path.join(appdir, "data", "models")))

    # ---------- ③ 离线 import ----------
    print("\n③ 包里的 Python（离线）能 import 关键库：")
    env = dict(os.environ)
    env.update({
        "TRANSNOTE_DATA_DIR": data,
        "TRANSNOTE_RUNTIME_DIR": runtime,
        "HF_HOME": models,
        # ⚠️ 关键：worker 的 models_root() 先看 TN_MODELS_DIR，没有才退回 <脚本目录>/models。
        # 应用正式启动时会自己设这个变量（asr.rs:257），我这个自检是**直接起 worker**，
        # 所以必须自己设 —— 2026-10-01 第一次跑就漏了它，于是 worker 去
        # runtime\models\translate\... 找模型、报"翻译模型不存在"，
        # 看起来像"便携包缺东西"，其实是自检脚本的错。
        "TN_MODELS_DIR": models,
        "HF_HUB_OFFLINE": "1",
        "TRANSFORMERS_OFFLINE": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    })
    code = ("import faster_whisper, ctranslate2, sentencepiece, transformers, av, numpy;"
            "print('LIBS OK', faster_whisper.__version__ if hasattr(faster_whisper,'__version__') else '',"
            " ctranslate2.__version__)")
    p = subprocess.run([py, "-c", code], env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=600)
    check("import faster_whisper/ctranslate2/... ", p.returncode == 0 and "LIBS OK" in p.stdout,
          (p.stdout + p.stderr).strip().splitlines()[-1] if (p.stdout + p.stderr).strip() else "")

    # ---------- ④ 真转写 ----------
    print("\n④ 真音频转写（包里 exe + 包里引擎，离线）：")
    if not os.path.isfile(a.audio) and a.audio == DEFAULT_AUDIO:
        # 默认测试音频放在 %TEMP%，系统清理临时文件后就没了 → 10-19、10-24 两次打包都卡在这一步。
        # 缺了就用系统朗读语音重新合成一段（同 verify_bilingual_asr.py 的做法），检查本身不变。
        make_default_audio(a.audio)
    if not os.path.isfile(a.audio):
        check("测试音频存在", False, a.audio)
    else:
        try:
            vid = "rec-package-test"
            media = os.path.join(data, "media", vid)
            os.makedirs(media, exist_ok=True)
            wav = os.path.join(media, "recording.wav")
            shutil.copy2(a.audio, wav)
            # 登记一条内容（用包里的 exe 建库，再塞一行 videometa）
            subprocess.run([exe, "--dedupe-transcripts"], env=env, capture_output=True,
                           timeout=600)
            import sqlite3
            c = sqlite3.connect(os.path.join(data, "data.db"))
            c.execute("INSERT OR REPLACE INTO videometa (video_id,title,webpage_url,duration_sec,"
                      "has_transcript,audio_path,created_at,updated_at,refine_done_ms,refine_state)"
                      " VALUES (?,?,?,?,0,?,?,?,0,'')",
                      (vid, "package verify", "local://x", 90.0, wav,
                       "2026-10-01T00:00:00Z", "2026-10-01T00:00:00Z"))
            c.commit()
            c.close()
            t0 = time.time()
            p = subprocess.run([exe, "--refine-file", vid, wav], env=env, capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=1800)
            segs = 0
            c = sqlite3.connect(os.path.join(data, "data.db"))
            segs = list(c.execute("SELECT COUNT(*) FROM transcript_segments WHERE video_id=? "
                                  "AND source='refined'", (vid,)))[0][0]
            c.close()
            check("转写跑出段落", segs > 0,
                  f"{segs} 段，耗时 {time.time() - t0:.0f}s；{(p.stdout or '').strip()[:60]}")
            if p.returncode != 0:
                print("       stderr 末尾：" + (p.stderr or "").strip()[-160:])

            # ---------- ⑤ 真翻译（包里的 worker） ----------
            print("\n⑤ 真翻译（包里 worker + nllb，离线）：")
            job = {
                "id": "1", "cmd": "translate",
                "texts": ["Grazie a tutti.", "La funzione è iniettiva."],
                "source": "it", "target": "zh", "model": "nllb", "batch_size": 16,
            }
            worker = os.path.join(runtime, "asr_worker.py")
            proc = subprocess.Popen([py, "-u", worker], env=env, stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    text=True, encoding="utf-8", errors="replace",
                                    bufsize=1)
            out_lines = []
            got = None
            try:
                proc.stdin.write(json.dumps(job) + "\n")
                proc.stdin.flush()
                deadline = time.time() + 900
                while time.time() < deadline:
                    line = proc.stdout.readline()
                    if not line:
                        break
                    out_lines.append(line)
                    try:
                        m = json.loads(line)
                    except Exception:
                        continue
                    if m.get("type") in ("translated", "done") and m.get("id") == "1":
                        got = m
                        break
            finally:
                try:
                    proc.stdin.close()
                except Exception:
                    pass
                proc.terminate()
            zh = (got or {}).get("translations") or (got or {}).get("texts") or []
            ok = bool(zh) and any(any("\u4e00" <= ch <= "\u9fff" for ch in t) for t in zh)
            check("译文是中文", ok, str(zh)[:80])
            if not ok:
                print("       worker 输出末尾：" + "".join(out_lines[-3:]).strip()[-200:])
        finally:
            os.rmdir(models)          # 只拆联接，不动真正的模型
            shutil.rmtree(data, ignore_errors=True)

    print("\n" + ("全部通过 ✅ 装好就能用" if not fails else f"不通过 ❌：{fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
