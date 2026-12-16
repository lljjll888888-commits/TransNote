import { useCallback, useEffect, useState } from "react";
import { listenSafeEvent } from "./listenTauri";

/** 后端 live_transcribe.py / live_translate.py 通过 asr://message 推上来的实时消息 */
interface LiveMsg {
  type: string;
  index?: number;
  start_ms?: number;
  text?: string;
  zh?: string;
  message?: string;
  /** live_level：本机麦克风的电平（0-32767 量纲） */
  rms?: number;
  peak?: number;
  /** live_level：后端按真实时间算的"连续没声音"秒数 */
  silent_sec?: number;
}

export interface LiveSeg {
  index: number;
  start_ms: number;
  text: string;
  zh?: string;
  /** 译文还没回来（用省略号占位，避免视觉跳动） */
  zhPending?: boolean;
}

export interface LiveState {
  segs: LiveSeg[];
  /** 还没定稿的"正在说"（灰字，只显示不翻译） */
  partial: string;
  /** 最近一次电平（0..1，约等于 rms/32767 的平方根刻度） */
  level: number;
  /**
   * 已经连续多少秒几乎没有声音。
   *
   * ⚠️ 由**后端**算好发过来（`live_level.silent_sec`）。以前前端按"收到几条
   * `live_level`"当秒数 —— 那只在"固定每秒发一条"时成立；2026-09-27 把电平改成
   * 100ms 一条之后，那个假设会直接算错 10 倍。
   */
  silentSec: number;
  error: string;
  clear: () => void;
}

/**
 * 实时字幕数据源（P6 第 1 刀 + 本轮改动）。
 *
 * 为什么单独抽出来：实时字幕现在显示在**主内容区顶部**（原来贴在窗口最底部），
 * 而内容区在不同状态下由不同分支渲染，所以数据必须与"放在哪个位置"解耦。
 *
 * 清空时机以**录音会话 id** 为准：见到新会话就清掉上一轮的草稿，
 * 否则第二次录音会先看到上一次的字幕（与计时 Bug 是同一类问题）。
 */
export function useLiveSubs(sessionId?: string): LiveState {
  const [segs, setSegs] = useState<LiveSeg[]>([]);
  const [partial, setPartial] = useState("");
  const [level, setLevel] = useState(0);
  const [silentSec, setSilentSec] = useState(0);
  const [error, setError] = useState("");

  // 会话变化 → 清空（这是"新的一轮录音"，不是接着上一轮）
  useEffect(() => {
    setSegs([]);
    setPartial("");
    setError("");
    setLevel(0);
    setSilentSec(0);
  }, [sessionId]);

  useEffect(() => {
    // listenSafeEvent 返回的是**同步可用**的取消函数（不再有"卸载早于兑现就漏"的竞态）
    const un = listenSafeEvent<LiveMsg>("asr://message", (e) => {
      const m = e.payload;
      if (m.type === "live_segment") {
        const text = (m.text ?? "").trim();
        if (!text) return;
        setSegs((prev) => [
          ...prev.slice(-200),
          { index: m.index ?? prev.length, start_ms: m.start_ms ?? 0, text, zhPending: true },
        ]);
        return;
      }
      if (m.type === "live_partial") {
        // 未定稿的尾巴：每轮覆盖，同一句定稿后会被 live_segment 顶掉
        setPartial((m.text ?? "").trim());
        return;
      }
      if (m.type === "live_translation") {
        const zh = (m.zh ?? "").trim();
        if (!zh) return;
        setSegs((prev) =>
          prev.map((s) => (s.index === m.index ? { ...s, zh, zhPending: false } : s))
        );
        return;
      }
      if (m.type === "live_level") {
        const rms = m.rms ?? 0;
        // 平方根刻度：人耳与"有没有声音"的判断都更接近这个
        setLevel(Math.min(1, Math.sqrt(Math.max(0, rms) / 32767) * 3));
        // 静音秒数用后端给的（它按真实时间累加）；老载荷没有这个字段就当 0
        setSilentSec(typeof m.silent_sec === "number" ? m.silent_sec : 0);
        return;
      }
      if (m.type === "live_error") {
        setError(m.message ?? "实时字幕不可用");
      }
    });
    return un;
  }, []);

  const clear = useCallback(() => {
    setSegs([]);
    setPartial("");
  }, []);
  return { segs, partial, level, silentSec, error, clear };
}
