import { useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { getCurrentWebview } from "@tauri-apps/api/webview";
import { fmtBytes } from "./format";
import { DOWNLOAD_RIGHTS_NOTE } from "./legal";

/**
 * 「文件分析」页（用户 2026-09 指定；本轮修状态反馈）。
 *
 * 布局（自上而下，与用户确认过）：
 *   1. 标题「文件分析」+ 一行说明
 *   2. 拖拽大格子（可把文件直接拖进来）+ 格子里「选择文件」按钮
 *   3. 「也可以用视频链接」分隔（2026-10-19 改掉与原版几乎相同的文案）
 *   4. 链接输入框 + 右侧「开始」+ 下方「仅限下载你有权下载的内容」提示（清单 4.2）
 *   5. 「翻译为：xx」下拉（与录音/内容页共用同一份设置）
 *   6. 「开始解析」按钮（选定文件后**不自动开始**）
 *   7. 进度区（阶段 + 百分比）
 *   8. 完成后「打开内容」跳回内容库
 *
 * ⚠️ 任务状态**不由本组件持有**（用户报过 bug：关闭页面再回来，大格子显示空闲、
 * 进度条却还在跑）。任务与编排都在 App 的 `fileJob` 里，本组件只渲染，
 * 所以卸载/重挂载都不会丢状态。
 */

// 任务类型与"总进度"的算法在 fileJobProgress.ts（纯函数，有单测）
import type { FileJob } from "./fileJobProgress";
import GlassSelect from "./GlassSelect";
import Icon from "./Icon";
export type { FileJob };

interface Props {
  onLog: (msg: string, kind?: "err" | "ok") => void;
  /** 打开某个内容（跳到内容页） */
  onOpen: (videoId: string) => void;
  /** 目标语言（来自设置，与录音/内容页共用） */
  targetLang: string;
  targetLangs: { code: string; label: string }[];
  onTargetLangChange: (code: string) => void;
  /** 关掉本页（回到主界面） */
  onClose: () => void;
  /** 链接处理交给 App（复用现有 smart_transcribe 链路） */
  onStartUrl: (url: string) => void;
  busyUrl: boolean;
  urlPhase: string;
  urlPct: number;
  /** 文件分析任务（App 持有） */
  job: FileJob | null;
  /**
   * 这条内容**当前**的名字（从内容库里按 sessionId 查出来的数据库标题）。
   * 为什么不用 job.title：那是导入那一刻的默认名（"文件分析 2026-09-22 12:33"），
   * 用户重命名后这里必须跟着变，否则看起来像"名字自己变回默认的了"。
   */
  jobTitle?: string;
  onStartJob: (path: string, fileName: string, sizeBytes: number) => void;
  onClearJob: () => void;
}

interface Picked {
  path: string;
  name: string;
  size: number;
}

/** 文件还没选时 size 是 0，这里要显示「—」而不是「0 B」（见 format.ts 的 zeroText 参数） */
const sizeText = (n: number) => fmtBytes(n, "—");

export default function FileAnalysisView({
  onLog,
  onOpen,
  targetLang,
  targetLangs,
  onTargetLangChange,
  onClose,
  onStartUrl,
  busyUrl,
  urlPhase,
  urlPct,
  job,
  jobTitle,
  onStartJob,
  onClearJob,
}: Props) {
  const [url, setUrl] = useState("");
  const [picked, setPicked] = useState<Picked | null>(null);
  const [dragging, setDragging] = useState(false);

  const langLabel = targetLangs.find((l) => l.code === targetLang)?.label ?? "中文";
  /** 有任务在处理中（含还没点「开始解析」但已选好文件的情况） */
  const busy = !!job?.running;
  /** 处理完成但还没打开（显示「打开内容」） */
  const finished = !!job && !job.running && !job.error && !!job.sessionId;

  // ---- 拖拽：Tauri 的 webview 拖放事件给出**绝对路径** ----
  useEffect(() => {
    // ⚠️ 这里的 .then 竞态和老写法一样：`un` 要等 Promise 兑现才有值，
    // 而 busy 一变这个 effect 就重建 —— 卸载早于兑现时旧监听器就漏了。
    // 用 dead 标记 + 兑现时自我取消兜住（与 listenSafe.ts 同一套手法）。
    let dead = false;
    let un: (() => void) | undefined;
    getCurrentWebview()
      .onDragDropEvent((e) => {
        if (dead) return;
        const p = e.payload;
        if (p.type === "over") {
          setDragging(true);
          return;
        }
        if (p.type === "drop") {
          setDragging(false);
          if (busy) {
            onLog("正在处理上一个文件，请等它结束再拖入新文件", "err");
            return;
          }
          const first = p.paths?.[0];
          if (!first) return;
          void takePath(first);
          return;
        }
        setDragging(false); // leave
      })
      .then((f) => {
        if (dead) f();
        else un = f;
      })
      .catch((err) => onLog(`拖拽不可用（仍可用「选择文件」）：${err}`, "err"));
    return () => {
      dead = true;
      un?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [busy]);

  /** 只记下文件信息（不开始解析——必须用户点「开始解析」） */
  const takePath = async (path: string) => {
    try {
      const st = await invoke<{ name: string; sizeBytes: number }>("probe_local_file", { path });
      setPicked({ path, name: st.name, size: st.sizeBytes });
      onClearJob(); // 换文件就清掉上一条任务的结果
      onLog(`已选择：${st.name}（${sizeText(st.sizeBytes)}）——点「开始解析」才会开始`);
    } catch (e) {
      onLog(`这个文件不能用：${e}`, "err");
    }
  };

  const chooseFile = async () => {
    if (busy) {
      onLog("正在处理上一个文件，请等它结束（避免重复提交、状态互相覆盖）", "err");
      return;
    }
    try {
      const p = await invoke<string>("pick_file", { title: "选择音频或视频文件" });
      if (!p) return;
      await takePath(p);
    } catch (e) {
      onLog(`选择文件失败：${e}`, "err");
    }
  };

  return (
    <div className="files-view">
      <div className="files-head">
        <h2 className="files-title">文件分析</h2>
        <button className="ghost small files-close" onClick={onClose} title="返回主界面（任务会继续跑）">
          ✕ 关闭
        </button>
      </div>
      <div className="settings-sub" style={{ marginBottom: 12 }}>
        把本机的音频/视频「移动」进项目目录后，本地转写 + 翻译 + AI 学习摘要。
        全程本地，不联网、不花钱（只有「章节/术语表/摘要/精讲」需要 API）。
      </div>

      {/* ① 拖拽区：处理中会变成"占用中"状态，并禁用拖拽/选择 */}
      <div
        className={`drop-zone ${dragging && !busy ? "over" : ""} ${busy ? "busy" : ""}`}
        onClick={chooseFile}
        title={busy ? "正在处理中，请等它结束" : "把文件拖到这里，或点击选择"}
      >
        {busy ? (
          <>
            <div className="drop-icon"><Icon name="clock" size={30} /></div>
            <div className="drop-main">
              正在处理：{job?.fileName}
            </div>
            <div className="drop-hint">
              {sizeText(job?.sizeBytes ?? 0)} · {job?.phase || "处理中…"}
              {/* 总进度：0→100 只走一遍，满了 = 转写 + 自动翻译 + 自动章节全部跑完 */}
              {job ? `　总进度 ${Math.floor(job.pct)}%` : ""}
              <br />
              处理中不能选择新文件（避免重复提交、状态互相覆盖）。可以点右上「✕ 关闭」，
              任务会在后台继续；再回到本页状态依然在这里。
            </div>
            <div className="drop-progress">
              <div className="drop-progress-fill" style={{ width: `${Math.max(3, job?.pct ?? 0)}%` }} />
            </div>
          </>
        ) : (
          <>
            <div className="drop-icon"><Icon name="upload" size={30} /></div>
            <div className="drop-main">
              {picked ? `已选择：${picked.name}` : "把音频 / 视频文件拖进来，或点下面的按钮选一个"}
            </div>
            <div className="drop-hint">
              支持 mp3 / wav / m4a / aac / flac / ogg / opus / wma / amr 等音频，
              以及 mp4 / mov / mkv / webm / avi 等视频（只取音轨）。
              <br />
              解不开的格式会自动内部转码再试一次；仍不行会提示你转码。
            </div>
            {picked && (
              <div className="drop-picked">
                <b>{picked.name}</b>
                <span>{sizeText(picked.size)}</span>
                <button
                  className="ghost small"
                  style={{ width: "auto" }}
                  onClick={(e) => {
                    e.stopPropagation();
                    setPicked(null);
                    onClearJob();
                  }}
                >
                  重新选择
                </button>
              </div>
            )}
            <button
              className="small"
              style={{ width: "auto" }}
              onClick={(e) => {
                e.stopPropagation();
                void chooseFile();
              }}
            >
              选择文件
            </button>
          </>
        )}
      </div>

      {/* ② 「开始解析」：选定文件后必须手点（用户明确要求不自动开始） */}
      {picked && !busy && !finished && (
        <div className="files-row">
          <button className="small" onClick={() => onStartJob(picked.path, picked.name, picked.size)}>
            开始解析
          </button>
          <span className="settings-note" style={{ margin: 0 }}>
            会先把文件「移动」到 <code>{`<项目根>\\媒体库\\<条目>\\`}</code>，
            原位置不再保留（跨盘会先复制并校验，失败则保留原文件）。
          </span>
        </div>
      )}

      {/* ③ 失败后可以重试（文件已被移走时给出明确指引） */}
      {job?.error && !busy && (
        <div className="warn-box" style={{ marginTop: 10 }}>
          上次处理失败：{job.error}
          <br />
          如果文件已经被移动进项目目录，可以在内容库里对它点右键 →「重新转写」；
          否则重新选一次文件即可。
        </div>
      )}

      {/* ④ 完成入口 */}
      {finished && (
        <div className="files-row">
          <button className="small" onClick={() => job?.sessionId && onOpen(job.sessionId)}>
            打开内容
          </button>
          <span className="settings-note" style={{ margin: 0 }}>
            已保存为「{jobTitle ?? job?.title}」，在内容库里可以看转写 / 译文 / 摘要 / 精讲
          </span>
        </div>
      )}

      {/* ⑤ 链接 */}
      <div className="files-sep">也可以用视频链接</div>
      <div className="files-url">
        <input
          className="url-input"
          placeholder="视频网页地址（https://…）"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && onStartUrl(url)}
          disabled={busyUrl}
        />
        <button onClick={() => onStartUrl(url)} disabled={busyUrl || !url.trim()}>
          {busyUrl ? "处理中…" : "开始"}
        </button>
      </div>
      {/* 用 yt-dlp 下载，必须提示只下有权下载的内容 */}
      <div className="settings-note files-url-note">{DOWNLOAD_RIGHTS_NOTE}</div>

      {/* ⑥ 目标语言：与录音/内容页/分析页共用同一份设置 */}
      <div className="files-row" style={{ marginTop: 14 }}>
        <span className="files-label">翻译为：</span>
        <GlassSelect
          className="settings-input"
          style={{ width: 180 }}
          value={targetLang}
          onChange={(e) => onTargetLangChange(e.target.value)}
        >
          {targetLangs.map((l) => (
            <option key={l.code} value={l.code}>
              {l.label}
            </option>
          ))}
        </GlassSelect>
        <span className="settings-note" style={{ margin: 0 }}>
          转写完成后按「设置 → 转写后自动翻译」自动翻成{langLabel}
        </span>
      </div>

      {/* ⑦ 链接处理进度（文件分析进度在大格子里，这里只管链接那条链路） */}
      {busyUrl && (
        <div className="progress-wrap" style={{ marginTop: 16 }}>
          <div className="progress-bar">
            <div className="progress-fill" style={{ width: `${urlPct}%` }} />
          </div>
          <div className="progress-text">{urlPhase || "正在处理链接…"}</div>
        </div>
      )}
    </div>
  );
}
