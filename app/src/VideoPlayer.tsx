import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { convertFileSrc } from "@tauri-apps/api/core";
import { fmtTime } from "./format";
import { DOWNLOAD_RIGHTS_NOTE } from "./legal";
import GlassSelect from "./GlassSelect";

export interface PlayerCue {
  index: number;
  start_ms: number;
  end_ms: number;
  text: string;
  translation?: string | null;
}

interface Props {
  /** 本地视频绝对路径；空字符串表示还没下载 */
  videoPath: string;
  cues: PlayerCue[];
  /** 是否显示中文译文 */
  showZh: boolean;
  /** 点击字幕行时是否反向控制视频（播放器→列表 是自动的） */
  onDownload?: () => void;
  downloading?: boolean;
  /** 下载进度文字 */
  downloadHint?: string;
  /** 外部要求跳转到的位置（毫秒）。变化时触发 seek，用于章节/术语/摘要点击跳转。 */
  seekToMs?: number | null;
  /** 跳转完成后通知父组件清空，避免重复触发 */
  onSeekDone?: () => void;
}

/**
 * 本地视频播放器 + 字幕同步。
 *
 * 同步策略：监听 timeupdate（约 4 次/秒），二分/线性找出当前 cue。
 * 因为字幕是**有序**的，用一个游标而不是每次全扫，避免长视频卡顿。
 */
export default function VideoPlayer({
  videoPath,
  cues,
  showZh,
  onDownload,
  downloading,
  downloadHint,
  seekToMs,
  onSeekDone,
}: Props) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [currentMs, setCurrentMs] = useState(0);
  const [rate, setRate] = useState(1);
  const [showSubs, setShowSubs] = useState(true);
  const [autoScroll, setAutoScroll] = useState(true);

  /**
   * 外部跳转（章节/术语/摘要点击）。
   *
   * 依赖里用 seekToMs 本身：每次都是新的数值 → effect 重跑 → seek。
   * seek 完立刻回调清空，避免用户手动拖动后被再次拽走。
   */
  useEffect(() => {
    if (seekToMs == null || !videoRef.current) return;
    const v = videoRef.current;
    const sec = Math.max(0, seekToMs / 1000);
    try {
      v.currentTime = sec;
      // 立刻把字幕高亮同步过去，不等 timeupdate（否则会闪一下旧位置）
      setCurrentMs(seekToMs);
    } catch {
      /* 视频还没准备好，忽略 */
    }
    onSeekDone?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [seekToMs]);

  /** 当前时间落在哪一条字幕上。用 useMemo 避免每次渲染都扫全表。 */
  const activeIndex = useMemo(() => {
    if (cues.length === 0) return -1;
    // 二分找**最后一个** start_ms <= currentMs 的（cues 有序，长视频不能每次全扫）
    let lo = 0;
    let hi = cues.length - 1;
    let found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (cues[mid].start_ms <= currentMs) {
        found = mid;
        lo = mid + 1;
      } else {
        hi = mid - 1;
      }
    }
    // 停在上一条上：字幕之间的空隙里不闪成空。
    // （原来这里还有一句 `found >= 0 && currentMs < cues[0].start_ms ? -1 : found`，
    //   那半段永远不成立 —— found >= 0 本身就保证了 currentMs >= cues[0].start_ms；
    //   currentMs 早于第一条时 found 本来就是 -1。已删。）
    return found;
  }, [cues, currentMs]);

  const activeRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (autoScroll && activeRef.current) {
      activeRef.current.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }, [activeIndex, autoScroll]);

  const onTimeUpdate = useCallback(() => {
    const v = videoRef.current;
    if (v) setCurrentMs(v.currentTime * 1000);
  }, []);

  const seekTo = useCallback((ms: number) => {
    const v = videoRef.current;
    if (!v) return;
    v.currentTime = ms / 1000;
    setCurrentMs(ms);
  }, []);

  const jump = useCallback(
    (deltaMs: number) => {
      const v = videoRef.current;
      if (!v) return;
      seekTo(Math.max(0, v.currentTime * 1000 + deltaMs));
    },
    [seekTo]
  );

  const changeRate = (r: number) => {
    setRate(r);
    if (videoRef.current) videoRef.current.playbackRate = r;
  };

  // 键盘快捷键：空格播放/暂停，←→ 跳 5 秒
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      if (target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA")) return;
      const v = videoRef.current;
      if (!v) return;
      if (e.code === "Space") {
        e.preventDefault();
        v.paused ? v.play() : v.pause();
      } else if (e.code === "ArrowLeft") {
        e.preventDefault();
        jump(-5000);
      } else if (e.code === "ArrowRight") {
        e.preventDefault();
        jump(5000);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [jump]);

  if (!videoPath) {
    return (
      <div className="player-empty">
        <div style={{ fontSize: 13, color: "var(--text-dim)", marginBottom: 10 }}>
          还没有下载视频。下载后才能边看边对照字幕。
        </div>
        {onDownload && (
          <button onClick={onDownload} disabled={downloading}>
            {downloading ? "下载中…" : "下载视频（720p）"}
          </button>
        )}
        {onDownload && (
          <div style={{ fontSize: 11.5, color: "var(--text-dim)", marginTop: 8, maxWidth: 420, textAlign: "center" }}>
            {DOWNLOAD_RIGHTS_NOTE}
          </div>
        )}
        {downloadHint && (
          <div style={{ fontSize: 11.5, color: "var(--text-dim)", marginTop: 10 }}>{downloadHint}</div>
        )}
      </div>
    );
  }

  const src = convertFileSrc(videoPath);
  const active = activeIndex >= 0 && activeIndex < cues.length ? cues[activeIndex] : null;

  return (
    <div className="player">
      <div className="player-video">
        <video
          ref={videoRef}
          src={src}
          controls
          preload="metadata"
          onTimeUpdate={onTimeUpdate}
          
          
          onSeeked={onTimeUpdate}
          onClick={() => {
            const v = videoRef.current;
            if (v) v.paused ? v.play() : v.pause();
          }}
        />
        {showSubs && active && (
          <div className="player-overlay">
            <div className="ov-orig">{active.text}</div>
            {showZh && active.translation && <div className="ov-zh">{active.translation}</div>}
          </div>
        )}
      </div>

      <div className="player-bar">
        <button className="ghost small" style={{ width: "auto" }} onClick={() => jump(-5000)} title="后退 5 秒">
          « 5s
        </button>
        <button className="ghost small" style={{ width: "auto" }} onClick={() => jump(5000)} title="前进 5 秒">
          5s »
        </button>
        <span className="player-time">
          {fmtTime(currentMs)} / {fmtTime(cues.length ? cues[cues.length - 1].end_ms : 0)}
        </span>
        <span style={{ flex: 1 }} />
        <GlassSelect
          className="rate-select"
          value={rate}
          onChange={(e) => changeRate(Number(e.target.value))}
          title="播放速度"
        >
          {[0.75, 1, 1.25, 1.5, 1.75, 2].map((r) => (
            <option key={r} value={r}>
              {r}×
            </option>
          ))}
        </GlassSelect>
      </div>

      <div className="player-subbar">
        <label className="toggle">
          <input type="checkbox" checked={showSubs} onChange={(e) => setShowSubs(e.target.checked)} />
          画面叠加字幕
        </label>
        <label className="toggle">
          <input type="checkbox" checked={autoScroll} onChange={(e) => setAutoScroll(e.target.checked)} />
          列表自动跟随
        </label>
        <span style={{ flex: 1 }} />
        <span className="player-hint">空格 播放/暂停 · ← → 跳 5 秒 · 点字幕行跳转</span>
      </div>

      <div className="player-subs">
        {cues.length === 0 ? (
          <div style={{ padding: 16, color: "var(--text-dim)", fontSize: 12.5 }}>没有字幕数据</div>
        ) : (
          cues.map((c, i) => (
            <div
              key={c.index}
              ref={i === activeIndex ? activeRef : undefined}
              className={`psub ${i === activeIndex ? "on" : ""}`}
              onClick={() => seekTo(c.start_ms)}
              title="点击跳到这一句"
            >
              <span className="psub-time">{fmtTime(c.start_ms)}</span>
              <span className="psub-text">
                <span className="psub-orig">{c.text}</span>
                {showZh && c.translation && <span className="psub-zh">{c.translation}</span>}
              </span>
            </div>
          ))
        )}
      </div>
    </div>
  );
}
