import { useCallback, useEffect, useState } from "react";
import { invoke } from "@tauri-apps/api/core";
import { fmtBytes } from "./format";
import ConfirmDialog from "./ConfirmDialog";

interface MediaUsage {
  video_id: string;
  title?: string;
  video_bytes: number;
  audio_bytes: number;
  has_video: boolean;
  has_audio: boolean;
  has_content: boolean;
}

interface StorageOverview {
  items: MediaUsage[];
  totalVideoBytes: number;
  totalAudioBytes: number;
  modelsBytes: number;
  subtitlesBytes: number;
  dbBytes: number;
  mediaDir: string;
}

interface Props {
  onLog: (msg: string, kind?: "err" | "ok") => void;
  /** 通知父组件刷新历史（删了内容之后） */
  onChanged: () => void;
}

/**
 * 存储管理页（2026-12-04 换装第 6 步：从侧栏底部的折叠浮层搬成独立页面，入口是侧栏「存储管理」）。
 *
 * 背景：用户实测反馈「万一以后视频多了我内存不就没了吗」——
 * 这个担忧是对的。视频下载是本项目唯一会持续增长的占用。
 *
 * 关键认知：**音频在转写完成后就没用了**（转写结果已入库，重开是读缓存），
 * 所以提供「清理音频」这个安全又高效的操作。
 */
export default function StoragePanel({ onLog, onChanged }: Props) {
  const [data, setData] = useState<StorageOverview | null>(null);
  const [busy, setBusy] = useState(false);
  // 2026-12-05 用户要求：「清理音频」和单条「删除」都先弹确认（原来点一下就删文件，删了找不回）
  const [askCleanup, setAskCleanup] = useState(false);
  const [askDelete, setAskDelete] = useState<MediaUsage | null>(null);

  const load = useCallback(async () => {
    try {
      setData(await invoke<StorageOverview>("storage_overview"));
    } catch (e) {
      onLog(`读取存储信息失败：${e}`, "err");
    }
  }, [onLog]);

  // 进页面就读一次（原来是侧栏浮层展开时才读）
  useEffect(() => {
    load();
  }, [load]);

  const totalMedia = (data?.totalVideoBytes ?? 0) + (data?.totalAudioBytes ?? 0);
  // 总占用要**把字幕/转写缓存也算进去**：后端一直在算 subtitlesBytes，
  // 但这里原来漏了它 —— 于是"存储占用"少报一块（转写 JSON 不小）。
  const totalAll =
    totalMedia + (data?.modelsBytes ?? 0) + (data?.dbBytes ?? 0) + (data?.subtitlesBytes ?? 0);

  const handleCleanupAudio = async () => {
    setBusy(true);
    try {
      const res = await invoke<{ removedFiles: number; freedBytes: number }>("cleanup_audio", {
        keepIds: [],
      });
      onLog(
        res.removedFiles > 0
          ? `已清理 ${res.removedFiles} 个音频文件，释放 ${fmtBytes(res.freedBytes)}（转写结果保留）`
          : "没有可清理的音频（未转写的内容会保留音频作为唯一副本）",
        "ok"
      );
      await load();
    } catch (e) {
      onLog(`清理失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  const handleDelete = async (item: MediaUsage) => {
    setBusy(true);
    try {
      await invoke("delete_content", { videoId: item.video_id });
      onLog(`已删除「${item.title ?? item.video_id}」的全部本地文件与记录`, "ok");
      await load();
      onChanged();
    } catch (e) {
      onLog(`删除失败：${e}`, "err");
    } finally {
      setBusy(false);
    }
  };

  // 五类占用：顺序 = 彩色条从左到右的顺序；颜色在 shell.css 的 .st-c1～.st-c5
  const cats = data
    ? [
        { key: "video", label: "视频", bytes: data.totalVideoBytes },
        { key: "audio", label: "音频", bytes: data.totalAudioBytes, note: "转写后即可清理" },
        { key: "models", label: "语音识别与翻译模型", bytes: data.modelsBytes },
        { key: "db", label: "字幕与译文（数据库）", bytes: data.dbBytes },
        { key: "subs", label: "转写 / 字幕缓存（文件）", bytes: data.subtitlesBytes },
      ]
    : [];

  return (
    <div className="storage-page">
      <h2 className="page-title">存储管理</h2>
      <div className="page-sub">视频、音频、模型和字幕在你电脑上占的空间。</div>

      <div className="group-label">存储占用</div>
      <div className="group-card">
        <div className="st-total">
          <span>总共</span>
          <b>{data ? fmtBytes(totalAll) : "…"}</b>
        </div>
        {data && totalAll > 0 && (
          <div className="st-bar" aria-hidden="true">
            {cats.map((c, i) =>
              c.bytes > 0 ? (
                <span key={c.key} className={`st-c${i + 1}`} style={{ flexGrow: c.bytes }} />
              ) : null
            )}
          </div>
        )}
        {cats.map((c, i) => (
          <div className="group-row" key={c.key}>
            <span className={`st-dot st-c${i + 1}`} />
            <span className="group-row-label">
              {c.label}
              {c.note && <span className="group-row-note">{c.note}</span>}
            </span>
            <span className="group-row-value">{fmtBytes(c.bytes)}</span>
          </div>
        ))}
      </div>

      <div className="group-label">整理</div>
      <div className="group-card">
        <button
          className="group-row group-action danger"
          onClick={() => setAskCleanup(true)}
          disabled={busy || !data || data.totalAudioBytes === 0}
          title="转写结果已存库，音频不再需要"
        >
          <span className="group-row-label">清理音频</span>
          <span className="group-row-value">{data ? fmtBytes(data.totalAudioBytes) : ""}</span>
        </button>
        <button
          className="group-row group-action"
          onClick={() =>
            void invoke("open_media_dir").catch((e) => onLog(`打开目录失败：${e}`, "err"))
          }
        >
          <span className="group-row-label">打开目录</span>
        </button>
        <button className="group-row group-action" onClick={load} disabled={busy}>
          <span className="group-row-label">刷新</span>
        </button>
      </div>

      {data && data.items.length > 0 && (
        <>
          <div className="group-label">按课程</div>
          <div className="group-card">
            {data.items.map((it) => (
              <div className="group-row" key={it.video_id}>
                <span className="group-row-label si-title" title={it.title ?? it.video_id}>
                  {it.title ?? it.video_id}
                </span>
                <span className="si-meta">
                  {it.has_video && <span className="pill">视频 {fmtBytes(it.video_bytes)}</span>}
                  {it.has_audio && <span className="pill">音频 {fmtBytes(it.audio_bytes)}</span>}
                  {!it.has_video && !it.has_audio && <span className="pill">仅记录</span>}
                </span>
                <button
                  className="si-del"
                  onClick={() => setAskDelete(it)}
                  disabled={busy}
                  title="删除这个内容的全部本地文件与记录"
                >
                  删除
                </button>
              </div>
            ))}
          </div>
        </>
      )}

      {askCleanup && data && (
        <ConfirmDialog
          spec={{
            body: `清理音频，释放 ${fmtBytes(data.totalAudioBytes)}？`,
            detail:
              "只删已经转写完的课程的音频文件，转写和译文都保留；还没转写的课程会保留音频。" +
              "删掉后就不能用这段音频重新转写了。",
            confirmText: "清理",
            cancelText: "取消",
            danger: true,
          }}
          onCancel={() => setAskCleanup(false)}
          onConfirm={() => {
            setAskCleanup(false);
            void handleCleanupAudio();
          }}
        />
      )}

      {askDelete && (
        <ConfirmDialog
          spec={{
            body: `删除「${askDelete.title ?? askDelete.video_id}」？`,
            detail: "这门课的视频、音频、转写、译文和 AI 对话记录都会永久删除，无法恢复。",
            confirmText: "确定删除",
            cancelText: "取消",
          }}
          onCancel={() => setAskDelete(null)}
          onConfirm={() => {
            const it = askDelete;
            setAskDelete(null);
            void handleDelete(it);
          }}
        />
      )}
    </div>
  );
}
