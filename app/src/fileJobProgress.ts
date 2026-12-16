/**
 * 文件分析的**总进度**（用户 2026-10-14）：
 *   「我想要的是一个进度条从 0% 到 100%，满了就代表整个分析全部跑完；
 *     不想要一个阶段一个进度条，满一下又归零反反复复都不知道什么时候好。」
 *
 * 旧实现的坑（为什么"满一下又归零"）：
 *   1. 大格子直接用 worker 的 `pct` —— 那是**块内**百分比（精校按 ~2 分钟一块跑，
 *      每块都从 0 涨到 100），一份 1 小时的课就要"满 → 归零"三十次；
 *   2. 转写一结束就标 100%「完成」，可后台的自动翻译 / 自动章节还在跑；
 *   3. 导入的文件库里没有时长，没法用"文件内位置 ÷ 总长"算。
 *
 * 现在：一条单调不减的总进度，按阶段分段映射：
 *   复制进项目 0–3% → 转写 3–80%（位置 ÷ 整份文件总长 `file_ms`，worker 现在会发）
 *   → 自动翻译 → 自动章节 → 100%。没开的后续步骤不占份额（份额并给开着的）。
 * 只有**所有**启动了的后续步骤都报 done，才 100%。
 *
 * 纯函数，`app/scripts/verify_file_job_progress.mjs` 单测。
 */

export type JobStage = "copy" | "transcribe" | "followups" | "done";

export interface FileJob {
  fileName: string;
  sizeBytes: number;
  phase: string;
  /** 总进度 0–100（单调不减） */
  pct: number;
  running: boolean;
  sessionId?: string;
  title?: string;
  error?: string;
  stage?: JobStage;
  /** 整份文件总长（毫秒；worker 首块就会告诉我们） */
  fileMs?: number;
  /** 已转写到的文件内位置（毫秒） */
  posMs?: number;
  /** 转写段数（转写返回后才有） */
  segments?: number;
  /** 后台还要跑的步骤（转写返回后才知道；之前按"翻译开着、章节未知"估） */
  follow?: { translate: boolean; chapters: boolean };
  /** 翻译进度 0–1 */
  xl?: number;
  translateDone?: boolean;
  translateOk?: boolean;
  chaptersDone?: boolean;
  chaptersOk?: boolean;
}

export const COPY_END = 3;
export const TRANSCRIBE_END = 80;

/** 各后续步骤在总进度里占的区间 */
export function followSpans(follow?: { translate: boolean; chapters: boolean }) {
  const tr = follow ? follow.translate : true;
  const ch = follow ? follow.chapters : true; // 未知时按"有章节"留出份额，宁可最后跳一下也不倒退
  if (tr && ch) return { translate: [TRANSCRIBE_END, 95] as const, chapters: [95, 100] as const };
  if (tr) return { translate: [TRANSCRIBE_END, 100] as const, chapters: null };
  if (ch) return { translate: null, chapters: [TRANSCRIBE_END, 100] as const };
  return { translate: null, chapters: null };
}

const lerp = (a: number, b: number, t: number) => a + (b - a) * Math.max(0, Math.min(1, t));

function fmtClock(ms: number): string {
  const s = Math.floor(ms / 1000);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** 由任务状态算出"应当显示的"总进度（不含单调保护） */
export function rawPct(j: FileJob): number {
  switch (j.stage) {
    case "copy":
      return 0;
    case "transcribe": {
      if (j.fileMs && j.fileMs > 0 && j.posMs) return lerp(COPY_END, TRANSCRIBE_END, j.posMs / j.fileMs);
      return COPY_END;
    }
    case "followups": {
      const sp = followSpans(j.follow);
      let p: number = TRANSCRIBE_END;
      if (sp.translate) p = j.translateDone ? sp.translate[1] : lerp(sp.translate[0], sp.translate[1], j.xl ?? 0);
      if (sp.chapters && (!sp.translate || j.translateDone)) {
        // 章节是一次 AI 调用，没有中间进度：开始即占一半，完成到顶
        p = j.chaptersDone ? sp.chapters[1] : lerp(sp.chapters[0], sp.chapters[1], 0.5);
      }
      return p;
    }
    case "done":
      return 100;
    default:
      return j.pct;
  }
}

/** 全部启动了的后续步骤都完成了吗 */
export function followupsSettled(j: FileJob): boolean {
  if (!j.follow) return false;
  return (!j.follow.translate || !!j.translateDone) && (!j.follow.chapters || !!j.chaptersDone);
}

/** 阶段说明（一句话，大格子里显示） */
export function phaseText(j: FileJob): string {
  const steps = 1 + (j.follow ? Number(j.follow.translate) + Number(j.follow.chapters) : 0);
  switch (j.stage) {
    case "copy":
      return "正在把文件复制进项目目录…";
    case "transcribe":
      return j.fileMs && j.posMs
        ? `正在转写（本地 whisper）${fmtClock(j.posMs)} / ${fmtClock(j.fileMs)}`
        : "正在转写（本地 whisper）…";
    case "followups": {
      if (j.follow?.translate && !j.translateDone) {
        return `转写完成，正在翻译${j.xl ? `（${Math.round(j.xl * 100)}%）` : "…"}`;
      }
      if (j.follow?.chapters && !j.chaptersDone) return "翻译完成，正在用 AI 生成章节…";
      return `收尾中（共 ${steps} 步）…`;
    }
    case "done": {
      const bad: string[] = [];
      if (j.follow?.translate && j.translateOk === false) bad.push("翻译失败，可在内容页重试");
      if (j.follow?.chapters && j.chaptersOk === false) bad.push("章节失败，可在分析页重试");
      const base = `全部完成：${j.segments ?? 0} 段`;
      return bad.length ? `${base}（${bad.join("；")}）` : base;
    }
    default:
      return j.phase;
  }
}

/** 统一出口：改完状态都过一遍 —— 推进到 done（若后续都完成）、重算进度与说明 */
export function settle(j: FileJob): FileJob {
  let next = j;
  if (next.stage === "followups" && followupsSettled(next)) {
    next = { ...next, stage: "done", running: false };
  }
  const pct = next.stage === "done" ? 100 : Math.min(99, Math.max(j.pct, rawPct(next)));
  return { ...next, pct, phase: phaseText(next) };
}

/** worker 的 asr://message 进度 → 任务状态 */
export function applyAsrProgress(
  j: FileJob,
  m: { stage?: string; abs_end_ms?: number; file_ms?: number; done?: number; total?: number },
): FileJob {
  let next = { ...j };
  if (typeof m.file_ms === "number" && m.file_ms > 0) next.fileMs = m.file_ms;
  if (m.stage === "translating" && typeof m.total === "number" && m.total > 0) {
    next.xl = Math.max(next.xl ?? 0, Math.min(1, (m.done ?? 0) / m.total));
    // 翻译开始说明转写已结束（事件可能比转写命令的返回还早到）
    if (next.stage === "transcribe") next.stage = "followups";
  } else if (typeof m.abs_end_ms === "number" && next.stage === "transcribe") {
    next.posMs = Math.max(next.posMs ?? 0, m.abs_end_ms);
  }
  return settle(next);
}

/** 精校分块完成（refine://progress）→ 任务状态。双语模式没有块内进度，靠它推进 */
export function applyRefineProgress(j: FileJob, p: { done_ms: number; total_ms: number }): FileJob {
  if (j.stage !== "transcribe") return j;
  const next = { ...j, posMs: Math.max(j.posMs ?? 0, p.done_ms) };
  if (!next.fileMs && p.total_ms > 0) next.fileMs = p.total_ms;
  return settle(next);
}
