import { useEffect, useRef, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import ConfirmDialog from "./ConfirmDialog";
import { fmtClock } from "./format";
import { stepLevel } from "./levelSmooth";

/** 后端 record::RecordingState */
export interface RecordingState {
  active: boolean;
  path: string;
  started_at_ms: number;
  samplerate: number;
  device: string;
  session_id: string;
  worker_alive?: boolean;
  paused?: boolean;
  elapsed_ms?: number;
  paused_ms?: number;
  /** 本轮实时字幕用的模型（base/small/…）——显示在实时字幕条上 */
  live_model?: string;
}

interface Props {
  onLog: (msg: string, kind?: "err" | "ok") => void;
  onChanged: () => void;
  /** 录音状态上报给 App（顶部栏、设置页都要用） */
  onRecordingChange?: (st: RecordingState | null) => void;
  /** 把「结束录音」与忙碌状态交给 App：顶部栏的按钮也要能结束录音 */
  onControls?: (c: { stop: () => void; busy: boolean }) => void;
  /** 实时字幕的麦克风电平（0..1）—— 悬浮窗废弃后迁到这里，用户要求保留 */
  liveLevel?: number;
  /** 已连续多少秒几乎没有声音（老师休息时能一眼看出） */
  liveSilentSec?: number;
  /** 实时字幕的错误（不可用时也显示出来） */
  liveError?: string;
}

/**
 * 连续没声音多少秒后提示「已静音 N 秒」。
 *
 * 说明：秒数由**后端**按真实时间算好（`live_level.silent_sec`），前端直接显示。
 * （2026-09-27 之前是前端拿"收到几条 live_level"当秒数 —— 那只在"固定每秒一条"
 * 时成立；电平改成 100ms 一条之后那个算法会差 10 倍，所以改成后端给值。）
 * 5 秒这个阈值与设置页说明一致，提成常量免得再漂。
 */
const SILENT_HINT_SEC = 5;

/** 录音控制条（主页面底部，录音时出现）。
 *
 * ⚠️ **计时为什么必须自己算**（Bug 1 的根因与修法）
 * --------------------------------------------------------------
 * 旧实现只在 `record_status` 返回时才 `setElapsed(...)`，而那个轮询
 * **只在组件认为"正在录音"时**才启动。结果：
 *   - 录音开始后没人驱动轮询 → 计时一直停在 00:00
 *   - 点「暂停」时因为直接拿到了后端返回值，计时才"突然"跳出真实时长
 * 这就是你看到的"只有暂停时才刷新"。
 *
 * 现在：
 *   1. 一个 250ms 的**常驻**定时器，只依赖 `started_at_ms` / `paused_ms` 自己算
 *        elapsed = (now - started_at_ms - paused_ms) / 1000
 *      所以从 0 开始就实时递增，不依赖任何后端触发。
 *      这些字段放在 ref 对象里，定时器一次挂载、永不被重置。
 *   2. 暂停 → 用后端权威值冻结；继续 → 从冻结值接着累加，不回零。
 *   3. 结束 → 用后端返回的 `durationSec`（按实际写入帧数算），与文件一致。
 *   4. **换会话必须归零**：`elapsed` 只增不减，所以只要"上一轮录音不是在本组件里
 *      结束的"，旧时长就会被带进下一轮并一直卡住。现在以会话 id 为准，见到新
 *      会话（或后端已不在录音）就立刻清零 —— 详见下面 poll 里的注释（Bug 3）。
 */
export default function RecordFooter({ onLog, onChanged, onRecordingChange, onControls, liveLevel = 0, liveSilentSec = 0, liveError = "" }: Props) {
  const [st, setSt] = useState<RecordingState | null>(null);
  const [askCancel, setAskCancel] = useState(false);
  const [busy, setBusy] = useState(false);

  /** 计时所需的全部数据 + 当前秒数。放 ref 里，避免 effect 反复重建定时器。 */
  const timer = useRef({ startedAt: 0, pausedMs: 0, paused: false, elapsed: 0, session: "" });

  // ---- 状态同步（500ms）：只同步状态位，不驱动计时 ----
  useEffect(() => {
    let alive = true;
    const poll = async () => {
      try {
        const cur = await invoke<RecordingState>("record_status");
        if (!alive) return;

        const t = timer.current;
        // ⚠️ Bug 3（二次录音计时不归零）的根因就在这里：
        //    `elapsed` 只增不减（Math.max），而它只在**本组件的**停止/取消里被清零。
        //    如果上一轮录音是从别处结束的（顶部栏「结束录音」→ 其实也走这里，
        //    但热键、worker 崩溃、切页面等路径都可能绕过），旧时长就会被带进
        //    下一轮；再叠加 Math.max，显示就一直卡在上一次的数字上，
        //    直到点一次暂停（暂停分支是**直接赋值**，看起来才"恢复正常"）。
        //
        //    修法：以**会话 id** 为准。会话变了（或后端已不在录音）→ 立即归零。
        //    这样不论谁结束的上一轮录音，计时都不会被带过来。
        const sid = cur.session_id || "";
        if (sid !== t.session || !cur.active) {
          t.session = cur.active ? sid : "";
          t.elapsed = 0;
        }
        t.startedAt = cur.active ? cur.started_at_ms || 0 : 0;
        t.pausedMs = cur.active ? cur.paused_ms || 0 : 0;
        t.paused = cur.active && !!cur.paused;
        if (cur.active && cur.paused) {
          // 暂停：锁到后端权威值
          t.elapsed = (cur.elapsed_ms ?? 0) / 1000;
        }
        setSt(cur.active ? cur : null);
        onRecordingChange?.(cur.active ? cur : null);
      } catch {
        /* 忽略 */
      }
    };
    poll();
    const id = window.setInterval(poll, 500);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, [onRecordingChange]);

  // ---- 计时泵（250ms）：常驻挂载，暂停时只重新渲染、不推进 ----
  const [, forceRender] = useState(0);
  useEffect(() => {
    const tick = () => {
      const t = timer.current;
      if (!t.startedAt) return;
      if (!t.paused) {
        // 后端也会给 elapsed_ms，但那是 500ms 一跳；本地按同一公式插值更顺滑
        const sec = (Date.now() - t.startedAt - t.pausedMs) / 1000;
        t.elapsed = Math.max(t.elapsed, sec);
      }
      forceRender((n) => n + 1);
    };
    const id = window.setInterval(tick, 250);
    tick();
    return () => window.clearInterval(id);
  }, []);

  /**
   * 麦克风电平条：**60fps**（用户 2026-09-27 要求"刷新率提高到 60 帧"）。
   *
   * 为什么不能直接拿 `liveLevel` 渲染宽度：后端只有 ~10Hz 的新数据
   * （音频回调本身就是 ~100ms 一块，发得再密也是重复同一个数）。
   * 想让它看起来是连续的，就得在**前端**把"显示值"逐帧逼近"目标值"：
   *   - 用 requestAnimationFrame（跟随显示器 60/120Hz）而不是把 React 状态
   *     提到 60Hz —— 后者会每秒重渲染整个 footer 60 次，白烧 CPU 还容易掉帧；
   *   - 这里每帧只写一次 DOM 宽度，不触发 React 渲染（电平变化仍按 10Hz 进来）；
   *   - 上升快、回落慢的系数与含义见 src/levelSmooth.ts（那边有独立测试）。
   */
  const fillRef = useRef<HTMLSpanElement>(null);
  const levelTargetRef = useRef(liveLevel);
  useEffect(() => {
    levelTargetRef.current = liveLevel;
  }, [liveLevel]);

  useEffect(() => {
    let raf = 0;
    let shown = 0;
    const tick = () => {
      shown = stepLevel(shown, levelTargetRef.current);
      const el = fillRef.current;
      if (el) el.style.width = `${(shown * 100).toFixed(1)}%`;
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, []);

  /** 录音结束/取消后复位计时 */
  const resetTimer = () => {
    timer.current = { startedAt: 0, pausedMs: 0, paused: false, elapsed: 0, session: "" };
  };

  const doCancel = async () => {
    setAskCancel(false);
    setBusy(true);
    try {
      await invoke("record_cancel");
      onLog("已取消本次录音，录制内容未保存", "ok");
      setSt(null);
      resetTimer();
      onRecordingChange?.(null);
      onChanged();
    } catch (e) {
      onLog(`取消录音失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const doPauseToggle = async () => {
    if (!st?.active) return;
    setBusy(true);
    const wantPause = !st.paused;
    try {
      const cur = await invoke<RecordingState>(wantPause ? "record_pause" : "record_resume");
      const t = timer.current;
      t.paused = !!cur.paused;
      t.pausedMs = cur.paused_ms || 0;
      if (wantPause) t.elapsed = (cur.elapsed_ms ?? 0) / 1000;
      setSt(cur);
      onRecordingChange?.(cur);
      onLog(wantPause ? "录音已暂停（计时已停）" : "录音已继续", "ok");
    } catch (e) {
      onLog(`${wantPause ? "暂停" : "继续"}录音失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const doStop = async () => {
    setBusy(true);
    try {
      const res = await invoke<{ sessionId: string; path: string; durationSec: number }>(
        "record_stop"
      );
      onLog(`录音已保存：${fmtClock(res.durationSec)}`, "ok");
      setSt(null);
      resetTimer();
      onRecordingChange?.(null);
      onChanged();

      // 结束即自动转写（与旧录音页一致）
      if (res.sessionId && res.path) {
        onLog("开始把录音转成文字…");
        try {
          const t = await invoke<{ segments: number; language?: string }>(
            "transcribe_local_file",
            { sessionId: res.sessionId, path: res.path }
          );
          onLog(`录音转写完成：${t.segments} 段，语种 ${t.language ?? "?"}`, "ok");
          onChanged();
          // 「转写后自动生成章节」由**后端**在转写完成时按设置决定是否触发
          // （放在前端只能覆盖这一条路径，而转写还有视频那条入口）
        } catch (e) {
          onLog(`转写录音失败：${e}`, "err");
        }
      }
    } catch (e) {
      onLog(`结束录音失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  // 把「结束录音」交给 App（顶部栏按钮要能直接结束本轮录音）。
  // 必须放在任何 return 之前 —— 否则会违反 hooks 调用顺序。
  useEffect(() => {
    onControls?.({ stop: doStop, busy });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [onControls, busy, st?.active, st?.paused]);

  if (!st) return null;

  const paused = st.paused === true;
  return (
    <>
      <div className="app-footer">
      <span className="footer-rec">
        <span
          className="footer-rec-dot"
          style={paused ? { background: "var(--warn)", animation: "none" } : undefined}
        />
        录音中
        {paused && <span className="footer-rec-tag paused">已暂停</span>}
      </span>
      <span className="footer-rec-clock" title="录制时长（不含暂停时间）">
        {fmtClock(timer.current.elapsed)}
      </span>
      {st.device && <span className="footer-rec-tag">{st.device}</span>}

      
      {/* 麦克风电平 + 「没声音」提示（原来在实时字幕悬浮窗里；用户要求保留 ——
          老师休息时会长时间没声音，这里能一眼看出是"没收到声音"而不是"字幕坏了"） */}
      <span className="footer-level" title="麦克风电平：完全没有绿条说明没收到声音">
        {/* 宽度由上面的 requestAnimationFrame 循环每帧直接写（60fps），
            所以这里不给 style.width —— 交给 React 反而会和 rAF 抢着改同一属性 */}
        <span className="footer-level-fill" ref={fillRef} />
      </span>
      {liveError ? (
        <span className="footer-rec-tag paused">实时字幕不可用：{liveError}</span>
      ) : (
        liveSilentSec >= SILENT_HINT_SEC && (
          <span className="footer-rec-tag paused">
            已静音 {Math.round(liveSilentSec)} 秒（老师休息？麦克风没收到声音）
          </span>
        )
      )}
<span className="footer-spacer" />

      <button
        className="ghost small"
        onClick={doPauseToggle}
        disabled={busy}
        title={paused ? "继续录制到同一个文件" : "临时暂停，不结束本次录音"}
      >
        {paused ? "继续" : "暂停"}
      </button>
      <button className="small" onClick={doStop} disabled={busy} title="结束并保存，随后自动转写">
        结束录音
      </button>
      <button
        className="danger-ghost"
        onClick={() => setAskCancel(true)}
        disabled={busy}
        title="中止本次录音并丢弃已录内容"
      >
        取消录音
      </button>

      {askCancel && (
        <ConfirmDialog
          spec={{
            level: 3,
            danger: true,
            body: "确定要取消本次录音吗？",
            detail: "取消后本次录音内容将不会被保存，已写入的音频文件会被删除，也无法转写。",
            confirmText: "确定",
            cancelText: "取消",
          }}
          onCancel={() => setAskCancel(false)}
          onConfirm={doCancel}
        />
      )}
      </div>
    </>
  );
}
