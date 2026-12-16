/**
 * 显示用的格式化函数（**唯一一份**）。
 *
 * 为什么要有这个文件：审计发现同一件事在项目里被抄了 3～4 遍 ——
 * 体积格式化有 StoragePanel / FileAnalysisView / ChatPanel 三份（ChatPanel 那份还漏了 GB 分支，
 * 同一个 1.5 GB 的文件在一处显示 "1.50 GB"、在另一处显示 "1536.0 MB"），
 * 时间轴格式化有 App / VideoPlayer / AnalysisPanel / RecordFooter 四份。
 * 抄多份的后果不是"多几行"，而是**改一处忘一处**：显示口径迟早会不一致。
 */

/**
 * 体积：`0 B` → `512 B` → `12 KB` → `3.4 MB` → `1.25 GB`。
 *
 * @param b        字节数
 * @param zeroText 0（或空值）时显示什么。存储面板要 `0 B`，文件分析里 `0` 表示"还没选文件"，
 *                 那里要的是 `—`。
 */
export function fmtBytes(b: number, zeroText = "0 B"): string {
  if (!b || b <= 0) return zeroText;
  if (b < 1024) return `${b} B`;
  if (b < 1048576) return `${(b / 1024).toFixed(0)} KB`;
  if (b < 1073741824) return `${(b / 1048576).toFixed(1)} MB`;
  return `${(b / 1073741824).toFixed(2)} GB`;
}

/** 秒 → `12:34`（不足一小时）或 `1:02:03`；负数按 0 处理（录音计时偶尔会读出负数） */
export function fmtClock(sec: number): string {
  const s = Math.max(0, Math.floor(sec));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = s % 60;
  const p = (n: number) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(ss)}` : `${p(m)}:${p(ss)}`;
}

/**
 * 课程时长（侧栏副行用，只到分钟）：`1 小时 30 分` / `45 分` / `不到 1 分`；没有时长返回空串。
 * 2026-12-05 用户要求：侧栏副行原来显示「转写 812」（段数），对人没意义，改成时长 · 日期。
 */
export function fmtLength(sec?: number | null): string {
  if (!sec || sec <= 0) return "";
  const m = Math.round(sec / 60);
  if (m < 1) return "不到 1 分";
  if (m < 60) return `${m} 分`;
  return m % 60 === 0 ? `${m / 60} 小时` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}

/**
 * 日期（侧栏副行用）：今年 → `12-05`，往年 → `2025-12-05`；解析不了返回空串。
 * 入参是数据库里的 `created_at`（UTC 的 ISO 串，`2026-12-05T13:54:59Z`），按本地时区显示。
 */
export function fmtShortDate(iso?: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  const md = `${p(d.getMonth() + 1)}-${p(d.getDate())}`;
  return d.getFullYear() === new Date().getFullYear() ? md : `${d.getFullYear()}-${md}`;
}

/** 毫秒 → 同上（字幕时间轴用毫秒，录音计时用秒，两个入口都留着，免得调用方自己除 1000） */
export const fmtTime = (ms: number): string => fmtClock(ms / 1000);
