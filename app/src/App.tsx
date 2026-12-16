import { useEffect, useState, useCallback, useMemo, useRef } from "react";
import { invoke } from "@tauri-apps/api/core";
import { listenSafeEvent } from "./listenTauri";
import { setJobStage, type JobStage } from "./analysisJobs";
import VideoPlayer, { type PlayerCue } from "./VideoPlayer";
import LibraryPanel, { type HistoryRow } from "./LibraryPanel";
import SettingsView, { applyLook } from "./SettingsView";
import StoragePanel from "./StoragePanel";
import AnalysisPanel from "./AnalysisPanel";
import RecordFooter, { type RecordingState } from "./RecordFooter";
import { useLiveSubs } from "./useLiveTranscript";
import FileAnalysisView from "./FileAnalysisView";
import { type FileJob, settle, applyAsrProgress, applyRefineProgress } from "./fileJobProgress";
import { createListGuard } from "./historySync";
import WindowControls from "./WindowControls";
import { fmtBytes, fmtTime } from "./format";
import { DOWNLOAD_RIGHTS_NOTE } from "./legal";
import { ModelSetupPage, ModelSetupStrip, useModelSetup } from "./ModelSetup";

interface Cue {
  index: number;
  start_ms: number;
  end_ms: number;
  text: string;
}

/** 后端 transcribe::StartResult */
interface StartResult {
  video_id: string;
  title?: string;
  duration_sec?: number;
  webpage_url?: string;
  caption_lang?: string;
  caption_kind?: string;
  captions: Cue[];
  caption_translations: (string | null)[];
  caption_from_cache: boolean;
  transcript_lang?: string;
  transcript: Cue[];
  transcript_translations: (string | null)[];
  transcript_from_cache: boolean;
  transcript_done: boolean;
  /** 是否有精校稿（refined） */
  transcript_refined?: boolean;
  actions: string[];
}

interface AsrMessage {
  type: string;
  message?: string;
  stage?: string;
  pct?: number;
  /** 分块精校：本段在**文件内**的绝对结束位置（毫秒）—— 进度条靠它才能全程单调递增 */
  abs_end_ms?: number;
  /** 整份文件总长（毫秒）—— 文件分析总进度条的分母（见 fileJobProgress.ts） */
  file_ms?: number;
  language?: string;
  elapsed_sec?: number;
  speed_x?: number;
  segments?: number;
  done?: number;
  total?: number;
  detail?: string;
}

interface XlateStatus {
  captionTotal: number;
  captionTranslated: number;
  transcriptTotal: number;
  transcriptTranslated: number;
  modelInstalled: boolean;
  /**
   * 备选的另一个翻译模型目录是否也在（后端 `translation_status` 给）。
   * 为什么要它：2026-10-03 用户两次看到"翻译模型未安装"，其实是后端**写死检查 NLLB 目录**
   * （我们早已只发 m2m100）导致的误报 —— 现在两个目录都没有才算真缺。
   */
  fallbackInstalled?: boolean;
}

type Source = "caption" | "transcript";
type ViewMode = "text" | "player" | "settings" | "analysis" | "files" | "storage";

function fmtDuration(sec?: number): string {
  if (!sec) return "—";
  const m = Math.floor(sec / 60);
  return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分 ${Math.floor(sec % 60)} 秒`;
}

/** 没打开内容时复用同一份空数组：写 `[]` 会每次渲染都换新引用，让下游的 useMemo 全部失效 */
const NO_CUES: Cue[] = [];
const NO_TRANSLATIONS: (string | null)[] = [];

export default function App() {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [phase, setPhase] = useState("");
  const [pct, setPct] = useState(0);
  /**
   * 精校的"实时位置"（用户 2026-10-08：进度条不会走 + 想看还要多久）。
   * `ms` = 文件内已处理到的毫秒；`at` = 收到它的时刻；`rate` = 音频毫秒/秒（推进速度）。
   * **只用于显示**：断点续跑仍以数据库里的 `done_ms` 为准，绝不拿这个写库。
   */
  const [refineLive, setRefineLive] = useState<{ ms: number; at: number; rate: number } | null>(null);
  /** 进度诊断日志的限流时间戳（30 秒最多一行，免得刷屏） */
  const lastAbsLogRef = useRef(0);
  const [log, setLog] = useState<string[]>([]);
  const [result, setResult] = useState<StartResult | null>(null);
  const [source, setSource] = useState<Source>("caption");
  const [showZh, setShowZh] = useState(true);
  const [history, setHistory] = useState<HistoryRow[]>([]);
  const [xlating, setXlating] = useState(false);
  const [xlStatus, setXlStatus] = useState<XlateStatus | null>(null);
  const [view, setView] = useState<ViewMode>("text");
  const [videoPath, setVideoPath] = useState("");
  const [videoSize, setVideoSize] = useState(0);
  const [dlVideo, setDlVideo] = useState(false);
  /** 选中的麦克风：录音页与设置页共用，提升到 App 才不会切页丢状态 */
  const [device, setDevice] = useState<number | "">("");
  /** 全局录音状态（顶部栏、底部控制条、实时字幕条都用它） */
  const [recSt, setRecSt] = useState<RecordingState | null>(null);
  const [recBusy, setRecBusy] = useState(false);
  /** 底部日志控制台是否展开（默认折叠，出问题时再展开看现场） */
  const [logOpen, setLogOpen] = useState(false);
  /** 实时字幕（P6）：数据源在这里，显示位置在主内容区顶部 */
  const live = useLiveSubs(recSt?.session_id);
  /** 外部请求的跳转位置（章节/术语/摘要点击 → 播放器 seek） */
  const [seekMs, setSeekMs] = useState<number | null>(null);
  /** AI 是否可用（设置里配了 key 且开了总开关） */
  const [aiReady, setAiReady] = useState(false);

  /** 目标语言的中文名（与设置页、文件分析页共用同一份配置） */
  const [langLabel, setLangLabel] = useState("中文");
  /** 目标语言短码 + 可选清单（文件分析页的下拉要用） */
  const [targetLang, setTargetLang] = useState("zh");
  const [targetLangs, setTargetLangs] = useState<{ code: string; label: string }[]>([]);
  /** 「重新转写」进行中（内容页的补救按钮） */
  const [retrying, setRetrying] = useState(false);
  /**
   * 文件分析任务（**上提到 App**，用户 2026-09 报的问题）：
   *
   * 原来这份状态放在 FileAnalysisView 里，用户点「✕ 关闭」再回来时组件重新挂载、
   * 状态归零 → 大格子显示「拖入文件」的空闲态，而进度条还在跑（那部分走的是
   * App 里的全局事件）→ 界面自相矛盾，还会让人以为可以再传一个新文件。
   *
   * 现在任务状态与**编排逻辑**都在 App：页面卸载不影响它，回到页面就能看到
   * "正在处理 xxx、进度 xx%"，处理中也禁止再选文件。
   */
  // 复用 FileAnalysisView 的 FileJob 类型（原来是匿名重写一份 —— 两处定义会漂移）
  const [fileJob, setFileJob] = useState<FileJob | null>(null);
  /** 由 RecordFooter 注入的「结束录音」 */
  const stopRecordRef = useRef<(() => void) | null>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);

  /**
   * 当前打开的内容 id 的**镜像**，给事件回调读。
   *
   * 为什么需要它：自动翻译完成时要判断"翻译的是不是我正在看的这条录音"，
   * 原来是把判断写进 `setResult((cur) => ...)` 的更新函数里、顺手在里面发请求。
   * 更新函数必须是纯的 —— React StrictMode 下它会被调用两次，于是同一次翻译完成
   * 会**发两次 open_cached**（白跑一遍全量读取）。
   */
  const resultRef = useRef<StartResult | null>(null);
  useEffect(() => {
    resultRef.current = result;
  }, [result]);

  /**
   * 给 RecordFooter 的回调必须是**稳定引用**（useCallback，依赖为空）。
   *
   * 为什么：RecordFooter 的轮询 effect 依赖 `onRecordingChange`。以前这里传的是
   * 内联箭头函数 —— 每次 App 渲染都是新函数 → effect 拆了重建 → 立刻又 invoke 一次
   * `record_status` → 又 setRecSt（后端每次返回的是**新对象**，Object.is 拦不住）
   * → App 再渲染 …… 录音期间就变成一个自激的 IPC 循环（只受 IPC 往返速度限制，
   * 跟 500ms 的轮询间隔无关）。录音时机器本来就在跑 whisper，这个循环白烧 CPU。
   */
  const onRecordingChange = useCallback((st: RecordingState | null) => {
    setRecSt(st);
  }, []);

  const onControls = useCallback((c: { stop: () => void; busy: boolean }) => {
    stopRecordRef.current = c.stop;
    setRecBusy(c.busy);
  }, []);

  const pushLog = useCallback((line: string, kind?: "err" | "ok") => {
    const stamp = new Date().toLocaleTimeString("zh-CN", { hour12: false });
    const prefix = kind === "err" ? "[错误] " : kind === "ok" ? "[完成] " : "";
    setLog((prev) => [...prev.slice(-400), `${stamp} ${prefix}${line}`]);
    /**
     * 同时把这一行交给后端存进环形缓冲（用户 2026-10-08）：
     * 导出的日志包原来**只有 worker 日志**，排查"进度条不动"时看不到前端收到了什么 ❌。
     * fire-and-forget：存不下也不影响界面（失败静默）。
     */
    void invoke("push_app_log_ipc", { line: `${stamp} ${prefix}${line}` }).catch(() => {});
  }, []);

  /** 模型下载（null = 已经齐了） */
  const setup = useModelSetup(pushLog);
  const [setupSkipped, setSetupSkipped] = useState(false);

  /**
   * 内容列表的**过期响应闸门**（解决"改名莫名其妙变回默认名"）。
   *
   * 机制：每次发起 list_history 或做一次本地改动都换一张票；响应回来时票不是
   * 最新的就**丢掉**。为什么需要：改名后界面读的是数据库（新名字），但只要还有
   * 一个**改名之前发出**的 list_history 在飞，它回来时带着旧名字，就会把界面盖回去 ——
   * 用户看到的就是"刚改完是对的，切来切去又变回默认的录音文件名"。
   * 数据库里其实一直是对的（已在 data.db 里核实），错的只是这份过期响应。
   * 实现与理由见 src/historySync.ts（有独立的时序测试）。
   */
  // 用 useState 的惰性初始化只建**一个**闸门：写成 useRef(createListGuard()).current
  // 每次都白建一个新对象再扔掉（useRef 的初值参数每次渲染都会求值）。
  const [histGuard] = useState(createListGuard);

  const refreshHistory = useCallback(async () => {
    const ticket = histGuard.begin();
    try {
      const rows = await invoke<HistoryRow[]>("list_history");
      if (!histGuard.accept(ticket)) return; // 已有更新的请求/本地改动 → 这份是过期数据
      setHistory(rows);
    } catch {
      /* 首次启动可能还没建库 */
    }
  }, [histGuard]);

  /**
   * 本地改名：**立刻**改界面（不等任何往返），并把在飞的旧列表响应作废。
   * 数据库那边由 rename_content 负责；这里只保证界面马上是对的。
   */
  const applyTitleLocally = useCallback(
    (videoId: string, title: string) => {
      histGuard.invalidate(); // 作废所有在飞的 list_history（它们带的是旧名字）
      setHistory((cur) => cur.map((h) => (h.video_id === videoId ? { ...h, title } : h)));
    },
    [histGuard]
  );

  // ---------------------------------------------------------------------------
  // 实时字幕就地显示 + 精校（用户 2026-09：废弃悬浮窗，改到字幕列表里；精校要进度与重试）
  // ---------------------------------------------------------------------------

  /** 精校状态（后端权威：页切/重开都能恢复，不会"后台在跑、界面显示空闲"） */
  const [refine, setRefine] = useState<{
    phase: string;
    error: string;
    doneMs?: number;
    totalMs?: number;
    refineState?: string;
    /** 状态说明 / 暂停原因（"正在暂停：当前这一块跑完就停"、"因导入音频已冻结"…） */
    note?: string;
    /** 最后更新时间（用户要求"每个任务要显示最后更新时间"） */
    updatedAt?: string;
    /** 本进程是否真有活任务（区分"真在跑"与"库里残留 running"） */
    live?: boolean;
  } | null>(null);

  /** 字幕列表容器：实时内容自动跟随 + 用户上翻时给「回到最新」 */
  const subsRef = useRef<HTMLDivElement>(null);
  const [showJump, setShowJump] = useState(false);
  const atBottomRef = useRef(true);

  const scrollToLatest = useCallback(() => {
    const el = subsRef.current;
    if (el) el.scrollTop = el.scrollHeight;
    atBottomRef.current = true;
    setShowJump(false);
  }, []);

  const onSubsScroll = useCallback(() => {
    const el = subsRef.current;
    if (!el) return;
    const near = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
    atBottomRef.current = near;
    setShowJump(!near && !!recSt);
  }, [recSt]);

  /**
   * 拉一次精校状态。
   *
   * 2026-10-03（用户 bug①③）：界面按钮**只按这个返回值渲染**，不保留任何本地猜测 ——
   * 返回里的 `phase` 由后端以数据库状态机为准（`done` 就是完成，绝不会因为内存残留
   * 又变回"精校中"），所以"完成后还挂着暂停按钮"这类问题在数据源头被掐掉。
   */
  const refreshRefine = useCallback(async (videoId?: string) => {
    if (!videoId) {
      setRefine(null);
      return;
    }
    try {
      const r = await invoke<{
        phase: string;
        error: string;
        doneMs?: number;
        totalMs?: number;
        refineState?: string;
        note?: string;
        updatedAt?: string;
        live?: boolean;
      }>("refine_status", { videoId });
      setRefine(r.phase === "none" ? null : r);
    } catch {
      setRefine(null);
    }
  }, []);

  /**
   * 精校进行中时**每秒刷新一次状态**。
   *
   * 为什么要轮询（后端已经有 `refine://progress` 事件）：用户要求"点暂停后 1 秒内
   * UI 必须有明确反馈"，而暂停的关键状态变化（pausing → paused）发生在**块边界**，
   * 可能跟在一次事件之后；轮询是保证"界面永远不超过 1 秒落后于真实状态"的兜底。
   * 只有"活跃状态"才轮询（idle/done/none 停掉），不给空闲页面白耗电。
   */
  const refineActive =
    !!refine &&
    ["running", "pausing", "resuming", "paused", "frozen", "queued"].includes(refine.phase);
  useEffect(() => {
    const vid = result?.video_id;
    if (!vid || !refineActive) return;
    const t = setInterval(() => void refreshRefine(vid), 1000);
    return () => clearInterval(t);
  }, [result?.video_id, refineActive, refreshRefine]);

  /**
   * ③ 看门狗的**界面**那一半（用户 2026-10-08）：
   * 精校在跑、但**超过 3 分钟没有任何进度推进** → 往界面日志写一行原因提示。
   *
   * 为什么需要：日志里出现过"120 秒音频跑 74 分钟"（实时率 37×，被别的程序抢了资源 ❌），
   * 而用户当时只看到"进度条不动"，完全不知道为什么 ✅。
   * 每 5 分钟最多提示一次，避免刷屏。
   * ⚠️ 位置就写在 refine / refineLive / pushLog 声明之后（上次插错位置导致 tsc 报错）。
   */
  const lastStuckLogRef = useRef(0);
  useEffect(() => {
    const timer = window.setInterval(() => {
      if (refine?.phase !== "running" || !refineLive || !refineActive) return;
      const idleMs = Date.now() - refineLive.at;
      if (idleMs > 180_000 && Date.now() - lastStuckLogRef.current > 300_000) {
        lastStuckLogRef.current = Date.now();
        pushLog(
          `这台机器现在很忙：已 ${Math.round(idleMs / 60000)} 分钟没有新的解析进展，` +
            "可能是别的程序在抢 CPU/内存（也可以先点「暂停」让它停下来）",
          "err"
        );
      }
    }, 30_000);
    return () => window.clearInterval(timer);
  }, [refine?.phase, refineLive, refineActive, pushLog]);

  /** 暂停精校：立刻按后端返回的状态更新界面（不再靠本地猜"正在跑了"） */
  const pauseRefine = useCallback(
    async (videoId: string) => {
      try {
        const r = await invoke<{
          ok?: boolean;
          state?: string;
          doneMs?: number;
          reason?: string;
          stale?: boolean;
          alreadyPaused?: boolean;
        }>("pause_refine", { videoId });
        if (r?.ok === false) {
          // 例如"精校已完成"：明确提示，**不能无反应**（用户要求）
          pushLog(r.reason || "当前不需要暂停", "err");
        } else if (r?.alreadyPaused) {
          pushLog("这个任务已经是暂停状态了");
        } else if (r?.stale) {
          pushLog("这个任务当时没有在跑；已标记为「已暂停」，可点「继续」从断点接着跑");
        } else {
          pushLog("正在暂停：当前这一块跑完就停，进度会存下来（随时可以继续）");
        }
        await refreshRefine(videoId);
      } catch (e) {
        pushLog(`暂停失败：${e}`, "err");
        await refreshRefine(videoId);
      }
    },
    [pushLog, refreshRefine]
  );

  /** 继续精校：状态由后端写（resuming → running），界面不自己造 running */
  const resumeRefine = useCallback(
    async (videoId: string) => {
      try {
        await invoke("resume_refine", { videoId });
        pushLog("已从上次停下的位置继续精校…");
      } catch (e) {
        pushLog(`继续失败：${e}`, "err");
      }
      await refreshRefine(videoId);
    },
    [pushLog, refreshRefine]
  );

  /** 重新精校（失败后 / 已完成想重跑） */
  const retryRefine = useCallback(
    async (videoId: string) => {
      try {
        await invoke("refine_retry", { videoId });
        pushLog("已重新开始精校…");
      } catch (e) {
        pushLog(`重新精校失败：${e}`, "err");
      }
      await refreshRefine(videoId);
    },
    [pushLog, refreshRefine]
  );

  /**
   * 录音结束 → 实时稿**落库一次**（用户选择"只在结束时写"），然后刷新内容：
   * 列表从"内存里的实时行"切成库里的 realtime 稿（避免两份重复），
   * 等 turbo 精校完成再刷新成 refined 稿。
   */
  const lastSessionRef = useRef<string | undefined>(undefined);
  useEffect(() => {
    const sid = recSt?.session_id;
    if (sid) {
      lastSessionRef.current = sid;
      void refreshRefine(sid);
      return;
    }
    const ended = lastSessionRef.current;
    if (!ended) return;
    lastSessionRef.current = undefined;
    const segs = live.segs.map((s) => ({ index: s.index, start_ms: s.start_ms, text: s.text }));
    if (segs.length === 0) return;
    void (async () => {
      try {
        const r = await invoke<{ saved: boolean; segments: number; reason?: string }>(
          "save_live_transcript",
          { videoId: ended, segments: segs }
        );
        if (r.saved) {
          pushLog(`实时字幕已保存 ${r.segments} 段，稍后会自动校对一遍`, "ok");
        } else if (r.reason) {
          pushLog(`实时稿未入库：${r.reason}`);
        }
        live.clear();
        setResult(await invoke<StartResult>("open_cached", { videoId: ended }));
        void refreshRefine(ended);
      } catch (e) {
        pushLog(`保存实时稿失败（不影响精校）：${e}`, "err");
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recSt?.session_id]);

  /** 实时行变化时自动跟随（只在用户本来就在底部时） */
  useEffect(() => {
    if (!recSt) return;
    const el = subsRef.current;
    if (el && atBottomRef.current) el.scrollTop = el.scrollHeight;
  }, [live.segs.length, live.partial, recSt]);

  /** 转写/精校完成事件：刷新内容与精校状态 */
  useEffect(() => {
    const un = listenSafeEvent<{ videoId?: string; count?: number }>("transcribe://transcript", (e) => {
      const vid = e.payload?.videoId;
      if (vid && result?.video_id === vid) {
        void invoke<StartResult>("open_cached", { videoId: vid }).then(setResult);
      }
      void refreshRefine(vid);
    });
    return () => {
      un();
    };
  }, [refreshRefine, result?.video_id]);

  const refreshXlate = useCallback(async (videoId?: string) => {
    if (!videoId) return;
    try {
      setXlStatus(await invoke<XlateStatus>("translation_status", { videoId }));
    } catch {
      setXlStatus(null);
    }
  }, []);

  /** 查本地有没有已下载的视频（不发网络请求） */
  const refreshVideo = useCallback(async (videoId?: string) => {
    if (!videoId) {
      setVideoPath("");
      setVideoSize(0);
      return;
    }
    try {
      const st = await invoke<{ available: boolean; path?: string; sizeBytes?: number }>(
        "video_status",
        { videoId }
      );
      setVideoPath(st.available ? st.path ?? "" : "");
      setVideoSize(st.sizeBytes ?? 0);
    } catch {
      setVideoPath("");
      setVideoSize(0);
    }
  }, []);

  /**
   * 顶部「录音」按钮。
   *
   * ⚠️ 2026-09-27 修正（用户上课时发现功能被改掉了）：
   *   用户原话「原先点击录音就切换到录音文件页面、查看转写字幕和翻译的功能被改掉了，
   *   现在只能录音，看不到录音文件的实时字幕」。
   * 所以点「录音」开始之后**要切到这条录音自己的内容页**（`openHistory(session_id)`）：
   *   1. 后端 `record_start` 已经往库里登记了这条录音（标题占位「录音 <时间>」），
   *      所以 `open_cached` 立刻能打开，不是空页；
   *   2. 实时字幕就追加在这个列表末尾（见下面的 live.segs 渲染），译文也在同一行，
   *      于是"点了录音就能边录边看字"；
   *   3. `openHistory` 会把来源切到「本地转写」（新录音没有平台字幕）并按需刷新内容库。
   * 之前为了"不要跳到独立的录音页"把这句删掉了 —— 那个页确实不需要，
   * 但**内容页**是需要的：不切过去就只剩底部的计时条，看不到字。
   */
  const handleRecordButton = async () => {
    if (recSt) {
      // 正在录音 → 结束并保存（走 RecordFooter 的同一套逻辑，含自动转写）
      stopRecordRef.current?.();
      return;
    }
    setRecBusy(true);
    try {
      // record_start 返回的就是后端的完整 RecordingState（含 session_id），
      // 直接用它，计时器就能立刻知道"这是新一轮录音"并归零（Bug 3）。
      const st = await invoke<RecordingState>("record_start", {
        device: device === "" ? null : device,
        channels: 1,
      });
      setRecSt(st);
      pushLog(`录音已开始（${st.device}）`, "ok");
      void openHistory(st.session_id);
    } catch (e) {
      pushLog(`启动录音失败：${e}`, "err");
    } finally {
      setRecBusy(false);
    }
  };

  const handleDownloadVideo = async () => {    if (!result || dlVideo) return;
    setDlVideo(true);
    setPhase("正在下载视频（720p）…");
    try {
      const res = await invoke<{ path: string; sizeBytes: number }>("fetch_video", {
        videoId: result.video_id,
        url: result.webpage_url || "",
      });
      setVideoPath(res.path);
      setVideoSize(res.sizeBytes);
      setView("player");
      pushLog(
        `视频已就绪：${fmtBytes(res.sizeBytes)}。现在可以边看边对照字幕。`,
        "ok"
      );
    } catch (e) {
      pushLog(`下载视频失败：${e}`, "err");
    } finally {
      setDlVideo(false);
      setPhase("");
    }
  };

  useEffect(() => {
    refreshHistory();
  }, [refreshHistory]);

  /**
   * 读一次 AI 是否可用（设置里配了 key 且开了总开关）。
   *
   * 放在 App 层：内容页的「分析」要据此提示"去设置"，
   * 而不是让用户点了半天才报错。切视图时刷新，这样从设置页回来立刻生效。
   */
  useEffect(() => {
    const load = async () => {
      try {
        const s = await invoke<{
          aiEnabled: boolean;
          aiKeyConfigured: boolean;
          targetLang?: string;
          targetLangs?: { code: string; label: string }[];
          /** 外观：主题 system|light|dark（特效强度 2026-12-04 随玻璃一起删了） */
          theme?: string;

        }>("get_settings");
        setAiReady(!!s.aiEnabled && !!s.aiKeyConfigured);
        // 外观：启动即应用（tokens.css 按 data-theme 切换）
        applyLook(s.theme);
        const code = s.targetLang ?? "zh";
        setTargetLang(code);
        setTargetLangs(s.targetLangs ?? []);
        const hit = s.targetLangs?.find((l) => l.code === code);
        setLangLabel(hit?.label ?? "中文");
      } catch {
        setAiReady(false);
      }
    };
    void load();
  }, [view]);

  /**
   * 「转写后自动翻译」的进度反馈。
   *
   * 自动翻译在后端线程里跑（这样录音/文件分析/视频三条入口都能覆盖），
   * 前端只知道它开始了、结束了 —— 所以后端发 `translate://auto` 事件，
   * 这里据此点亮进度条并在完成后刷新当前内容（否则用户要手动重开才看到译文）。
   */
  useEffect(() => {
    const un = listenSafeEvent<{ videoId: string; phase: string; ok?: boolean; count?: number; error?: string }>(
      "translate://auto",
      async (e) => {
        const m = e.payload;
        // 文件分析的总进度：它启动的自动翻译跑完了才算这一步完成
        if (m.phase === "done") {
          setFileJob((j) =>
            j && j.running && j.sessionId === m.videoId
              ? settle({ ...j, translateDone: true, translateOk: !!m.ok, xl: 1 })
              : j
          );
        }
        if (m.phase === "start") {
          setXlating(true);
          setPhase("正在自动翻译（转写后自动翻译已开启）…");
          return;
        }
        setXlating(false);
        setPhase("");
        if (m.ok) {
          pushLog(`自动翻译完成：${m.count ?? 0} 段（已存库，重开瞬时载入）`, "ok");
        } else if (m.error) {
          pushLog(`自动翻译失败（不影响转写结果）：${m.error}`, "err");
        }
        // 如果翻译的正是当前打开的内容，就地刷新，让译文立刻出现
        // （用 resultRef 读当前录音，不做"在更新函数里发请求"那种副作用 —— 见 resultRef 的说明）
        if (resultRef.current?.video_id === m.videoId) {
          void invoke<StartResult>("open_cached", { videoId: m.videoId })
            .then(setResult)
            .catch(() => undefined);
        }
        refreshHistory();
      }
    );
    return () => {
      un();
    };
  }, [pushLog, refreshHistory]);

  /**
   * 文件分析总进度的另两路信号（见 fileJobProgress.ts）：
   *   · `analysis://auto`：后台自动章节跑完（成功或失败都发）；
   *   · `refine://progress`：精校每跑完一块报一次文件内位置（双语模式没有块内进度，靠它推进）。
   */
  useEffect(() => {
    const a = listenSafeEvent<{ videoId: string; kind: string; phase: string; ok?: boolean }>(
      "analysis://auto",
      (e) => {
        const m = e.payload;
        if (m.kind !== "chapters" || m.phase !== "done") return;
        setFileJob((j) =>
          j && j.running && j.sessionId === m.videoId
            ? settle({ ...j, chaptersDone: true, chaptersOk: !!m.ok })
            : j
        );
      }
    );
    const b = listenSafeEvent<{ video_id: string; done_ms: number; total_ms: number }>(
      "refine://progress",
      (e) => {
        const p = e.payload;
        setFileJob((j) => (j && j.running && j.sessionId === p.video_id ? applyRefineProgress(j, p) : j));
      }
    );
    return () => {
      a();
      b();
    };
  }, []);

  /**
   * 分析任务走到哪一步（`analysis://stage`：base 等底稿 / dup 等同一类 / run 调模型）。
   * 挂在 App 而不是分析面板：面板会重建，挂在那里切页面期间的事件会漏掉，回来显示的阶段就是旧的。
   */
  useEffect(
    () =>
      listenSafeEvent<{ videoId: string; kind: string; stage: JobStage }>("analysis://stage", (e) =>
        setJobStage(e.payload.videoId, e.payload.kind, e.payload.stage)
      ),
    []
  );

  /**
   * 文件分析任务：**整段编排放在 App**（不只是状态）。
   *
   * 这样"关闭页面 → 再回来"时任务照旧在跑、状态照旧在更新，回到页面看到的就是
   * 真实状态；同时转写进度（asr://message）也在这里落到 fileJob 上，
   * 保证大格子与进度条永远同步（用户明确要求"不允许一个跑一个空闲"）。
   */
  const startFileJob = useCallback(
    async (path: string, fileName: string, sizeBytes: number) => {
      if (fileJob?.running) {
        pushLog("已经有一个文件在处理中，请等它结束（避免重复提交）", "err");
        return;
      }
      // 总进度（0→100 只走一遍，全部后台步骤跑完才满）：见 fileJobProgress.ts
      setFileJob(settle({ fileName, sizeBytes, phase: "", pct: 0, running: true, stage: "copy" }));
      pushLog(`开始处理：${fileName}`);
      try {
        const imp = await invoke<{
          sessionId: string; title: string; path: string; fileName: string; sizeBytes: number; dir: string;
        }>("import_media_file", { path });
        setFileJob((j) =>
          j ? settle({ ...j, stage: "transcribe", pct: 3, sessionId: imp.sessionId, title: imp.title }) : j
        );
        // 2026-09-30 起不再移动/删除原文件（用户要求：中断时不能找不回音频）
        pushLog(`已复制到 ${imp.dir}（你的原文件仍在原处，App 不会删它）`, "ok");
        const r = await invoke<{
          segments: number;
          language?: string;
          followUps?: { translate: boolean; chapters: boolean };
        }>("transcribe_local_file", {
          sessionId: imp.sessionId,
          path: imp.path,
        });
        pushLog(`转写完成：${r.segments} 段，语种 ${r.language ?? "?"}`, "ok");
        // 转写完 ≠ 全部完成：后台的自动翻译 / 自动章节跑完（各自的 done 事件）才到 100%
        setFileJob((j) =>
          j
            ? settle({
                ...j,
                stage: "followups",
                segments: r.segments,
                follow: r.followUps ?? { translate: false, chapters: false },
              })
            : j
        );
        refreshHistory();
      } catch (e) {
        pushLog(`文件分析失败：${e}`, "err");
        // 失败/中断 → 状态复位成可用（但保留文件名，方便用户重试）
        setFileJob((j) => (j ? { ...j, running: false, stage: undefined, phase: "", pct: 0, error: String(e) } : j));
      }
    },
    [fileJob?.running, pushLog, refreshHistory]
  );

  /** 清空文件分析任务（用户点「重新选择」或处理完后） */
  const clearFileJob = useCallback(() => setFileJob(null), []);

  /**
   * 布局自检（仅测试用）：把关键元素的宽度报给后端 stderr。
   *
   * 为什么需要：截图与 UI Automation 在当前环境下给出的几何信息不可靠
   * （窗口位置/缩放导致偏移），而"内容是否比窗口宽"这个判断
   * **只有页面自己量得准** —— documentElement.clientWidth 与元素
   * getBoundingClientRect().right 是权威值。
   */
  useEffect(() => {
    const t = window.setTimeout(() => {      try {
        const doc = document.documentElement;
        const lines: string[] = [
          `viewport=${doc.clientWidth}x${doc.clientHeight} ` +
            `scrollW=${doc.scrollWidth} bodyScrollW=${document.body.scrollWidth}`,
        ];
        const pick = (sel: string, label: string) => {
          const el = document.querySelector(sel) as HTMLElement | null;
          if (!el) {
            lines.push(`${label}: (not found)`);
            return;
          }
          const r = el.getBoundingClientRect();
          lines.push(
            `${label}: left=${Math.round(r.left)} right=${Math.round(r.right)} ` +
              `w=${Math.round(r.width)} h=${Math.round(r.height)} scrollW=${el.scrollWidth}`
          );
        };
        pick(".content", "content");
        pick(".settings-split", "settings-split");
        pick(".settings-nav", "settings-nav");
        pick(".settings-body", "settings-body");
        pick(".settings-nav .nav-item.on", "settings-nav-on");
        // 左右分栏是否真的并排 / 是否溢出（窄窗口时会变上下排列）
        const split = document.querySelector(".settings-split") as HTMLElement | null;
        const nav = document.querySelector(".settings-nav") as HTMLElement | null;
        const sbody = document.querySelector(".settings-body") as HTMLElement | null;
        if (split && nav && sbody) {
          const dir = getComputedStyle(split).flexDirection;
          const nr = nav.getBoundingClientRect();
          const br = sbody.getBoundingClientRect();
          lines.push(
            `settings-layout: dir=${dir} nav=(${Math.round(nr.width)}x${Math.round(
              nr.height
            )}) body=(${Math.round(br.width)}x${Math.round(br.height)}) ` +
              `bodyRight=${Math.round(br.right)} contentRight=${Math.round(
                (document.querySelector(".content") as HTMLElement)?.getBoundingClientRect().right ?? 0
              )} navItems=${nav.querySelectorAll(".nav-item").length}`
          );
        }
        pick(".video-head", "video-head");
        pick(".analysis", "analysis");
        pick(".analysis-head", "analysis-head");
        pick(".analysis-head button", "analysis-gen-button");
        pick(".log", "log");
        // 分析正文（术语表表格最可能在这里横向溢出）
        pick(".analysis-body", "analysis-body");
        // 覆盖反馈框的尺寸（用户要求"改小一点"，改前后用同一套字段量）
        pick(".coverage", "coverage");
        pick(".coverage-head", "coverage-head");
        pick(".coverage-list", "coverage-list");
        pick(".coverage-list .st-chip", "coverage-chip");
        // 逐个列出覆盖清单的子项：找出是谁把这一行撑开/撑高
        const covList = document.querySelector(".coverage-list") as HTMLElement | null;
        if (covList) {
          const cs = getComputedStyle(covList);
          lines.push(
            `coverage-list-style: display=${cs.display} wrap=${cs.flexWrap} gap=${cs.gap} ` +
              `justify=${cs.justifyContent} align=${cs.alignItems} children=${covList.children.length}`
          );
          Array.from(covList.children).forEach((c, i) => {
            const el = c as HTMLElement;
            const r = el.getBoundingClientRect();
            const ccs = getComputedStyle(el);
            lines.push(
              `  cov${i} <${el.tagName.toLowerCase()} class="${el.className}"> ` +
                `w=${Math.round(r.width)} h=${Math.round(r.height)} ` +
                `flex=${ccs.flexGrow}/${ccs.flexShrink}/${ccs.flexBasis} text="${(
                  el.textContent || ""
                ).slice(0, 16)}"`
            );
          });
        }
        pick(".analysis-meta", "analysis-meta");
        const body = document.querySelector(".analysis-body") as HTMLElement | null;
        if (body) {
          lines.push(
            `body: clientW=${body.clientWidth} scrollW=${body.scrollWidth} ` +
              `overflowX=${getComputedStyle(body).overflowX}`
          );
          const tbl = body.querySelector("table") as HTMLElement | null;
          if (tbl) {
            const tr = tbl.getBoundingClientRect();
            lines.push(
              `table: w=${Math.round(tr.width)} scrollW=${tbl.scrollWidth} ` +
                `rows=${tbl.querySelectorAll("tbody tr").length}`
            );
          }
          // 找出正文里超出可视宽度的元素（真实溢出源）
          const over: string[] = [];
          body.querySelectorAll("*").forEach((n) => {
            const el = n as HTMLElement;
            const r = el.getBoundingClientRect();
            if (r.right > body.getBoundingClientRect().right + 1) {
              over.push(
                `${el.tagName.toLowerCase()}.${(el.className || "").toString().slice(0, 18)}` +
                  `(right=${Math.round(r.right)})`
              );
            }
          });
          lines.push(`overflowing-in-body: ${over.length ? over.slice(0, 5).join(",") : "none"}`);
        }
        // 逐个列出分析头部的子项，找出是谁把宽度撑出去的
        const head = document.querySelector(".analysis-head") as HTMLElement | null;
        if (head) {
          const cs = getComputedStyle(head);
          lines.push(
            `head-style: wrap=${cs.flexWrap} overflow=${cs.overflowX} display=${cs.display}`
          );
          Array.from(head.children).forEach((c, i) => {
            const el = c as HTMLElement;
            const r = el.getBoundingClientRect();
            const ccs = getComputedStyle(el);
            lines.push(
              `  child${i} <${el.tagName.toLowerCase()} class="${el.className}"> ` +
                `left=${Math.round(r.left)} w=${Math.round(r.width)} ` +
                `flex=${ccs.flexGrow}/${ccs.flexShrink}/${ccs.flexBasis} ` +
                `text="${(el.textContent || "").slice(0, 12)}"`
            );
          });
        }
        lines.push(
          `overflow: content=${(document.querySelector(".content") as HTMLElement)?.scrollWidth} ` +
            `vs viewport=${doc.clientWidth}`
        );
        void invoke("report_layout", { line: lines.join(" | ") });
      } catch {
        /* 忽略 */
      }
    }, 1500);
    return () => window.clearTimeout(t);
  }, [view, result?.video_id]);

  useEffect(() => {
    if (result) {
      refreshXlate(result.video_id);
      refreshVideo(result.video_id);
      setView((v) => (v === "player" && !videoPath ? "text" : v));
    }
  }, [result, refreshXlate, refreshVideo]);

  useEffect(() => {
    if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [log]);

  useEffect(() => {
    if (endRef.current) endRef.current.scrollIntoView({ block: "end" });
  }, [result?.transcript.length]);

  useEffect(() => {
    const a = listenSafeEvent<string>("extract://log", (e) => pushLog(e.payload));
    const b = listenSafeEvent<string>("extract://error", (e) => pushLog(e.payload, "err"));
    const c = listenSafeEvent<string>("asr://log", (e) => pushLog(e.payload));
    return () => {
      a();
      b();
      c();
    };
  }, [pushLog]);

  // whisper / 翻译 进度
  useEffect(() => {
    const un = listenSafeEvent<AsrMessage>("asr://message", (e) => {
      const m = e.payload;
      if (m.type === "progress") {
        // 文件分析正在跑时，换算成**总进度**（不能直接用 m.pct：那是块内百分比，
        // 每块都从 0 涨到 100 —— 用户 2026-10-14 报的"满一下又归零"就是它）
        setFileJob((j) => (j && j.running ? applyAsrProgress(j, m) : j));
        if (m.stage === "translating") {
          setPhase(`翻译中 ${m.done ?? 0}/${m.total ?? 0}`);
          if (typeof m.pct === "number") setPct(m.pct);
          return;
        }
        /**
         * 分块精校的进度（用户 2026-10-08 报「进度条不会走」）。
         *
         * 问题：worker 在分块路径里报的 `pct` 是**块内**百分比 —— 每一块都从 0 涨到 100，
         * 所以进度条会来回跳，看着像"不动"甚至"倒退" ❌。
         * 改法：worker 现在同时给出 `abs_end_ms`（**文件内绝对位置**）→ 用它除以本内容
         * 总时长，得到全程**单调递增**的百分比 ✅；顺便记录推进速度，"还要多久"要靠它。
         */
        const absMs = typeof m.abs_end_ms === "number" ? m.abs_end_ms : null;
        /**
         * 诊断（用户 2026-10-08 "进度条还是看不见"）：把这条链路上的事实写进界面日志，
         * 限流 30 秒一行 —— 这样下次出问题，看日志就知道是"worker 没发"还是"前端没收到"，
         * 不用再靠猜 ✅。
         */
        if (absMs !== null) {
          const now = Date.now();
          if (now - lastAbsLogRef.current > 30_000) {
            lastAbsLogRef.current = now;
            pushLog(`[进度] 收到文件内位置 ${Math.round(absMs / 1000)}s（进度条应随之前进）`, "ok");
          }
        } else if (m.stage === "transcribing" && typeof m.pct === "number") {
          const now = Date.now();
          if (now - lastAbsLogRef.current > 30_000) {
            lastAbsLogRef.current = now;
            pushLog("[进度] 这一条进度没带文件内位置（旧的 worker？进度条只能按块跳）", "err");
          }
        }
        const totalMs = (result?.duration_sec ?? 0) * 1000;
        if (absMs !== null && totalMs > 0) {
          const absPct = Math.max(0, Math.min(99.5, (absMs / totalMs) * 100));
          setPct(absPct);
          setRefineLive((prev) => {
            const at = Date.now();
            let rate = prev?.rate ?? 0;
            // 速度 = 两次采样之间推进了多少音频 ÷ 花了多少秒（只在真的推进时更新）
            if (prev && at > prev.at && absMs > prev.ms) {
              rate = (absMs - prev.ms) / ((at - prev.at) / 1000);
            }
            return { ms: absMs, at, rate };
          });
          if (m.message) setPhase(m.message);
          return;
        }
        if (typeof m.pct === "number") setPct(m.pct);
        if (m.message) setPhase(m.message);
      } else if (m.type === "done") {
        pushLog(`转写完成：${m.segments} 段，耗时 ${m.elapsed_sec?.toFixed(1)}s（${m.speed_x}× 实时）`, "ok");
      } else if (m.type === "error" || m.type === "fatal") {
        pushLog(m.message ?? "worker 报错", "err");
        if (m.detail) pushLog(m.detail, "err");
      }
    });
    return () => {
      un();
    };
  }, [pushLog]);

  useEffect(() => {
    const a = listenSafeEvent<{ count: number }>("transcribe://captions", (e) => {
      pushLog(`平台字幕已就绪：${e.payload.count} 条，可立即阅读`, "ok");
      setSource("caption");
    });
    const b = listenSafeEvent<{ videoId: string; ok: boolean; count?: number; error?: string }>(
      "transcribe://transcript",
      async (e) => {
        setBusy(false);
        setPhase("");
        if (!e.payload.ok) {
          pushLog(`本地转写失败：${e.payload.error}`, "err");
          return;
        }
        pushLog(`本地转写完成并已入库：${e.payload.count} 段（下次打开瞬时载入）`, "ok");
        try {
          const cached = await invoke<StartResult>("open_cached", { videoId: e.payload.videoId });
          setResult(cached);
        } catch (err) {
          pushLog(`读取转写结果失败：${err}`, "err");
        }
        refreshHistory();
      }
    );
    return () => {
      a();
      b();
    };
  }, [pushLog, refreshHistory]);

  const handleStart = async () => {
    const trimmed = url.trim();
    if (!trimmed || busy) return;
    setBusy(true);
    setPct(0);
    setResult(null);
    setPhase("正在检查缓存…");
    pushLog(`开始处理：${trimmed}`);
    try {
      const res = await invoke<StartResult>("smart_transcribe", { url: trimmed });
      setResult(res);
      res.actions.forEach((a) => pushLog(a));
      if (res.captions.length > 0) setSource("caption");
      else if (res.transcript.length > 0) setSource("transcript");

      if (res.transcript_done) {
        setBusy(false);
        setPhase("");
        pushLog("✓ 全部命中缓存，未联网、未重新转写", "ok");
      } else {
        setPhase("正在转成文字…");
      }
      refreshHistory();
    } catch (e) {
      setBusy(false);
      setPhase("");
      pushLog(String(e), "err");
    }
  };

  const handleTranslate = async (force = false) => {
    if (!result || xlating) return;
    setXlating(true);
    setPct(0);
    setPhase("正在翻译…");
    try {
      const res = await invoke<{ count: number; from_cache: boolean; source_lang: string; elapsed_sec: number }>(
        "translate_article",
        { videoId: result.video_id, sourceKind: source, force }
      );
      pushLog(
        res.from_cache
          ? `译文命中缓存：${res.count} 段（未重新翻译）`
          : `翻译完成：${res.count} 段，${res.source_lang} → 中文，耗时 ${res.elapsed_sec.toFixed(1)}s`,
        "ok"
      );
      // 重新读库刷新译文
      const cached = await invoke<StartResult>("open_cached", { videoId: result.video_id });
      setResult(cached);
      setShowZh(true);
      refreshXlate(result.video_id);
    } catch (e) {
      pushLog(String(e), "err");
    } finally {
      setXlating(false);
      setPhase("");
    }
  };

  const openHistory = async (videoId: string) => {
    try {
      const res = await invoke<StartResult>("open_cached", { videoId });
      setResult(res);
      setSource(res.captions.length > 0 ? "caption" : "transcript");
      setView("text");
      // 打开内容时也要拉一次精校状态：否则"上次暂停的精校"在这个页面上
      // 看不到「继续」按钮（2026-09-30 截图验证时发现：只有录音结束/转写事件才刷）。
      void refreshRefine(videoId);
      pushLog(`打开缓存：${res.captions.length} 条字幕 / ${res.transcript.length} 段转写（0 网络）`, "ok");
      refreshHistory();
    } catch (e) {
      pushLog(String(e), "err");
    }
  };

  /**
   * 「没听懂」标记（用户 2026-09 要求：自己标记不懂的地方，再让 AI 归纳）。
   *
   * 只对**本地转写**生效：平台字幕存在另一张表（caption_cues），
   * 没有与转写一致且稳定的段号，第一版不做（宁缺勿错标）。
   */
  const [marks, setMarks] = useState<Set<number>>(new Set());
  /** 只看标记过的行 */
  const [onlyMarks, setOnlyMarks] = useState(false);

  const refreshMarks = useCallback(async (videoId?: string) => {
    if (!videoId) {
      setMarks(new Set());
      return;
    }
    try {
      const rows = await invoke<{ seg_index: number }[]>("list_marks", { videoId });
      setMarks(new Set(rows.map((r) => r.seg_index)));
    } catch {
      setMarks(new Set());
    }
  }, []);

  /** 换内容就重新读标记（标记跟着内容走） */
  useEffect(() => {
    void refreshMarks(result?.video_id);
  }, [result?.video_id, refreshMarks]);

  /**
   * 切换一段的标记。**先改界面再落库**（点一下必须立刻有反馈，不能等往返），
   * 失败时用 refreshMarks 拉回真实状态，并把原因打进日志。
   */
  const toggleMark = useCallback(
    async (segIndex: number) => {
      if (!result) return;
      const want = !marks.has(segIndex);
      setMarks((cur) => {
        const n = new Set(cur);
        if (want) n.add(segIndex);
        else n.delete(segIndex);
        return n;
      });
      try {
        await invoke("set_mark", {
          videoId: result.video_id,
          segIndex,
          source: "refined",
          marked: want,
        });
      } catch (e) {
        pushLog(`标记失败：${e}`, "err");
        void refreshMarks(result.video_id);
      }
    },
    [marks, result, pushLog, refreshMarks]
  );

  const clearAllMarks = useCallback(async () => {
    if (!result) return;
    try {
      const n = await invoke<number>("clear_marks", { videoId: result.video_id });
      setMarks(new Set());
      setOnlyMarks(false);
      pushLog(`已清空 ${n} 处标记`, "ok");
    } catch (e) {
      pushLog(`清空标记失败：${e}`, "err");
    }
  }, [result, pushLog]);

  const cues = result ? (source === "caption" ? result.captions : result.transcript) : NO_CUES;
  const translations = result
    ? source === "caption"
      ? result.caption_translations
      : result.transcript_translations
    : NO_TRANSLATIONS;

  /** 合并原文+译文，给播放器用。
      必须 memo：每次渲染都新建数组的话，播放器那边的 effect（按 cues 变化重算）
      会每渲染一次就跑一遍 —— 转写几千行时那是实打实的卡顿。 */
  const playerCues: PlayerCue[] = useMemo(
    () =>
      cues.map((c) => ({
        index: c.index,
        start_ms: c.start_ms,
        end_ms: c.end_ms,
        text: c.text,
        translation: translations[c.index] ?? null,
      })),
    [cues, translations]
  );
  const translatedCount = translations.filter(Boolean).length;
  const hasTranslation = translatedCount > 0;
  const curTotal = source === "caption" ? result?.captions.length ?? 0 : result?.transcript.length ?? 0;

  /** 录音中有实时内容（决定列表显示占位还是实时行） */
  const hasLive = !!recSt && (live.segs.length > 0 || !!live.partial);

  const kindLabel = (k?: string) => (k === "manual" ? "人工字幕" : k === "auto" ? "自动生成" : "字幕");

  // 首次启动：模型没齐就先显示下载页（可以跳过，跳过后顶栏下面留一条进度）
  if (setup && !setupSkipped) {
    return (
      <div className="app">
        <div className="topbar topbar-min" data-tauri-drag-region>
          <span className="topbar-spacer" data-tauri-drag-region />
          <WindowControls />
        </div>
        <ModelSetupPage st={setup} onSkip={() => setSetupSkipped(true)} />
      </div>
    );
  }

  return (
    <div className="app">
      <div className="main">
        <div className="sidebar">
          <LibraryPanel
            items={history}
            activeId={result?.video_id}
            onOpen={openHistory}
            onLog={pushLog}
            onChanged={refreshHistory}
            onRetitle={applyTitleLocally}
            onOpenSettings={() => setView(view === "settings" ? "text" : "settings")}
            settingsActive={view === "settings"}
            onOpenStorage={() => setView(view === "storage" ? "text" : "storage")}
            storageActive={view === "storage"}
          />
        </div>

        <div className="main-col">
          {/* 顶栏兼当窗口标题栏（系统标题栏已关，见 WindowControls）：
              data-tauri-drag-region 只对元素自身生效，所以顶栏、空白都要标上，按钮不标。
              2026-12-04 换装：顶栏只占右边这一列（侧栏从窗口顶部通到底，程序名挪进侧栏顶上，那里也能拖动）。 */}
          <div className="topbar" data-tauri-drag-region>
            <span className="topbar-spacer" data-tauri-drag-region />
            {/* 原来的「粘贴视频链接 + 开始」搬进了「文件分析」页（用户 2026-09 指定） */}
            <button
              className={view === "files" ? "" : "ghost"}
              onClick={() => setView(view === "files" ? "text" : "files")}
              title="拖入本机音频/视频做分析，或粘贴视频链接"
            >
              文件分析
            </button>
            <button
              className={recSt ? "" : "ghost"}
              onClick={handleRecordButton}
              disabled={recBusy}
              title={
                recSt
                  ? "正在录音：点这里结束录音并保存（下方控制条可暂停/取消）"
                  : "开始录音，边录边出字幕"
              }
            >
              {recSt ? "结束录音" : "录音"}
            </button>
            <WindowControls />
          </div>
          {setup && <ModelSetupStrip st={setup} onOpen={() => setSetupSkipped(false)} />}

        <div className="content">
          {/* 实时字幕**不再有悬浮窗**（用户 2026-09：悬浮窗设计有问题，废弃）。
              实时内容改为直接追加到下面的字幕列表里，与静态字幕同一套行样式；
              麦克风电平与"没声音"提示迁到下方录音控制条（RecordFooter）。 */}
          {view === "files" ? (
            <FileAnalysisView
              onLog={pushLog}
              onOpen={(vid) => {
                setView("text");
                void openHistory(vid);
              }}
              targetLang={targetLang}
              targetLangs={targetLangs}
              onTargetLangChange={async (code) => {
                try {
                  await invoke("set_setting", { key: "targetLang", value: code });
                  const hit = targetLangs.find((l) => l.code === code);
                  setLangLabel(hit?.label ?? code);
                  setTargetLang(code);
                  pushLog(`目标语言已设为${hit?.label ?? code}`, "ok");
                } catch (e) {
                  pushLog(`设置目标语言失败：${e}`, "err");
                }
              }}
              onClose={() => setView("text")}
              onStartUrl={(u) => {
                setUrl(u);
                void handleStart();
              }}
              busyUrl={busy}
              urlPhase={phase}
              urlPct={pct}
              job={fileJob}
              /* 「已保存为「…」」要显示**当前**名字：
                 job.title 是导入那一刻的默认名（文件分析 2026-09-22 12:33），
                 用户在内容库里改名后，这一页如果还显示旧名字，就会让人以为
                 "切个页面名字又变回默认的录音文件名了"（用户 2026-09 报的现象之一）。 */
              jobTitle={
                history.find((h) => h.video_id === fileJob?.sessionId)?.title ?? fileJob?.title
              }
              onStartJob={(path, name, size) => void startFileJob(path, name, size)}
              onClearJob={clearFileJob}
            />
          ) : view === "storage" ? (
            <StoragePanel onLog={pushLog} onChanged={refreshHistory} />
          ) : view === "settings" ? (
            <SettingsView
              onLog={pushLog}
              device={device}
              onDeviceChange={setDevice}
              recording={recSt != null}
            />
          ) : !result ? (
            <div className="empty">
              <div className="big">↓</div>
              <div>点顶部「文件分析」导入音频、视频或视频链接</div>
              <div style={{ fontSize: 12, opacity: 0.65, marginTop: 8, maxWidth: 480, lineHeight: 1.8 }}>
                {/* 2026-10-19：标清楚哪些免费、哪些要用户自己的 API Key。
                    2026-10-20 用户：不出现 whisper / M2M100 这类模型名、"永久缓存"这类说法，只讲用户能得到什么。 */}
                上课录音 → <b>点顶部「录音」，边录边出字幕</b><span className="cost-tag free">免费 · 本地运行</span>
                <br />
                视频自带字幕 → <b>几秒就能看</b><span className="cost-tag free">免费 · 本地运行</span>
                <br />
                没有字幕 → <b>在你电脑上自动转成文字</b><span className="cost-tag free">免费 · 本地运行</span>
                <br />
                翻译成中文 → <b>翻一次就一直保存</b><span className="cost-tag free">免费 · 本地运行</span>
                <br />
                打开过的内容 → <b>下次直接打开，不用重新处理</b>
                <br />
                {/* 2026-10-20 用户：不限定 DeepSeek（设置里能选十几家服务商），只是推荐 */}
                AI 整理（章节 / 摘要 / 精讲 / 知识点 / 对话）→ <b>需要你自己的 AI 服务 API Key（推荐 DeepSeek）</b>
                <span className="cost-tag key">需 API Key · 自行充值</span>
                {recSt && (
                  <>
                    <br />
                    <br />
                    <span style={{ color: "var(--ok)" }}>
                      ● 正在录音…计时与控制条在窗口底部（可暂停 / 结束 / 取消）
                    </span>
                  </>
                )}
              </div>
            </div>
          ) : (
            <>
              <div className="video-head">
                <div className="vt">{result.title ?? result.video_id}</div>
                <div className="vm">
                  {result.duration_sec ? <span>{fmtDuration(result.duration_sec)}</span> : null}
                  <span className={`badge ${result.captions.length ? "ok" : ""}`}>
                    平台字幕 {result.captions.length}
                    {result.caption_from_cache ? "（缓存）" : ""}
                  </span>
                  <span className={`badge ${result.transcript.length ? "ok" : ""}`}>
                    本地转写 {result.transcript.length}
                    {/* 用户要求：未精校时保持「（缓存）」，精校完成后改「（精校）」，
                        不能让用户误以为缓存版就是最终结果 */}
                    {result.transcript_refined
                      ? "（精校）"
                      : result.transcript_done
                      ? "（缓存）"
                      : "（进行中）"}
                  </span>
                  {/* 精校状态与按钮：**完全由后端状态机驱动**（用户 2026-10-03 的 bug①③）。
                      规则（每条都对应验收标准）：
                        running  → 「精校中」+ 暂停
                        pausing  → 「正在暂停…」+ 按钮禁用（防重复点击）
                        resuming → 「继续中…」+ 按钮禁用
                        paused   → 「已暂停 mm:ss / 总长」+ 继续
                        frozen   → 「因导入音频已冻结」+ 继续精校（导入结束会自动继续）
                        queued   → 「排队中」+ 取消排队
                        failed   → ⚠ 原因 + 重新精校
                        done     → **不显示暂停/继续**（只有完成态操作），绝不残留 */}
                  {refine?.phase === "running" && (
                    <span
                      className="refine-run"
                      title={
                        refine.note ||
                        "精校按分块跑：点暂停后，当前这一块跑完就停（最长约半分钟），工作进程立刻空出来给下一节课的录音。进度会存进数据库。"
                      }
                    >
                      精校中
                      {/* 进度条 + "第几块 / 还要多久"（用户 2026-10-08）：分块精校以前每块
                          只跳一次（遇到慢块就一动不动）；现在按 worker 报的文件内绝对位置
                          平滑推进，并用实测推进速度估个剩余时间。没有采样时不显示，
                          绝不编一个假数字出来。 */}

                      {refineLive && result.duration_sec ? (
                        <span className="refine-pct" title="按工作进程回报的文件内位置实时估算">
                          {Math.floor((refineLive.ms / (result.duration_sec * 1000)) * 100)}%
                          {" · 第 "}
                          {/* 块号按默认块长 120 秒估（refine::chunk_ms 的默认值）；改了块长这里会略有偏差，不影响进度条 */}
                          {Math.floor(refineLive.ms / 120000) + 1}
                          {"/"}
                          {Math.max(1, Math.ceil((result.duration_sec * 1000) / 120000))}
                          {" 块"}
                          {refineLive.rate > 0
                            ? ` · 预计还需 ${Math.max(
                                1,
                                Math.round(
                                  (result.duration_sec * 1000 - refineLive.ms) / refineLive.rate / 60
                                )
                              )} 分钟`
                            : ""}
                        </span>
                      ) : null}
                      <button className="plain-btn" onClick={() => void pauseRefine(result.video_id)}>
                        暂停
                      </button>
                    </span>
                  )}
                  {refine?.phase === "pausing" && (
                    <span className="refine-run" title={refine.note || "当前这一块跑完就停"}>
                      正在暂停…
                      <button className="plain-btn" disabled>
                        暂停
                      </button>
                    </span>
                  )}
                  {refine?.phase === "resuming" && (
                    <span className="refine-run" title={refine.note || "正在起任务"}>
                      继续中…
                      <button className="plain-btn" disabled>
                        继续
                      </button>
                    </span>
                  )}
                  {refine?.phase === "queued" && (
                    <span className="refine-run" title={refine.note || "已排队，还没轮到它跑"}>
                      排队中
                      <button className="plain-btn" onClick={() => void pauseRefine(result.video_id)}>
                        取消排队
                      </button>
                    </span>
                  )}
                  {refine?.phase === "paused" && (
                    <span
                      className="refine-paused"
                      title={
                        refine.note ||
                        "进度已存进数据库：可以关掉程序、可以先去录下一节课，回来点「继续」就从这里接着跑（已完成的部分不会重做）。"
                      }
                    >
                      精校已暂停 {fmtTime(refine.doneMs ?? 0)}
                      {refine.totalMs ? ` / ${fmtTime(refine.totalMs)}` : ""}
                      <button className="plain-btn" onClick={() => void resumeRefine(result.video_id)}>
                        继续
                      </button>
                    </span>
                  )}
                  {refine?.phase === "frozen" && (
                    <span
                      className="refine-frozen"
                      title={refine.note || "导入音频要占用转写进程，导入结束后会自动继续"}
                    >
                      ⏸ 已被暂停 {fmtTime(refine.doneMs ?? 0)}
                      {refine.totalMs ? ` / ${fmtTime(refine.totalMs)}` : ""}
                      {/* 措辞改中性（用户 2026-10-08）：这个"冻结"状态现在有两个来源 ——
                          导入音频（旧）和开始录音（新，④ 录音优先）——
                          所以不再写死"因导入音频已冻结"，否则录音时看到的提示是错的 ✅ */}
                      <span className="dim-note" style={{ marginLeft: 6 }}>
                        （{refine.note || "导入/录音要占用转写进程，结束会自动继续，也可点「继续精校」"}）
                      </span>
                      <button className="plain-btn" onClick={() => void resumeRefine(result.video_id)}>
                        继续精校
                      </button>
                      <button className="plain-btn" onClick={() => void pauseRefine(result.video_id)}>
                        保持暂停
                      </button>
                    </span>
                  )}
                  {refine?.phase === "failed" && (
                    <span className="refine-failed" title={refine.error || refine.note}>
                      ⚠ 精校失败：{(refine.error || refine.note || "原因不明").slice(0, 40)}
                      <button className="plain-btn" onClick={() => void retryRefine(result.video_id)}>
                        重新精校
                      </button>
                    </span>
                  )}
                  {refine?.updatedAt ? (
                    <span className="refine-at" title="这个任务最后一次状态变化的时间">
                      更新于 {refine.updatedAt}
                    </span>
                  ) : null}
                  {/* 已完成：只给"重新精校"这一个完成态操作（暂停/继续都不出现） */}
                  {refine?.phase === "done" && result.transcript_refined && (
                    <span className="refine-at" title="精校已完成">
                      <button className="plain-btn" onClick={() => void retryRefine(result.video_id)}>
                        重新精校
                      </button>
                    </span>
                  )}
                </div>

                {/* 转写为 0 时的补救入口：以前转写失败只在日志留一行红字，
                    用户完全没有办法再试一次（而音频文件其实还在）。 */}
                {result.transcript.length === 0 && result.transcript_done && (
                  <div className="warn-box" style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    <span>
                      这条内容还没有转写稿（转写失败或还没转过）。音频/视频文件还在，
                      可以直接重试。
                    </span>
                    <button
                      className="small"
                      style={{ width: "auto", flex: "0 0 auto" }}
                      disabled={retrying}
                      onClick={async () => {
                        setRetrying(true);
                        try {
                          const r = await invoke<{ segments: number; language?: string }>(
                            "retranscribe_content",
                            { videoId: result.video_id }
                          );
                          pushLog(`重新转写完成：${r.segments} 段，语种 ${r.language ?? "?"}`, "ok");
                          const cached = await invoke<StartResult>("open_cached", {
                            videoId: result.video_id,
                          });
                          setResult(cached);
                          setSource("transcript");
                          refreshHistory();
                        } catch (e) {
                          pushLog(`重新转写失败：${e}`, "err");
                        } finally {
                          setRetrying(false);
                        }
                      }}
                    >
                      {retrying ? "转写中…" : "重新转写"}
                    </button>
                  </div>
                )}

                <div className="head-row">
                  <div className="src-switch">
                    <button
                      className={source === "caption" ? "seg on" : "seg"}
                      onClick={() => setSource("caption")}
                      disabled={result.captions.length === 0}
                      title={result.captions.length === 0 ? "这个内容没有平台自带的字幕（本地录音 / 导入的文件都没有）" : undefined}
                    >
                      平台字幕
                      {result.caption_lang ? ` · ${result.caption_lang}` : ""}
                      {result.caption_kind ? ` · ${kindLabel(result.caption_kind)}` : ""}
                    </button>
                    <button
                      className={source === "transcript" ? "seg on" : "seg"}
                      onClick={() => setSource("transcript")}
                      disabled={result.transcript.length === 0}
                    >
                      本地转写
                      {result.transcript_lang ? ` · ${result.transcript_lang}` : ""}
                    </button>
                  </div>

                  {hasTranslation && (
                    <label className="toggle">
                      <input type="checkbox" checked={showZh} onChange={(e) => setShowZh(e.target.checked)} />
                      显示译文
                    </label>
                  )}

                  <button
                    className="ghost small"
                    style={{ width: "auto" }}
                    onClick={() => handleTranslate(hasTranslation)}
                    disabled={xlating || curTotal === 0}
                    title={
                      hasTranslation
                        ? `已有译文，点击重新翻译成${langLabel}`
                        : `翻译成${langLabel}（在你电脑上完成，不联网）`
                    }
                  >
                    {xlating
                      ? "翻译中…"
                      : hasTranslation
                        ? `重新翻译（${translatedCount}/${curTotal}）`
                        : `翻译为${langLabel}${curTotal ? `（${curTotal} 段）` : ""}`}
                  </button>

                  {/* 视图切换：文字列表 / 播放器 */}
                  <div className="src-switch" style={{ marginTop: 0 }}>
                    <button
                      className={view === "text" ? "seg on" : "seg"}
                      onClick={() => setView("text")}
                    >
                      文字
                    </button>
                    <button
                      className={view === "player" ? "seg on" : "seg"}
                      onClick={() => setView("player")}
                      title={videoPath ? "边看边对照" : "需要先下载视频"}
                    >
                      播放器{videoPath ? "" : "（未下载）"}
                    </button>
                    <button
                      className={view === "analysis" ? "seg on" : "seg"}
                      onClick={() => setView("analysis")}
                      title="AI 生成的章节 / 术语表 / 摘要（需要 API）"
                    >
                      分析
                    </button>
                  </div>

                  {!videoPath && (
                    <button
                      className="ghost small"
                      style={{ width: "auto" }}
                      onClick={handleDownloadVideo}
                      disabled={dlVideo}
                      title={`下载 720p 视频以便边看边对照（约 100-500 MB）\n${DOWNLOAD_RIGHTS_NOTE}`}
                    >
                      {dlVideo ? "下载视频中…" : "下载视频"}
                    </button>
                  )}
                </div>

                {/* 精校也复用**这一条**进度条（用户 2026-10-08：进度条要放在"加载翻译文本"
                    那个位置，而不是精校小标签里另开一个）—— 百分比来自 worker 的文件内绝对位置，
                    块内每解出一段就推进一次 ✅ */}
                {(busy || xlating || (refine?.phase === "running" && refineLive)) && (
                  <div className="progress-wrap">
                    <div className="progress-bar">
                      <div className="progress-fill" style={{ width: `${pct}%` }} />
                    </div>
                    <div className="progress-text">
                      {phase} {pct > 0 ? `${pct.toFixed(1)}%` : ""}
                    </div>
                  </div>
                )}

                {xlStatus && !xlStatus.modelInstalled && !xlStatus.fallbackInstalled && (
                  <div className="warn-box">
                    翻译模型还没下载，翻译时会先自动下载。
                  </div>
                )}
              </div>

              {view === "analysis" ? (
                <AnalysisPanel
                  /* key：换录音时**重建**整个面板。
                     不加 key 时面板是常驻的，内部按 kind 做键的状态/结果会跟着换录音
                     一起留用 —— 旧录音的结果写进新录音的界面（串台）。
                     分析任务本身在后端跑，重建面板不会中断它（见 src/analysisJobs.ts）。 */
                  key={result.video_id}
                  videoId={result.video_id}
                  title={result.title}
                  onLog={pushLog}
                  onSeek={(ms) => {
                    // 点了时间点：能播就跳过去，没下载视频就滚到对应字幕行
                    if (videoPath) {
                      setSeekMs(ms);
                      setView("player");
                    } else {
                      setView("text");
                      requestAnimationFrame(() => {
                        const el = document.querySelector(`[data-cue-ms="${ms}"]`);
                        if (el) el.scrollIntoView({ block: "center", behavior: "smooth" });
                      });
                    }
                  }}
                  aiReady={aiReady}
                  transcriptRefined={!!result.transcript_refined}
                  onOpenSettings={() => setView("settings")}
                  targetLang={targetLang}
                  targetLangs={targetLangs}
                  onTargetLangChange={async (code) => {
                    try {
                      await invoke("set_setting", { key: "targetLang", value: code });
                      const hit = targetLangs.find((l) => l.code === code);
                      setLangLabel(hit?.label ?? code);
                      setTargetLang(code);
                      pushLog(`目标语言已设为${hit?.label ?? code}（只影响之后生成的分析）`, "ok");
                    } catch (e) {
                      pushLog(`设置目标语言失败：${e}`, "err");
                    }
                  }}
                />
              ) : view === "player" ? (
                <VideoPlayer
                  videoPath={videoPath}
                  cues={playerCues}
                  showZh={showZh}
                  onDownload={handleDownloadVideo}
                  downloading={dlVideo}
                  seekToMs={seekMs}
                  onSeekDone={() => setSeekMs(null)}
                  downloadHint={
                    videoSize
                      ? `已下载 ${fmtBytes(videoSize)}`
                      : "建议先翻译成中文，播放器会同时显示原文和译文"
                  }
                />
              ) : (
                /* 2026-12-04 换装：标记栏 + 字幕列表装进一张白色大卡片（字幕是整页的主体），排版顺序不变 */
                <div className="subs-card">
                  {/* 「没听懂」标记工具条（只对本地转写；平台字幕不参与）
                      用户 2026-09：复习时想自己标出不懂的地方，再让 AI 归纳 */}
                  {source === "transcript" && cues.length > 0 && (
                    <div className="marks-bar">
                      <span className="marks-count">
                        没听懂 <b>{marks.size}</b> 处
                      </span>
                      <label className="marks-toggle" title="只显示标记过的段落">
                        <input
                          type="checkbox"
                          checked={onlyMarks}
                          disabled={marks.size === 0}
                          onChange={(e) => setOnlyMarks(e.target.checked)}
                        />
                        只看标记
                      </label>
                      {marks.size > 0 && (
                        <button className="link" onClick={() => void clearAllMarks()}>
                          清空标记
                        </button>
                      )}
                      <span className="marks-hint">
                        点每行左边的 ☆ 标记「没听懂」，标完去「分析 → 答疑」让 AI 归纳
                      </span>
                    </div>
                  )}
                  <div className="subs" ref={subsRef} onScroll={onSubsScroll}>
                  {cues.length === 0 && !hasLive ? (
                    <div style={{ padding: 24, color: "var(--text-dim)", fontSize: 13 }}>
                      {source === "caption"
                        ? "该视频没有平台字幕，请切到「本地转写」"
                        : "转写进行中，文字会逐段出现…"}
                    </div>
                  ) : (
                    cues.map((s) => {
                      const zh = translations[s.index];
                      const isMarked = marks.has(s.index);
                      const canMark = source === "transcript";
                      // 「只看标记」时把没标的行藏掉（转写稿 500+ 段，翻起来很累）
                      if (onlyMarks && canMark && !isMarked) return null;
                      return (
                        <div
                          className={`sub-row ${isMarked ? "marked" : ""}`}
                          key={`${source}-${s.index}`}
                          data-cue-ms={s.start_ms}
                        >
                          {canMark && (
                            <button
                              className={`mark-btn ${isMarked ? "on" : ""}`}
                              title={
                                isMarked
                                  ? "取消「没听懂」标记"
                                  : "标记为「没听懂」（复习时让 AI 归纳）"
                              }
                              onClick={(e) => {
                                e.stopPropagation();
                                void toggleMark(s.index);
                              }}
                            >
                              {isMarked ? "★" : "☆"}
                            </button>
                          )}
                          <div className="sub-time">{fmtTime(s.start_ms)}</div>
                          <div className="sub-text">
                            <div>{s.text}</div>
                            {showZh && (
                              <div className={zh ? "zh" : "zh pending"}>
                                {zh ?? (hasTranslation ? "（本段无译文）" : "（未翻译）")}
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })
                  )}
                  {/* ---- 实时字幕：就地追加在列表末尾（与静态行同一套结构，不另做样式）----
                      用户 2026-09 要求：逐行追加、边听边出、自动跟随；
                      用户上翻查看历史时不强制跳回，右下角给「回到最新」。 */}
                  {live.segs.map((s, i) => (
                    <div className="sub-row live" key={`live-${s.index}-${i}`}>
                      <div className="sub-time">{fmtTime(s.start_ms)}</div>
                      <div className="sub-text">
                        <div>{s.text}</div>
                        {showZh && (s.zh || s.zhPending) && (
                          <div className={s.zh ? "zh" : "zh pending"}>
                            {s.zh ?? "…"}
                          </div>
                        )}
                      </div>
                    </div>
                  ))}
                  {recSt && live.partial && (
                    <div className="sub-row live partial" title="灰字：老师还在说，模型可能还会改；整句确认后变黑并翻译">
                      <div className="sub-time">
                        <span className="live-dot" aria-label="正在说" />
                      </div>
                      <div className="sub-text">
                        <div>{live.partial}</div>
                      </div>
                    </div>
                  )}
                  {showJump && (
                    <button className="jump-latest" onClick={scrollToLatest}>
                      回到最新 ↓
                    </button>
                  )}
                  <div ref={endRef} />
                </div>
                </div>
              )}
            </>
          )}

          {/* 日志控制台：默认折叠。出问题时点一下展开看现场，平时不占地方。
              旁边那个「导出日志」把现场打成一个文件（含工作进程日志尾部），
              用户可以直接发给作者 —— 以前日志只在界面里，关掉窗口就没了。 */}
          <div className={`log-wrap ${logOpen ? "open" : ""}`}>
            <div className="log-bar">
              <button
                className="log-head"
                onClick={() => setLogOpen((v) => !v)}
                title={logOpen ? "收起日志" : "展开日志（排错用）"}
              >
                <span className="log-caret">{logOpen ? "▾" : "▸"}</span>
                日志
                <span className="log-count">{log.length}</span>
                {!logOpen && log.length > 0 && (
                  <span className="log-last">{log[log.length - 1].slice(0, 90)}</span>
                )}
              </button>
              <button
                className="plain-btn"
                style={{ flex: "0 0 auto", marginRight: 10 }}
                onClick={async () => {
                  try {
                    const p = await invoke<string>("export_logs");
                    pushLog(`已导出日志到：${p}（反馈问题时附上这个文件即可）`, "ok");
                  } catch (e) {
                    pushLog(`导出日志失败：${e}`, "err");
                  }
                }}
                title="把日志（含工作进程的报错原文）打包成一个文件放到桌面，反馈问题时附上它"
              >
                导出日志
              </button>
            </div>
            {logOpen && (
              <div className="log" ref={logRef}>
                {log.length === 0 ? "等待任务…" : log.join("\n")}
              </div>
            )}
          </div>
        </div>
        </div>
      </div>

      {/* 录音控制条：录音时出现在窗口底部（改动 3 的「取消录音」也在这里） */}
      <RecordFooter
        liveLevel={live.level}
        liveSilentSec={live.silentSec}
        liveError={live.error}
        onLog={pushLog}
        onChanged={refreshHistory}
        onRecordingChange={onRecordingChange}
        onControls={onControls}
      />
    </div>
  );
}
