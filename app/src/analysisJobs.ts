/**
 * 分析任务的**后台状态仓库**（用户 2026-09 报的问题）。
 *
 * 问题：正在生成分析时切换录音文件（或切到别的页面再切回来），
 * 界面上的进度就没了、回来后显示"未生成"，像是被中断/暂停了。
 *
 * 真实情况：**后端从来没中断过** —— `generate_analysis` 是
 * `spawn_blocking` 起来的，跟界面是否还在看它毫无关系，结果照样会存库。
 * 断掉的是**界面的状态**：原来这些状态（进行中/失败/结果）放在 AnalysisPanel
 * 组件内部，而那个面板是**常驻挂载、只换 videoId 属性**的，于是：
 *   1. 切走再切回 → 面板重新加载，正在跑的任务状态被丢掉 → 看起来"被暂停"；
 *   2. 更糟：状态 map 只按 kind 做键（没有 videoId），旧录音的任务完成后
 *      会把结果写进**新录音**的界面（数据串台）。
 *
 * 所以把"哪些任务在跑"提到模块级、并且**用 videoId+kind 做键**：
 * 面板挂载/切换录音时从这里读，切走再回来状态还在，也不会串台。
 */

/**
 * 只记三种状态：**排队中**、**在跑**和**失败**。
 *
 * 为什么不记"成功"：成功的结果以数据库（和组件 state）为准，界面从来不看这个仓库里的
 * "已完成"（见 AnalysisPanel 的 stOf）。记了只会随录音条数无限增长 —— 是内存泄漏，
 * 不是功能。所以下面成功路径直接 forget()，再通知 [onJobDone] 的订阅者去库里读结果。
 *
 * 为什么"排队中"也要记在这里（用户 2026-12-10："第一次生成有几项显示未生成，点一下一秒就好"）：
 * 分析面板带 key（App.tsx），切「文字」/ 去「文件分析」/ 换录音都会**重建**；
 * 批量生成的排队状态原来记在面板自己的 state 里，重建后就没了 —— 还在排队的几项显示成"未生成"。
 */
export type JobPhase = "queued" | "running" | "error";

/**
 * 在跑的任务**具体在哪一步**（后端 `analysis://stage` 事件，见 analysis_flow.rs 的 emit_stage）：
 * - `base`：原文版在等目标语言版（它的底稿）生成完；
 * - `dup`：同一类已经有一个在跑，这个在等它（不会重复扣费）；
 * - `run`：真的在调模型。
 *
 * 为什么要分（用户 2026-12-10）：原文精讲等中文底稿要两三分钟，界面只写"生成中"，
 * 看着像卡住了，于是一直点重试。
 */
export type JobStage = "base" | "dup" | "run";

export interface Job {
  phase: JobPhase;
  /** 在跑时处在哪一步（没收到事件前为空，界面按"生成中"显示） */
  stage?: JobStage;
  /** 失败原因（phase === "error" 时） */
  error?: string;
  startedAt: number;
  /** 任务开始时的录音标题——日志里说清"在给哪条录音生成" */
  title?: string;
}

/** 键必须是 `videoId|kind`：只用 kind 会让不同录音的任务互相覆盖 */
export function jobKey(videoId: string, kind: string): string {
  return `${videoId}|${kind}`;
}

const jobs = new Map<string, Job>();
const listeners = new Set<() => void>();
let version = 0;

function bump() {
  version += 1;
  listeners.forEach((fn) => {
    try {
      fn();
    } catch {
      /* 单个订阅者出错不影响其它订阅者 */
    }
  });
}

export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

/** 给 useSyncExternalStore 用的版本号 */
export function getVersion(): number {
  return version;
}

/** 这条录音当前在跑（或刚失败）的任务 */
export function jobsOf(videoId: string): Map<string, Job> {
  const out = new Map<string, Job>();
  const prefix = `${videoId}|`;
  jobs.forEach((j, k) => {
    if (k.startsWith(prefix)) out.set(k.slice(prefix.length), j);
  });
  return out;
}

/**
 * 后端报"这一类走到哪一步了"（`analysis://stage`）。只更新**正在跑**的任务：
 * 失败或已结束的不碰（迟到的事件不能把"失败"改回"在跑"）。
 */
export function setJobStage(videoId: string, kind: string, stage: JobStage) {
  const key = jobKey(videoId, kind);
  const j = jobs.get(key);
  if (!j || j.phase !== "running" || j.stage === stage) return;
  jobs.set(key, { ...j, stage });
  bump();
}

/** 任务结束后清掉记录（成功的结果以数据库为准，仓库里不用留） */
export function forget(key: string) {
  if (jobs.delete(key)) bump();
}

/**
 * 批量生成里排上队、还没开始的一项（「生成分析」/「补生成缺失项」）。
 * 已经在跑的不改（比如刚单独点过它的「补生成」）；失败过的改成排队（这次批量会重跑它）。
 */
export function markQueued(videoId: string, kind: string, title?: string) {
  const key = jobKey(videoId, kind);
  if (jobs.get(key)?.phase === "running") return;
  jobs.set(key, { phase: "queued", startedAt: Date.now(), title });
  bump();
}

/**
 * 批量结束：还停在"排队中"的（没轮到就提前返回的，比如 AI 没配置、原文版因同语言被跳过）清掉，
 * 否则它会一直显示「等待中」、按钮一直是忙的。在跑 / 失败的不碰。
 */
export function clearQueued(videoId: string, kinds: string[]) {
  let changed = false;
  for (const kind of kinds) {
    const key = jobKey(videoId, kind);
    if (jobs.get(key)?.phase === "queued") {
      jobs.delete(key);
      changed = true;
    }
  }
  if (changed) bump();
}

const doneListeners = new Set<(videoId: string, kind: string) => void>();

/**
 * 订阅"某个任务**成功**结束"：面板据此从库里重读那一项。
 *
 * 为什么不能只靠发起任务的那个面板自己写结果：面板会重建（见 JobPhase 的说明），
 * 任务却还是旧面板发起的 —— 它完成时只写进已经拆掉的旧面板，新面板一直停在
 * 打开那一刻读到的"未生成"。失败不用通知：失败记录留在仓库里，新面板本来就看得到。
 */
export function onJobDone(fn: (videoId: string, kind: string) => void): () => void {
  doneListeners.add(fn);
  return () => {
    doneListeners.delete(fn);
  };
}

/**
 * 跑一个分析任务：登记为进行中 → 调后端 → 记录结果。
 *
 * 注意**没有取消逻辑**：这是刻意的。用户要求"切换录音不应中断分析"，
 * 所以这里只负责跟踪状态，不提供中断入口（要停也得是用户显式点"停止"，
 * 那是另一个功能，不在本轮）。
 */
export async function runAnalysisJob<T>(
  invoke: (cmd: string, args: Record<string, unknown>) => Promise<T>,
  videoId: string,
  kind: string,
  force: boolean,
  title?: string,
): Promise<T> {
  const key = jobKey(videoId, kind);
  jobs.set(key, { phase: "running", startedAt: Date.now(), title });
  bump();
  try {
    const res = await invoke("generate_analysis", { videoId, kind, force });
    // 成功 → **不留记录**（见 JobPhase 的说明）：留着就是只涨不降的内存。
    // 调用方拿到结果后会自己把 status 置成 done；面板重建过的话，靠 onJobDone 让新面板去库里读。
    forget(key);
    doneListeners.forEach((fn) => {
      try {
        fn(videoId, kind);
      } catch {
        /* 单个订阅者出错不影响其它订阅者，也不影响这次任务的结果 */
      }
    });
    return res;
  } catch (e) {
    jobs.set(key, { phase: "error", error: String(e), startedAt: Date.now(), title });
    throw e;
  } finally {
    bump();
  }
}
