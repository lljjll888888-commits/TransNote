# -*- coding: utf-8 -*-
"""端到端验证「分块精校 + 暂停 / 继续」（2026-09-30 用户 ③）。

为什么必须真跑：这条链路的关键性质都是**时间相关**的 ——
分块边界会不会重复/漏词、暂停后进度是否落盘、继续是否从断点接上、
已完成的段会不会被重做。只看代码判断不了，所以拿一段真音频在**临时数据目录**里跑：

  第 1 步  小块（30 秒）从头跑完整段音频 → 记下段数 / 进度 / 段的时间戳
  第 2 步  同样的块大小，跑到第 1 块就自动暂停 → 断言：状态=paused、进度=30s、已写若干段
  第 3 步  不带暂停再跑一次（= 点「继续」）→ 断言：状态=done、进度=总长、
           段数只增不减、**没有重复时间区间的段**（那会让界面上一句话出现两次）

临时目录用完即删，绝不碰用户真实数据。

用法（项目根目录）：
  app\\runtime\\venv\\Scripts\\python.exe app\\scripts\\verify_refine_pause.py
  ... --audio app\\data\\work\\tn-bilingual-90s.wav --chunk-ms 30000
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # app\
EXE = os.path.join(ROOT, "src-tauri", "target", "release", "transnote-app.exe")


def run_refine(data_dir, video, audio, chunk_ms, pause_after=None, restart=False):
    env = dict(os.environ)
    env["TRANSNOTE_DATA_DIR"] = data_dir
    env["PYTHONIOENCODING"] = "utf-8"
    env["TN_REFINE_CHUNK_MS"] = str(chunk_ms)
    if pause_after is not None:
        env["TN_REFINE_PAUSE_AFTER_CHUNKS"] = str(pause_after)
    else:
        env.pop("TN_REFINE_PAUSE_AFTER_CHUNKS", None)
    cmd = [EXE, "--refine-file", video, audio] + (["--restart"] if restart else [])
    p = subprocess.run(cmd, env=env, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=3600)
    return p


def state(data_dir, video):
    db = os.path.join(data_dir, "data.db")
    c = sqlite3.connect(db)
    # refine_note / refine_updated_at 是 v11 加的（状态说明 + 最后更新时间），
    # 界面按钮和"暂停原因"全靠它们显示，所以这里一并读出来断言。
    row = c.execute("SELECT refine_done_ms, refine_state, duration_sec, refine_note, "
                    "refine_updated_at FROM videometa WHERE video_id=?", (video,)).fetchone()
    segs = list(c.execute(
        "SELECT seg_index, start_ms, end_ms, text FROM transcript_segments "
        "WHERE video_id=? AND source='refined' ORDER BY seg_index", (video,)))
    c.close()
    return row, segs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--audio", default=os.path.join(ROOT, "data", "work", "tn-bilingual-90s.wav"))
    ap.add_argument("--chunk-ms", type=int, default=30000)
    a = ap.parse_args()

    if not os.path.isfile(a.audio):
        print(f"没有测试音频：{a.audio}")
        return 2
    if not os.path.isfile(EXE):
        print(f"没有编译产物：{EXE}（先跑 build.ps1）")
        return 2

    tmp = tempfile.mkdtemp(prefix="tn-refine-test-")
    data = os.path.join(tmp, "data")
    os.makedirs(data, exist_ok=True)
    # 模型目录：临时数据目录里没有模型，直接跑会去下载（慢且可能失败）。
    # 用目录联接（junction，Windows 下不需要管理员）指到真实的模型目录，
    # 这样验证只测"分块/暂停/继续"这一条逻辑，不掺网络因素。
    real_models = os.path.join(ROOT, "data", "models")
    link = os.path.join(data, "models")
    if os.path.isdir(real_models) and not os.path.exists(link):
        subprocess.run(["cmd", "/c", "mklink", "/J", link, real_models],
                       capture_output=True, text=True)
        if os.path.exists(link):
            print(f"模型目录已联接：{link} → {real_models}")
        else:
            print(f"⚠️ 模型目录联接失败，会走下载：{link}")
    # 复制成 App 目录里的样子（模拟"录音文件"）
    media = os.path.join(data, "media", "rec-test")
    os.makedirs(media, exist_ok=True)
    wav = os.path.join(media, "recording.wav")
    shutil.copy2(a.audio, wav)
    dur = None
    try:
        import wave
        with wave.open(wav, "rb") as f:
            dur = f.getnframes() / f.getframerate()
    except Exception as e:  # noqa: BLE001
        print(f"读不出时长：{e}")
        return 2

    video = "rec-test"
    # 先建库（随便跑一次 dedupe，它会 init 库），再登记一条内容
    subprocess.run([EXE, "--dedupe-transcripts"], env={**os.environ, "TRANSNOTE_DATA_DIR": data},
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    c = sqlite3.connect(os.path.join(data, "data.db"))
    c.execute("INSERT OR REPLACE INTO videometa (video_id, title, webpage_url, duration_sec, "
              "has_transcript, audio_path, created_at, updated_at, refine_done_ms, refine_state) "
              "VALUES (?,?,?,?,0,?,?,?,0,'')",
              (video, "精校暂停测试", "local://rec-test", dur, wav,
               "2026-09-30T00:00:00Z", "2026-09-30T00:00:00Z"))
    c.commit()
    c.close()

    print(f"测试音频 {dur:.1f}s，块大小 {a.chunk_ms}ms，数据目录 {data}\n")
    fails = []

    def check(name, ok, detail=""):
        print(f"  {'OK  ' if ok else '失败'} {name}{('  ' + detail) if detail else ''}")
        if not ok:
            fails.append(name)

    # ---------- ① 一次跑完（基线） ----------
    print("① 从头跑完整段（小块）：")
    p1 = run_refine(data, video, wav, a.chunk_ms, restart=True)
    row1, segs1 = state(data, video)
    print(f"     {p1.stdout.strip() or p1.stderr.strip()[-200:]}")
    check("状态=done", row1[1] == "done", f"实得 {row1[1]}")
    check("进度覆盖整段", row1[0] >= int(dur * 1000) - 1, f"{row1[0]}ms / {int(dur * 1000)}ms")
    check("出了段", len(segs1) > 0, f"{len(segs1)} 段")
    check("下标连续", [s[0] for s in segs1] == list(range(len(segs1))))
    dup = [i for i in range(1, len(segs1)) if segs1[i][1] < segs1[i - 1][2] - 2000]
    check("没有重叠严重的段", not dup, f"重叠处 {dup[:5]}")

    # ---------- ② 跑一块就暂停 ----------
    print("\n② 跑到第 1 块自动暂停（模拟用户点「暂停」）：")
    p2 = run_refine(data, video, wav, a.chunk_ms, pause_after=1, restart=True)
    row2, segs2 = state(data, video)
    print(f"     {p2.stdout.strip() or p2.stderr.strip()[-200:]}")
    check("状态=paused", row2[1] == "paused", f"实得 {row2[1]}")
    check("进度恰好停在第 1 块", row2[0] == a.chunk_ms, f"{row2[0]}ms")
    check("暂停时已写下一部分段", 0 < len(segs2) < len(segs1) + 1, f"{len(segs2)} 段（全程 {len(segs1)} 段）")

    # ---------- ③ 继续跑完 ----------
    print("\n③ 继续（等价于点「继续」）：")
    p3 = run_refine(data, video, wav, a.chunk_ms)
    row3, segs3 = state(data, video)
    print(f"     {p3.stdout.strip() or p3.stderr.strip()[-200:]}")
    check("状态=done", row3[1] == "done", f"实得 {row3[1]}")
    check("进度到整段", row3[0] >= int(dur * 1000) - 1, f"{row3[0]}ms")
    check("段数只增不减", len(segs3) >= len(segs2), f"{len(segs2)} → {len(segs3)} 段")
    check("续跑后段数接近全程跑", abs(len(segs3) - len(segs1)) <= max(2, len(segs1) // 5),
          f"继续 {len(segs3)} 段 vs 全程 {len(segs1)} 段")
    check("下标仍连续", [s[0] for s in segs3] == list(range(len(segs3))))
    dup3 = [i for i in range(1, len(segs3)) if segs3[i][1] < segs3[i - 1][2] - 2000]
    check("续跑没造出重叠段", not dup3, f"重叠处 {dup3[:5]}")

    # ---------- ④ 状态机落盘（用户 2026-10-03 的 bug①③）----------
    #
    # 这一节断言的是"界面按钮靠什么渲染"：
    #   * 状态变化必须连同**说明/原因**和**最后更新时间**一起落盘（界面要显示它们）；
    #   * 跑完之后状态必须是 done 且说明清空 —— 绝不能留 running，
    #     否则界面（refine_cmd.rs::refine_status 把 done 映射成"不显示暂停/继续"）就又会挂出暂停按钮；
    #   * 暂停后被"重开程序"（这里用一次无操作的无界面调用代替）不能把 paused 改成 running，
    #     必须仍然是"可继续"。
    print("\n④ 状态机与落盘（暂停原因 / 最后更新 / 完成不留 running）：")
    row4, _ = state(data, video)
    note4 = row4[3] if len(row4) > 3 else ""
    at4 = row4[4] if len(row4) > 4 else ""
    check("完成后状态=done（不留 running）", row4[1] == "done", f"实得 {row4[1]}")
    check("完成后说明已清空", (note4 or "") == "", f"实得 {note4!r}")
    check("最后更新时间已写", bool(at4), f"实得 {at4!r}")

    # 再暂停一次，看说明/时间是否落盘
    p5 = run_refine(data, video, wav, a.chunk_ms, pause_after=1, restart=True)
    row5, _ = state(data, video)
    note5 = row5[3] if len(row5) > 3 else ""
    at5 = row5[4] if len(row5) > 4 else ""
    check("暂停状态=paused", row5[1] == "paused", f"实得 {row5[1]}")
    check("暂停原因已落盘", "暂停" in (note5 or ""), f"实得 {note5!r}")
    check("暂停后更新时间已写", bool(at5), f"实得 {at5!r}")

    # "重开程序"：跑一次无操作的无界面入口，它会执行启动清理
    # （demote_stale_refine_running：把进程内状态改判为可继续）
    subprocess.run([EXE, "--mt-model-info"], env={**os.environ, "TRANSNOTE_DATA_DIR": data},
                   capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    row6, _ = state(data, video)
    check("重开程序后仍是已暂停（不会变回精校中）", row6[1] == "paused", f"实得 {row6[1]}")
    check("重开后进度没丢", row6[0] == row5[0], f"{row5[0]} → {row6[0]}")

    shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + ("全部通过 ✅" if not fails else f"不通过 ❌：{fails}"))
    return 0 if not fails else 1


if __name__ == "__main__":
    sys.exit(main())
