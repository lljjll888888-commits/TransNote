/**
 * AI 对话「正在问」的仓库（模块级，不随组件卸载）。
 *
 * 为什么要有它（用户 2026-12-12："对话页发了消息模型也在思考，可一换页面对话就消失，
 * 要等模型回答完再切换一遍才能看见"）：
 *   对话面板只在「对话」标签下渲染，分析页又带 key、切「文字」就整个重建 —— 一换页面面板就拆掉。
 *   原来"刚发出的问题"和"正在思考"都只记在面板自己的 state 里，后端又是**回答完才存盘**
 *   （chat.rs 的 chat_ask），于是新面板从盘上读到的记录里没有这一问；
 *   回答到了也只交给了已经拆掉的旧面板，新面板要再重建一次才读得到。
 *
 * 所以这里记两件事，跟面板的生死无关：
 *   1. 哪条录音正在问什么 —— 新面板照样显示这一问和「正在思考」，并锁住输入框和附件按钮
 *      （原来重建后输入框是解锁的，再发一问就两问同时跑）；
 *   2. 问完了通知**当前显示的**面板（onAskDone），直接用后端返回的整份记录刷新，不用再切一次。
 * 上传 / 移除附件的结果也走这里交给当前面板（publishRecord / onRecord）：识别扫描件要几十秒，同样会赶上换页面。
 *
 * 和 analysisJobs.ts 一样**不碰 Tauri**（invoke 由调用方传进来），这样能在 Node 里单测
 * （app/scripts/verify_chat_jobs.mjs）。
 */

export interface PendingAsk {
  question: string;
  /** 发出时间，格式与后端 chat.rs 的 now() 一致（YYYY-MM-DD HH:MM，本地时间） */
  at: string;
  /** 这一问开没开联网（「正在思考」的提示语用；问的途中再拨开关不影响这一问） */
  web: boolean;
  startedAt: number;
}

/**
 * 问完的结果。成功 = 后端的返回值（含整份记录；模型回答失败也算成功返回，记录里有失败说明）；
 * 失败 = 调用本身报错（没配 AI、读写记录失败…），记录没有变。
 */
export type AskOutcome = { ok: true; value: unknown } | { ok: false; error: string };

const pending = new Map<string, PendingAsk>();
const listeners = new Set<() => void>();
const doneListeners = new Set<(videoId: string, outcome: AskOutcome) => void>();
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

/** 订阅"正在问"的变化（开始问 / 问完） */
export function subscribe(fn: () => void): () => void {
  listeners.add(fn);
  return () => {
    listeners.delete(fn);
  };
}

export function getVersion(): number {
  return version;
}

/** 这条录音正在问的那一问（没有就是 undefined） */
export function pendingAsk(videoId: string): PendingAsk | undefined {
  return pending.get(videoId);
}

/**
 * 订阅"某条录音问完了"（成功或失败都通知）。面板据此显示回答 —— 发起提问的可能是已经拆掉的旧面板。
 * 通知时"正在问"已经清掉，订阅者看到的状态是一致的。
 */
export function onAskDone(fn: (videoId: string, outcome: AskOutcome) => void): () => void {
  doneListeners.add(fn);
  return () => {
    doneListeners.delete(fn);
  };
}

const recordListeners = new Set<(videoId: string, record: unknown) => void>();

/**
 * 后端交回了某条录音的最新对话记录（上传附件 / 移除附件完成时）→ 通知当前显示的面板。
 * 和提问同一个道理：上传扫描件要识别几十秒，这期间换过页面的话，发起上传的面板已经拆掉了，
 * 结果要交给**现在**显示的那个面板，否则新面板的附件列表里一直缺这个文件。
 */
export function publishRecord(videoId: string, record: unknown): void {
  recordListeners.forEach((fn) => {
    try {
      fn(videoId, record);
    } catch {
      /* 单个订阅者出错不影响其它订阅者 */
    }
  });
}

/** 订阅 publishRecord（面板挂上时订阅、拆掉时退订） */
export function onRecord(fn: (videoId: string, record: unknown) => void): () => void {
  recordListeners.add(fn);
  return () => {
    recordListeners.delete(fn);
  };
}

/** 与后端 chat.rs 的 now() 同格式的本地时间（YYYY-MM-DD HH:MM）：问完换成后端记录时时间格式不跳 */
export function stampNow(d: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/**
 * 问一个问题：登记"正在问"→ 调后端 chat_ask → 清掉登记并通知订阅者。
 *
 * 同一条录音同时只能有一问：后端是"提问时读记录、回答完存盘"，两问并行时第二问的上下文里
 * 没有第一问，界面上也会乱。不同录音互不影响。
 */
export async function runAsk<T>(
  invoke: (cmd: string, args: Record<string, unknown>) => Promise<T>,
  videoId: string,
  question: string,
  web: boolean,
): Promise<T> {
  if (pending.has(videoId)) throw new Error("上一个问题还没回答完，等它答完再问");
  pending.set(videoId, { question, at: stampNow(), web, startedAt: Date.now() });
  bump();
  let outcome: AskOutcome = { ok: false, error: "未知错误" };
  try {
    const value = await invoke("chat_ask", { videoId, question, web });
    outcome = { ok: true, value };
    return value;
  } catch (e) {
    outcome = { ok: false, error: String(e) };
    throw e;
  } finally {
    // 先清"正在问"、再通知结果：订阅者在同一轮里先后收到两件事，React 会合并成一次渲染，
    // 不会出现"问题消失了一下、回答还没出来"的闪烁
    pending.delete(videoId);
    bump();
    doneListeners.forEach((fn) => {
      try {
        fn(videoId, outcome);
      } catch {
        /* 单个订阅者出错不影响其它订阅者，也不影响这一问的结果 */
      }
    });
  }
}
