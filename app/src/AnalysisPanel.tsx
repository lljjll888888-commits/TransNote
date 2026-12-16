import { useCallback, useEffect, useRef, useState, useSyncExternalStore, type ReactNode } from "react";
import { invoke } from "@tauri-apps/api/core";
import ChatPanel from "./ChatPanel";
import ConfirmDialog from "./ConfirmDialog";
import { peakInfo } from "./aiPeak";
import {
  clearQueued,
  forget,
  jobKey,
  jobsOf,
  markQueued,
  onJobDone,
  runAnalysisJob,
  subscribe as jobsSubscribe,
  getVersion as jobsSnapshot,
} from "./analysisJobs";
import { fmtTime } from "./format";
import GlassSelect from "./GlassSelect";

/** 后端 analysis::Chapter */
interface Chapter {
  start_ms: number;
  title: string;
  note?: string | null;
}

/** 后端 analysis::Term */
interface Term {
  term: string;
  zh: string;
  start_ms?: number | null;
  note?: string | null;
}

interface SummaryPoint {
  text: string;
  refs_ms: number[];
}

interface SummaryResult {
  overview: string;
  points: SummaryPoint[];
  emphasis: SummaryPoint[];
}

/** 后端 analysis::StructureResult（精讲：步骤/流程 + 对照表 + 重点框） */
interface Step {
  text: string;
  refs_ms: number[];
}
interface StepFlow {
  title: string;
  steps: Step[];
}
interface CompareRow {
  aspect: string;
  left: string;
  right: string;
}
interface Comparison {
  title: string;
  left_title: string;
  right_title: string;
  rows: CompareRow[];
  refs_ms: number[];
}
/** 精讲 v2（讲义，2026-10-15）：后端 analysis::LessonSection / LessonBlock 等 */
interface LessonItem {
  time?: string;
  title?: string;
  text?: string;
  example?: string;
}
interface LessonBlock {
  /** para / callout / steps / table / timeline / concepts / list / formula */
  type: string;
  /** 提示框语气：key / warn / tip / example */
  tone?: string;
  label?: string;
  text?: string;
  note?: string;
  items?: LessonItem[];
  headers?: string[];
  rows?: string[][];
}
interface LessonSection {
  heading: string;
  blocks: LessonBlock[];
  refs_ms: number[];
}
/** 精讲结果：新生成的是 v2 讲义字段；库里的旧精讲只有 v1 的 flows / comparisons / highlights */
interface StructureResult {
  title?: string;
  subtitle?: string;
  intro?: string;
  sections?: LessonSection[];
  key_concepts?: { term: string; def?: string; example?: string; refs_ms?: number[] }[];
  questions?: { q: string; hint?: string; answer?: string }[];
  recap?: { title: string; text?: string; refs_ms?: number[] }[];
  flows?: StepFlow[];
  comparisons?: Comparison[];
  highlights?: SummaryPoint[];
}

/** 是不是 v2 讲义（否则按旧版"流程 + 对照 + 重点"渲染） */
const isLesson = (s: StructureResult) =>
  (s.sections?.length ?? 0) + (s.key_concepts?.length ?? 0) + (s.recap?.length ?? 0) > 0;

/** 后端 analysis::ConceptsResult（知识点清单；level 固定是「基础 / 重点 / 易错」之一） */
interface Concept {
  name: string;
  note?: string;
  level?: string;
  refs_ms: number[];
}
interface ConceptsResult {
  items: Concept[];
}

interface Props {
  videoId: string;
  /** 录音标题：只用于日志里说清"在给哪条录音生成"（后台任务会跨录音继续跑） */
  title?: string;
  onLog: (msg: string, kind?: "err" | "ok") => void;
  /** 点击时间点 → 跳到该位置（章节/术语/摘要/精讲都用它） */
  onSeek: (ms: number) => void;
  /** 设置页里是否已配置 AI（没配置就提示去配置，而不是让用户白等） */
  aiReady: boolean;
  /** 是否已有精校稿（false=实时缓存稿）→ 生成分析前要弹确认框（用户要求） */
  transcriptRefined: boolean;
  /** 打开设置页 */
  onOpenSettings: () => void;
  /** 目标语言（与设置页、录音页、文件分析页共用） */
  targetLang: string;
  targetLangs: { code: string; label: string }[];
  onTargetLangChange: (code: string) => void;
}

/**
 * 五类 AI 分析产物（覆盖清单、批量生成只认这五类）。
 * 知识点 2026-10-15 起并进批量（用户："生成分析时自动用 AI 生成知识点"），原来是按需单独点。
 */
type AnalysisKind = "chapters" | "glossary" | "summary" | "structure" | "concepts";
/** 分析页的标签：五类分析 + 按需的「答疑」+「对话」（用户 2026-09 要求，嵌在面板里） */
type Kind = AnalysisKind | "chat" | "qa";
/** 语言版本：目标语言版 / 原文版（页面级全局切换） */
type Lang = "target" | "orig";
type Status = "idle" | "queued" | "running" | "done" | "error";

/**
 * 分析页**除章节外**不显示时间戳（用户 2026-10-15）：摘要 / 精讲 / 术语 / 知识点里一大堆时间点
 * 对阅读没意义。AI 仍然必须给出时间戳（那是防编造的约束，数据照存、导出照用），只是界面不显示。
 * 摘要 / 精讲 / 答疑的时间点按钮由 liquid.css 统一隐藏；表格里的时间列在这里按开关不渲染。
 */
const SHOW_REFS = false;

const KINDS: AnalysisKind[] = ["chapters", "glossary", "summary", "structure", "concepts"];
/**
 * 有原文版的分类。术语表是词典性质，**不做原文版**（用户明确要求保持现状）；
 * 知识点同理：名字本来就是课堂原词、说明用目标语言，再出一版原文的没有意义（也省一次调用）。
 */
const ORIG_KINDS: AnalysisKind[] = ["chapters", "summary", "structure"];
/** 只有一个版本的分类（语言切换对它们无效） */
const singleVersion = (k: Kind) => k === "glossary" || k === "concepts";

/** 存储键：原文版用 `kind@orig` 后缀（后端同一个 analyses 表，天然覆盖不追加） */
const keyOf = (k: AnalysisKind, l: Lang) => (l === "orig" ? `${k}@orig` : k);

/**
 * 标签清单。**放在模块级**（原来在组件里是每次渲染新建一个数组）：
 * 它是纯常量，放组件里不但白建，还会让"按它派生出来的东西"每次拿到新引用。
 */
const TABS: { k: Kind; label: string; hint: string }[] = [
  { k: "chapters", label: "章节", hint: "把整节课切成可跳转的目录" },
  { k: "glossary", label: "术语表", hint: "外语原词 + 中文 + 出现位置（词典性质，无原文版）" },
  { k: "summary", label: "摘要", hint: "要点浓缩，每条可点回原文" },
  { k: "structure", label: "精讲", hint: "讲义：导读 + 分节讲解 + 核心概念 + 思考题 + 回顾（AI 按学科设计）" },
  {
    k: "qa",
    label: "答疑",
    hint: "只针对你标记为「没听懂」的段落逐条讲解（在内容页字幕列表点 ☆ 标记）",
  },
  {
    k: "concepts",
    label: "知识点",
    hint: "要掌握的知识点清单（随「生成分析」一起生成）；勾「已掌握」只记在本机",
  },
  { k: "chat", label: "对话", hint: "就这条录音向 AI 提问；永久保存，可导出" },
];

/** 标签显示名（渲染里多处要用，别每次 `TABS.find(...)`） */
const labelOfKind = (k: Kind): string => TABS.find((t) => t.k === k)?.label ?? k;

/** 某个标签对应的存储键：术语表 / 知识点永远只有目标语言版 */
const tabKeyOf = (k: Kind, l: Lang) => keyOf(k as AnalysisKind, singleVersion(k) ? "target" : l);

/**
 * 「小标题：说明」→ 小标题加粗（AI 写要点时常这样起头；没有就整句照常显示）。
 *
 * 只认**句首不远处**的冒号（中文「：」或英文「: 」带空格 —— 不会误伤 10:30 这类时间），
 * 冒号前已经是一整句话（含句号 / 问号）的不算小标题。长度按显示宽度算：汉字算 2、拉丁字母算 1，
 * 上限 44（约 22 个汉字 / 6–7 个意大利语单词）。
 */
function splitLead(text: string): [string, string] | null {
  const m = /^([^\n]{2,60}?)(：|: )([\s\S]+)$/.exec(text.trim());
  if (!m) return null;
  const lead = m[1];
  if (/[。！？.!?；;]/.test(lead)) return null;
  const width = [...lead].reduce((n, ch) => n + (/[⺀-鿿가-힯＀-￯]/.test(ch) ? 2 : 1), 0);
  if (width > 44 || m[3].trim().length < 4) return null;
  return [lead + m[2].trim(), m[3].trim()];
}

/** 一条正文：有小标题就加粗小标题 */
function Rich({ text }: { text: string }) {
  const sp = splitLead(text);
  if (!sp) return <>{text}</>;
  return (
    <>
      <strong className="rd-lead-in">{sp[0]}</strong> {sp[1]}
    </>
  );
}

/** 时间点按钮（SHOW_REFS 关着时不渲染；打开后点了跳回原文） */
function Refs({ refs, onSeek }: { refs: number[]; onSeek: (ms: number) => void }) {
  if (!SHOW_REFS || refs.length === 0) return null;
  return (
    <span className="sum-refs">
      {refs.map((ms, j) => (
        <button key={j} className="ref" onClick={() => onSeek(ms)}>
          {fmtTime(ms)}
        </button>
      ))}
    </span>
  );
}

/** 提示框的四种语气：warn = 老师强调 / 易错（暖）、key = 重点 / 考点（靛）、tip = 方法 / 提示（青）、example = 类比 / 例子（绿） */
type Tone = "warn" | "key" | "tip" | "example";
const TONE_LABEL: Record<Tone, string> = { key: "重点", warn: "注意", tip: "提示", example: "例子" };
const toneOf = (t?: string): Tone => (t === "warn" || t === "tip" || t === "example" ? t : "key");

function ToneIcon({ tone }: { tone: Tone }) {
  if (tone === "warn")
    return (
      <svg viewBox="0 0 16 16" width="12" height="12">
        <path d="M8 3.6v5.2" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" />
        <circle cx="8" cy="12.1" r="1.25" fill="currentColor" />
      </svg>
    );
  if (tone === "tip")
    return (
      <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round">
        <path d="M5.6 9.6a4 4 0 1 1 4.8 0c-.5.4-.8.9-.8 1.5v.4H6.4v-.4c0-.6-.3-1.1-.8-1.5z" />
        <path d="M6.6 14h2.8" />
      </svg>
    );
  if (tone === "example")
    return (
      <svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
        <path d="M3 6.2c1.6-1.6 3.4-1.6 5 0s3.4 1.6 5 0M3 10.6c1.6-1.6 3.4-1.6 5 0s3.4 1.6 5 0" />
      </svg>
    );
  return (
    <svg viewBox="0 0 16 16" width="12" height="12">
      <path d="M8 1.9l1.85 3.75 4.15.6-3 2.92.7 4.12L8 11.35 4.3 13.3l.7-4.12-3-2.92 4.15-.6z" fill="currentColor" />
    </svg>
  );
}

function Callout({ tone, title, children }: { tone: Tone; title: string; children: ReactNode }) {
  return (
    <aside className={`rd-callout ${tone}`}>
      <div className="rd-callout-head">
        <span className="rd-callout-icon" aria-hidden>
          <ToneIcon tone={tone} />
        </span>
        {title}
      </div>
      {children}
    </aside>
  );
}

/** 讲义里的一个内容块（类型词汇表与后端 analysis::LessonBlock 一致） */
function LessonBlockView({ b }: { b: LessonBlock }) {
  const items = b.items ?? [];
  switch (b.type) {
    case "callout": {
      const tone = toneOf(b.tone);
      return (
        <Callout tone={tone} title={b.label || TONE_LABEL[tone]}>
          {b.text && <p className="rd-para">{b.text}</p>}
          {items.length > 0 && (
            <ul className="rd-bullets">
              {items.map((it, i) => (
                <li key={i}>
                  {it.title && <strong className="rd-lead-in">{it.title}：</strong>}
                  {it.text}
                </li>
              ))}
            </ul>
          )}
        </Callout>
      );
    }
    case "steps":
      return (
        <ol className="rd-steps">
          {items.map((it, i) => (
            <li key={i}>
              <span className="rd-step-dot">{i + 1}</span>
              <div className="rd-step-card">
                {it.title && <div className="ls-step-title">{it.title}</div>}
                {it.text && <div className="ls-step-text">{it.text}</div>}
              </div>
            </li>
          ))}
        </ol>
      );
    case "table": {
      const rows = b.rows ?? [];
      const headers = b.headers ?? [];
      return (
        <figure className="ls-figure">
          {b.label && <figcaption className="ls-caption">{b.label}</figcaption>}
          <div className="rd-table-wrap">
            <table className="rd-table">
              {headers.length > 0 && (
                <thead>
                  <tr>
                    {headers.map((h, i) => (
                      <th key={i} className={i === 0 ? "rd-aspect" : undefined}>
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
              )}
              <tbody>
                {rows.map((r, ri) => (
                  <tr key={ri}>
                    {r.map((c, ci) =>
                      ci === 0 ? (
                        <th key={ci} scope="row" className="rd-aspect">
                          {c}
                        </th>
                      ) : (
                        <td key={ci}>{c}</td>
                      )
                    )}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {b.note && <figcaption className="ls-note">{b.note}</figcaption>}
        </figure>
      );
    }
    case "timeline":
      return (
        <ol className="ls-timeline">
          {items.map((it, i) => (
            <li key={i}>
              <span className="ls-tl-time">{it.time}</span>
              <span className="ls-tl-rail" aria-hidden />
              <div className="ls-tl-body">
                {it.title && <div className="ls-tl-title">{it.title}</div>}
                {it.text && <div className="ls-tl-text">{it.text}</div>}
              </div>
            </li>
          ))}
        </ol>
      );
    case "concepts":
      return (
        <div className="ls-cards">
          {items.map((it, i) => (
            <ConceptCardView key={i} term={it.title ?? ""} def={it.text} example={it.example} />
          ))}
        </div>
      );
    case "list":
      return (
        <ul className="rd-bullets ls-list">
          {items.map((it, i) => (
            <li key={i}>
              {it.title && <strong className="rd-lead-in">{it.title}：</strong>}
              {it.text}
            </li>
          ))}
        </ul>
      );
    case "formula":
      return (
        <figure className="ls-formula">
          {b.label && <figcaption className="ls-caption">{b.label}</figcaption>}
          <code>{b.text}</code>
          {b.note && <p>{b.note}</p>}
        </figure>
      );
    default:
      return <p className="rd-para ls-para">{b.text}</p>;
  }
}

function ConceptCardView({ term, def, example }: { term: string; def?: string; example?: string }) {
  return (
    <div className="ls-card">
      <span className="ls-term">{term}</span>
      {def && <p className="ls-def">{def}</p>}
      {example && <p className="ls-eg">例：{example}</p>}
    </div>
  );
}

/**
 * 精讲 v2：讲义（用户 2026-10-15，参考他给的学习文档）。
 * 标题 / 副标题 → 导读 → 本讲结构（点一下跳到那一节）→ 各节（小标题 + AI 按学科挑的内容块）
 * → 核心概念 → 思考题（点开看思路和参考答案）→ 回顾要点。
 */
function LessonView({ doc, onSeek }: { doc: StructureResult; onSeek: (ms: number) => void }) {
  const sections = doc.sections ?? [];
  const concepts = doc.key_concepts ?? [];
  const questions = doc.questions ?? [];
  const recap = doc.recap ?? [];
  const sectionRefs = useRef<(HTMLElement | null)[]>([]);
  return (
    <article className="rd lesson">
      {(doc.title || doc.subtitle) && (
        <header className="ls-head">
          {doc.title && <h2 className="ls-title">{doc.title}</h2>}
          {doc.subtitle && <p className="ls-subtitle">{doc.subtitle}</p>}
        </header>
      )}
      {doc.intro && (
        <section className="rd-overview">
          <div className="rd-eyebrow">导读</div>
          <p>{doc.intro}</p>
        </section>
      )}
      {sections.length > 1 && (
        <nav className="ls-toc" aria-label="本讲结构">
          {sections.map((s, i) => (
            <button
              key={i}
              className="ls-toc-item"
              // 直接跳（不用平滑滚动）：窗口在后台 / 被遮住时浏览器不跑动画帧，平滑滚动会停在原地
              onClick={() => sectionRefs.current[i]?.scrollIntoView({ block: "start" })}
            >
              <span className="ls-toc-no">{i + 1}</span>
              {s.heading}
            </button>
          ))}
        </nav>
      )}
      {sections.map((s, i) => (
        <section
          className="ls-sec"
          key={i}
          ref={(el) => {
            sectionRefs.current[i] = el;
          }}
        >
          <h3 className="ls-h">
            <span className="ls-no">{String(i + 1).padStart(2, "0")}</span>
            {s.heading}
            <Refs refs={s.refs_ms ?? []} onSeek={onSeek} />
          </h3>
          {s.blocks.map((b, j) => (
            <LessonBlockView key={j} b={b} />
          ))}
        </section>
      ))}
      {concepts.length > 0 && (
        <section className="ls-sec">
          <h3 className="ls-h">核心概念</h3>
          <div className="ls-cards">
            {concepts.map((c, i) => (
              <ConceptCardView key={i} term={c.term} def={c.def} example={c.example} />
            ))}
          </div>
        </section>
      )}
      {questions.length > 0 && (
        <section className="ls-sec">
          <h3 className="ls-h">
            思考题<span className="rd-count">点开看思路与参考答案</span>
          </h3>
          <div className="ls-qs">
            {questions.map((q, i) => (
              <details className="ls-q" key={i}>
                <summary>
                  <span className="ls-q-text">{q.q}</span>
                  <svg className="ls-chev" viewBox="0 0 16 16" width="14" height="14" aria-hidden>
                    <path d="M4 6l4 4 4-4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </summary>
                <div className="ls-q-body">
                  {q.hint && (
                    <p>
                      <span className="ls-q-tag">思路</span>
                      {q.hint}
                    </p>
                  )}
                  {q.answer && (
                    <p>
                      <span className="ls-q-tag ans">参考答案</span>
                      {q.answer}
                    </p>
                  )}
                </div>
              </details>
            ))}
          </div>
        </section>
      )}
      {recap.length > 0 && (
        <section className="ls-sec">
          <h3 className="ls-h">回顾要点</h3>
          <ol className="rd-points ls-recap">
            {recap.map((r, i) => (
              <li key={i}>
                <span className="rd-num">{i + 1}</span>
                <div className="rd-text">
                  <div className="ls-recap-title">{r.title}</div>
                  {r.text && <div className="ls-recap-text">{r.text}</div>}
                </div>
              </li>
            ))}
          </ol>
        </section>
      )}
    </article>
  );
}

/** 知识点等级 → 配色（未知的值照原样显示成中性色） */
const LEVEL_CLASS: Record<string, string> = { 基础: "basic", 重点: "key", 易错: "trap" };

interface LangInfo {
  sourceLang?: string | null;
  sourceLangProb?: number | null;
  lowConfidence?: boolean;
  targetLang: string;
  /** 源语言与目标语言相同 → 原文版整体隐藏 + 禁用生成 */
  sameLanguage: boolean;
  lastAnalysisLang?: string | null;
}

/**
 * AI 分析面板（P6-b/c/d/e）。
 *
 * 三条硬规矩：
 *  1. **产物可点回原文**：每条都带时间戳，点击跳到对应位置（防幻觉的关键）。
 *  2. **只在用户点击时才花钱**：进来只读缓存。
 *  3. **本地功能不依赖它**：没配 AI 时给指引，不影响转写/播放。
 *
 * 2026-09 用户新增的三条规矩：
 *  4. **「生成分析」一次生成全部 5 类**（并行，逐类状态可见；单类失败不影响其它类，
 *     失败的那一类单独给「重试」）；**「重新分析」只重跑当前选中的那一类**
 *     （当前显示哪个语言版本就重跑哪个，另一版不动）。
 *  5. **原文版**：与目标版**一次生成两版**；页面级语言切换（中文/原文）；
 *     源语言与目标语言相同时**整体隐藏并且真的不生成**（后端也会拒绝）。
 *  6. **切换目标语言只对之后生成的分析生效**：旧内容保留原样，点「重新分析」才按新语言重做。
 */
export default function AnalysisPanel({
  videoId,
  title,
  onLog,
  onSeek,
  aiReady,
  onOpenSettings,
  transcriptRefined,
  targetLang,
  targetLangs,
  onTargetLangChange,
}: Props) {
  const [kind, setKind] = useState<Kind>("chapters");
  const [lang, setLang] = useState<Lang>("target");
  /** 每个 (kind, lang) 的数据与状态 */
  const [data, setData] = useState<Record<string, unknown>>({});
  const [status, setStatus] = useState<Record<string, Status>>({});
  const [errs, setErrs] = useState<Record<string, string>>({});
  const [meta, setMeta] = useState<
    Record<string, { model?: string; createdAt?: string; basedOn?: string | null }>
  >({});
  const [langInfo, setLangInfo] = useState<LangInfo | null>(null);

  // ---------------- 后台任务状态（用户 2026-09：切录音不该中断分析） ----------------
  //
  // 任务本身跑在后端（spawn_blocking），跟界面看不看它无关；这里只跟踪
  // "哪些任务在跑"，并且用 videoId+kind 做键 —— 关键在**不放在组件 state 里**：
  // 面板是常驻挂载、只换 videoId 的，放 state 会在切换时丢掉，
  // 而且原来只按 kind 做键，旧录音的结果会写进新录音的界面。
  useSyncExternalStore(jobsSubscribe, jobsSnapshot);
  const bgJobs = jobsOf(videoId);

  /**
   * 显示用的状态：**后台任务仓库优先**。
   *
   * 为什么以它为准而不是组件 state：仓库的键是 `videoId|kind`，
   * 切换录音时天然只看到当前这条录音的任务；组件 state 是常驻的，
   * 切走再切回来会被 `loadAllCached` 重置（正在跑的任务库里还没结果），
   * 显示成"未生成"——那正是用户看到的"像被中断了"。
   * 排队中（批量里还没轮到的）也记在仓库里（2026-12-10，同一个原因：面板会重建）。
   * 仓库里没记录的（idle / 已从库里读到的 done）仍用组件 state；
   * 任务成功后仓库不留记录，由 onJobDone 订阅去库里读回 done（见下方 useEffect）。
   */
  const stOf = (key: string): Status => {
    const j = bgJobs.get(key);
    if (j?.phase === "running") return "running";
    if (j?.phase === "queued") return "queued";
    if (j?.phase === "error") return "error";
    return status[key] ?? "idle";
  };
  /** 失败原因：后台仓库里的优先（切走再回来也还在），其次本地表 */
  const errOf = (key: string): string | undefined => bgJobs.get(key)?.error ?? errs[key];
  /** 在跑的任务走到哪一步（base 等底稿 / dup 等同一类 / run 调模型；没收到事件时为空） */
  const stageOf = (key: string) => {
    const j = bgJobs.get(key);
    return j?.phase === "running" ? j.stage : undefined;
  };

  const langLabel = targetLangs.find((l) => l.code === targetLang)?.label ?? "中文";
  const sameLanguage = langInfo?.sameLanguage === true;
  /**
   * 当前标签对应的"存储键类型"。
   *
   * 对话没有分析产物 → 退化成 chapters（那条分支不会用到它）；
   * 答疑是**按需**产物，它的 kind 本身就是键，按目标版算即可。
   */
  const aKind: AnalysisKind =
    kind === "chat" ? "chapters" : (kind as AnalysisKind);

  /** 术语表 / 知识点永远只有目标语言版 */
  const effectiveLang: Lang = singleVersion(kind) ? "target" : lang;
  const curKey = keyOf(aKind, effectiveLang);

  // ---------------- 读语言信息（决定原文版是否隐藏） ----------------
  const loadLanguages = useCallback(async () => {
    try {
      setLangInfo(await invoke<LangInfo>("content_languages", { videoId }));
    } catch {
      // 读不到就当"不确定"→ 照常提供原文版（用户要求：不允许因为识别失败而藏功能）
      setLangInfo(null);
    }
  }, [videoId]);

  useEffect(() => {
    void loadLanguages();
  }, [loadLanguages]);

  /** 在浏览器打开 DeepSeek 开放平台（网址写死在后端 storage_cmd::open_deepseek_platform，前端不传网址） */
  const openDeepseek = useCallback(() => {
    invoke<string>("open_deepseek_platform")
      .then((m) => onLog(m, "ok"))
      .catch((e) => onLog(`打开 DeepSeek 开放平台失败：${e}`, "err"));
  }, [onLog]);

  /**
   * 每一项"读库"的请求序号：同一项只认**最后发出**的那次。
   * 为什么：面板刚打开时那次读（任务还没落库 →"未生成"）可能比任务完成后那次读**晚回来**
   * （两个请求在后端是并行的线程），不挡住就会把「已生成」又盖回「未生成」。
   */
  const loadSeq = useRef<Record<string, number>>({});

  /** 只读缓存，绝不调 API */
  const loadCached = useCallback(
    async (k: AnalysisKind, l: Lang) => {
      const key = keyOf(k, l);
      const seq = (loadSeq.current[key] = (loadSeq.current[key] ?? 0) + 1);
      try {
        const res = await invoke<{
          exists: boolean;
          model?: string;
          createdAt?: string;
          basedOn?: string | null;
          result?: unknown;
        }>("get_analysis", { videoId, kind: key });
        if (loadSeq.current[key] !== seq) return; // 这一项后来又读过一次：以那次为准
        if (!res.exists) {
          setData((d) => {
            const n = { ...d };
            delete n[key];
            return n;
          });
          setStatus((s) => ({ ...s, [key]: "idle" }));
          return;
        }
        setData((d) => ({ ...d, [key]: res.result }));
        setStatus((s) => ({ ...s, [key]: "done" }));
        setMeta((m) => ({
          ...m,
          [key]: { model: res.model, createdAt: res.createdAt, basedOn: res.basedOn },
        }));
      } catch {
        /* 首次可能还没有表 */
      }
    },
    [videoId]
  );

  // 切换内容 / 语言信息变化时：把**所有该生成的版本**都读一遍缓存。
  //
  // 为什么一次读全部 8 个键（5 类目标版 + 3 类原文版；术语表 / 知识点没有原文版）：
  //   1. 界面据此知道"批量是否已完整" → 决定按钮是「生成分析」还是「重新分析」
  //      （用户要求：首次一键生成全部；**全部生成完**按钮才变重新分析。
  //       之前只看当前分类，会出现"当前分类有、其它没有"时永远点不到生成全部）
  //   2. 状态一览（等待/生成中/已完成）一进来就有真实初值
  // 全是本地 DB 读，没有网络请求。
  const loadAllCached = useCallback(async () => {
    const keys: { k: AnalysisKind; l: Lang }[] = [];
    for (const k of KINDS) keys.push({ k, l: "target" });
    if (!sameLanguage) for (const k of ORIG_KINDS) keys.push({ k, l: "orig" });
    // 答疑（按需产物，只有目标语言版）也要读：原来漏了它 —— 重新打开这节课后，生成过的答疑显示成
    // "还没有答疑内容"，答疑页的导出按钮也一直是灰的（2026-10-25 做"逐类导出"时发现）
    keys.push({ k: "qa" as AnalysisKind, l: "target" });
    setData({});
    setErrs({});
    setStatus({});
    setMeta({});
    await Promise.all(keys.map((x) => loadCached(x.k, x.l)));
  }, [loadCached, sameLanguage]);

  useEffect(() => {
    void loadAllCached();
  }, [loadAllCached]);

  // 任务**成功**结束 → 从库里重读那一项（用户 2026-12-10："第一次生成有几项显示未生成，点一下一秒就好"）。
  // 面板带 key（App.tsx），切「文字」/ 去「文件分析」/ 换录音都会**重建**；任务却可能是旧面板发起的 ——
  // 它完成时只写进已经拆掉的旧面板，新面板一直停在打开那一刻读到的"未生成"。
  // 所以完成通知走模块级的任务仓库（onJobDone），由**当前显示的**面板去库里读。
  useEffect(
    () =>
      onJobDone((vid, kind) => {
        if (vid !== videoId) return;
        const isOrig = kind.endsWith("@orig");
        const k = (isOrig ? kind.slice(0, -"@orig".length) : kind) as AnalysisKind;
        void loadCached(k, isOrig ? "orig" : "target");
        // 原文版成功 = 它的底稿（目标语言版）此刻一定在库里 —— 后端可能刚替它重新生成过
        // （analysis_flow 的 ensure_target_analysis）。目标版那一格如果停在"失败"，清掉失败记录、重读
        // （用户 2026-12-10："有几项显示失败，全部跑完点重试一秒就好"）。
        if (isOrig) {
          const tKey = keyOf(k, "target");
          if (jobsOf(vid).get(tKey)?.phase === "error") forget(jobKey(vid, tKey));
          void loadCached(k, "target");
        }
      }),
    [loadCached, videoId]
  );

  // 目标语言变了 → 立刻重新判定原文版是否该隐藏（用户要求"当场重新判定"）
  useEffect(() => {
    if (sameLanguage && lang === "orig") setLang("target");
  }, [sameLanguage, lang]);

  /**
   * 未精校确认闸门（用户 2026-09 第八部分）：覆盖「生成分析」「补生成」「单分类重新生成」
   * 全部会产出分析内容的入口 —— 它们最终都落到 runOne/generateAll，这里统一拦一道。
   * 确定 → 照常用缓存版文本生成（不降级、不阻塞）；取消 → 什么都不写。
   */
  const [pendingRun, setPendingRun] = useState<(() => void) | null>(null);
  const guard = useCallback(
    (action: () => void) => {
      if (transcriptRefined) {
        action();
        return;
      }
      setPendingRun(() => action);
    },
    [transcriptRefined]
  );

  /** 正在导出哪一种格式（null = 没在导出）：用来禁用按钮并显示省略号 */
  const [busyExport, setBusyExport] = useState<"md" | "docx" | "pdf" | null>(null);

  /**
   * 知识点清单里的「已掌握」勾选。
   *
   * 存 localStorage 而不是数据库：这是**纯个人的复习临时状态**，
   * 不上传、不进分析、也不该跟着"删内容/重装"折腾；换条录音各有各的一份。
   * 键是 `tn-known:<videoId>`，值是这个内容里被勾上的知识点名列表。
   *
   * ⚠️ 值里存的是**裸名字**（不带 videoId）：videoId 已经在 localStorage 的键里了。
   * 渲染勾选态时必须用同一个键（`known.has(c.name)`）—— 2026-09-26 修过一次
   * 两边不一致导致"点了不出勾"的 bug，别再加前缀。
   */
  const [known, setKnown] = useState<Set<string>>(new Set());
  useEffect(() => {
    try {
      const raw = localStorage.getItem(`tn-known:${videoId}`);
      setKnown(new Set<string>(raw ? (JSON.parse(raw) as string[]) : []));
    } catch {
      setKnown(new Set());
    }
  }, [videoId]);

  const toggleKnown = (name: string, on: boolean) => {
    setKnown((cur) => {
      const n = new Set(cur);
      if (on) n.add(name);
      else n.delete(name);
      try {
        localStorage.setItem(`tn-known:${videoId}`, JSON.stringify([...n]));
      } catch {
        /* 存不了就算了，不影响勾选本身 */
      }
      return n;
    });
  };

  /**
   * 导出复习文档（md / docx / pdf）—— **只导出当前标签**（2026-10-25 用户：摘要和精讲不要合在一份文件里），
   * 中文还是原文跟着「内容版本」开关（术语表 / 知识点 / 答疑只有一个版本）。排版与这里的阅读版式一致（export_doc.py）。
   *
   * 后端会弹**原生保存对话框**，用户取消时返回空串 —— 那种情况不算失败，
   * 所以这里分开处理（取消只打一行普通日志，不要报红）。
   */
  const exportAs = useCallback(
    async (format: "md" | "docx" | "pdf") => {
      if (busyExport !== null || kind === "chat") return;
      setBusyExport(format);
      onLog(`正在导出 .${format}…`);
      try {
        const dest = await invoke<string>("export_analysis", {
          videoId,
          format,
          kind,
          lang: kind === "qa" ? "target" : effectiveLang,
        });
        if (dest) onLog(`已导出复习文档：${dest}`, "ok");
        else onLog("已取消导出");
      } catch (e) {
        onLog(`导出失败：${e}`, "err");
      } finally {
        setBusyExport(null);
      }
    },
    [busyExport, onLog, videoId, kind, effectiveLang]
  );

  // 当前正在看的录音（切录音后旧的 await 回来时用来判断"该不该写这块界面"）
  const videoIdRef = useRef(videoId);
  videoIdRef.current = videoId;

  /** 生成**一个** (kind, lang)：失败只影响自己 */
  const runOne = useCallback(
    async (k: AnalysisKind, l: Lang, force: boolean) => {
      if (!aiReady) {
        const msg = "还没有配置 AI。请到「设置 → AI 分析」填 API Key 并打开开关。";
        setErrs((e) => ({ ...e, [keyOf(k, l)]: msg }));
        onLog("AI 未配置：转写与实时字幕不受影响，只有分析需要 API", "err");
        return;
      }
      if (l === "orig" && sameLanguage) {
        // 双保险：后端也会拒绝（避免白白花掉一倍 token）
        setErrs((e) => ({ ...e, [keyOf(k, l)]: "源语言与目标语言相同，不需要原文版" }));
        return;
      }
      const key = keyOf(k, l);
      // 记下"这次是给哪条录音生成的"：这是**不串台**的关键。
      // 任务在后端照跑到底（结果照样存库），但只有还停留在这条录音上时，
      // 才把结果写进界面；否则等用户切回来由 loadCached 从库里读回来。
      const myVideoId = videoId;
      setStatus((s) => ({ ...s, [key]: "running" }));
      setErrs((e) => {
        const n = { ...e };
        delete n[key];
        return n;
      });
      // 记进**模块级**的任务仓库：切走再切回来，"生成中"还在（后端本来也没停）
      try {
        const res = await runAnalysisJob<{
          cached: boolean;
          model?: string;
          createdAt?: string;
          basedOn?: string | null;
          result: unknown;
        }>(invoke, myVideoId, key, force, title);
        if (videoIdRef.current !== myVideoId) return; // 人已经切到别的录音了
        setData((d) => ({ ...d, [key]: res.result }));
        setStatus((s) => ({ ...s, [key]: "done" }));
        setMeta((m) => ({
          ...m,
          [key]: { model: res.model, createdAt: res.createdAt, basedOn: res.basedOn },
        }));
        onLog(res.cached ? `读取已生成的缓存（${key}）` : `生成完成（${key}）`, "ok");
        // 原文版成功后刷新目标版那一格：在上面的 onJobDone 订阅里做（面板重建过也生效）
      } catch (e) {
        const msg = String(e);
        if (videoIdRef.current === myVideoId) {
          setStatus((s) => ({ ...s, [key]: "error" }));
          setErrs((er) => ({ ...er, [key]: msg }));
        }
        onLog(`生成失败（${key}）：${msg}`, "err");
      }
    },
    [aiReady, onLog, sameLanguage, videoId, title]
  );

  /**
   * 「生成分析」/「补生成缺失项」：生成**还没有的**分类（未生成 / 失败的），已生成的一律不碰。
   * 原文版与目标版一起补；同语言时原文版在入口就被排除（后端也会拒绝）。
   * 逐类状态可见，单类失败不影响其它类。
   *
   * ⚠️ 2026-10-15 改成"只跑缺的"（用户："全部一起太烧钱了"）：
   * 原来对已生成的也会再走一遍 —— 提示词或思考档位一变，它们在缓存键上就算"过期"，
   * 点一次「补生成」（比如只想补知识点）就会把章节 / 术语表 / 摘要悄悄全部重跑、重新花钱。
   * 想重做某一类，用「重新分析」（只重跑当前那一类）；旧版精讲有自己的「生成新版精讲」按钮。
   *
   * 顺序是省钱的要害（别改回"全部同时发"）：DeepSeek 的前缀缓存要先有一个请求把
   * 「system + 转写稿」建成缓存，后面的请求才命中（命中的输入单价是未命中的 1/50）；
   * 而且 **开思考 / 关思考两种请求的缓存是分开的**（2026-10-15 实测：关思考的第一次调用命中率 0%）。
   * 所以按思考开关分组，每组"先跑一个、其余再并发"：
   *   A 开思考：章节 → 摘要、精讲（章节最快，先把前缀建好）
   *   B 关思考：知识点 → 术语表（与 A 同时跑）
   *   C 原文版（关思考，要等底稿落库）：章节原文 → 其余（多半还能命中 B 留下的缓存）
   * （章节 / 术语用 60k 字符的稿子、其余用 120k：一般长度的课两者是同一份，长课各建各的。）
   */
  const generateAll = useCallback(
    async (pending: { k: AnalysisKind; l: Lang }[]) => {
      if (pending.length === 0) return;
      // 排队状态记进**模块级**任务仓库（不是面板 state）：面板中途重建（切「文字」、去「文件分析」…）后，
      // 还没轮到的几项照样显示「等待中」，不会变成「未生成」（用户 2026-12-10）
      const keys = pending.map((j) => keyOf(j.k, j.l));
      for (const key of keys) markQueued(videoId, key, title);
      const pick = (l: Lang, order: AnalysisKind[]) =>
        order.flatMap((k) => pending.filter((j) => j.k === k && j.l === l));
      const warmThenRest = async (list: { k: AnalysisKind; l: Lang }[]) => {
        if (list.length === 0) return;
        await runOne(list[0].k, list[0].l, false);
        await Promise.all(list.slice(1).map((j) => runOne(j.k, j.l, false)));
      };
      try {
        await Promise.all([
          warmThenRest(pick("target", ["chapters", "summary", "structure"])),
          warmThenRest(pick("target", ["concepts", "glossary"])),
        ]);
        await warmThenRest(pick("orig", ["chapters", "summary", "structure"]));
      } finally {
        // 没轮到就提前返回的（AI 没配置、原文版因同语言被跳过）别一直挂着「等待中」
        clearQueued(videoId, keys);
      }

      await loadLanguages(); // 生成完刷新"上次生成语言"，供切换提示用
    },
    [loadLanguages, runOne, videoId, title]
  );

  /** 「重新分析」：**只重跑当前选中的那一类**（当前显示哪个语言版本就重跑哪个） */
  const regenerateOne = useCallback(
    () => runOne(aKind, effectiveLang, true),
    [kind, effectiveLang, runOne]
  );

  const hasCurrent = stOf(curKey) === "done" && data[curKey] != null;
  /**
   * 峰谷提示：**每次渲染都重算**（不缓存）。
   * 为什么不用 useMemo：面板可能开着好几个小时，缓存的结论会过期 ——
   * 而这个计算只是一个 Date 加两次比较，重算的代价可以忽略。
   *
   * ⚠️ 但它必须**自己随时间刷新**（用户 2026-10-08 报"低谷/高峰提示不会变"）：
   * 原来只是每次渲染时算一次 —— 面板开着不动就永远停在上次的值（跨过高峰时段也不变）。
   * 现在挂一个 60 秒的定时器（原地 setState 触发重渲染），跨时段一分钟内就会更新 ✅。
   */
  const [peak, setPeak] = useState(() => peakInfo());
  useEffect(() => {
    const timer = window.setInterval(() => setPeak(peakInfo()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  /**
   * 该产出的**完整清单**（术语表 / 知识点没有原文版）。
   * 顺序：5 个目标语言版 → 3 个原文版，与界面上列的顺序一致。
   */
  const expected: { k: AnalysisKind; l: Lang }[] = [
    ...KINDS.map((k) => ({ k, l: "target" as Lang })),
    ...(sameLanguage ? [] : ORIG_KINDS.map((k) => ({ k, l: "orig" as Lang }))),
  ];
  const batchComplete = expected.every(({ k, l }) => stOf(keyOf(k, l)) === "done");
  /**
   * 覆盖清单是否展开：用户点过就听用户的；否则「全部齐全」时收起、其余（缺项 / 失败 / 生成中）展开。
   * 齐全状态一变（比如某项失败了、或补齐了）就回到默认 —— 出问题时总能看到是哪一项。
   */
  const [covOpen, setCovOpen] = useState<boolean | null>(null);
  useEffect(() => setCovOpen(null), [batchComplete, videoId]);
  const covShown = covOpen ?? !batchComplete;
  // 注意：**不能**只看本地 status —— 后台任务仓库里"正在跑"的那些
  // （切过录音、界面 state 被重置过）也要算进"忙"，否则按钮会误变成可点。
  const anyBusy = expected.some(({ k, l }) => {
    const s = stOf(keyOf(k, l));
    return s === "running" || s === "queued";
  });
  /** 「对话」标签不是分析产物：生成按钮、覆盖清单、语言版本对它都没意义 */
  const isChat = kind === "chat";
  /**
   * 「答疑」是**按需生成**的，不参与「生成分析」批量、也不进覆盖清单：
   * 它的输入是"用户标记的段落"，没标记就没东西可讲。所以它和「对话」一样，要隐藏批量按钮与覆盖清单。
   * （知识点原来也是按需的：默认从已有分析汇总 + 可选「试试用 AI 整理」；2026-10-15 用户要求
   *   并进批量，汇总版与那个按钮一起去掉 —— 汇总出来的其实就是术语表换个样子。）
   */
  const isOnDemand = kind === "qa";
  const hideBatchUI = isChat || isOnDemand;
  const verLabel = (l: Lang) => (l === "orig" ? "原文" : langLabel);
  /** 缺失（还没生成）与失败，都要能在清单里一眼看出 */
  const missing = expected.filter(({ k, l }) => stOf(keyOf(k, l)) === "idle");
  const failed = expected.filter(({ k, l }) => stOf(keyOf(k, l)) === "error");
  /** 「生成分析」/「补生成缺失项」要跑的：缺的 + 失败的（已生成的不碰，见 generateAll） */
  const pendingJobs = expected.filter(({ k, l }) => {
    const s = stOf(keyOf(k, l));
    return s === "idle" || s === "error";
  });
  const doneCount = expected.filter(({ k, l }) => stOf(keyOf(k, l)) === "done").length;

  /**
   * 生成进度（用户 2026-09-29 报「首次生成不成功、要再点第二次补生成才成功」）。
   *
   * 真相是**没有失败，只是看不见**：一次「生成分析」= 7 类、长课上摘要还要分块，
   * 实测要跑好几分钟；界面里只有每类的一个 ⏳，日志控制台默认还是折叠的。
   * 用户等不到结果，就以为失败了、再去点补生成 —— 那一按又要真调一次模型（多花钱）。
   * 所以这里把"正在跑、跑到第几类、已经跑了多久"直接摆在按钮旁边，
   * 并说清"可以离开这个页面"（任务在后端跑，切页面/切录音都不会中断）。
   */
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!anyBusy) return;
    const id = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(id);
  }, [anyBusy]);
  const runningSince = [...bgJobs.values()]
    .filter((j) => j.phase === "running")
    .map((j) => j.startedAt);
  const elapsedSec = runningSince.length
    ? Math.max(0, Math.round((nowMs - Math.min(...runningSince)) / 1000))
    : 0;
  /** 目标语言换过、但已有内容还是旧语言生成的时候给个提示 */
  const langStale =
    !!langInfo?.lastAnalysisLang && langInfo.lastAnalysisLang !== targetLang && hasCurrent;

  /**
   * "已生成但内容为空"：稿子里确实没有可抽的东西（比如只有两句问候语的内容
   * 抽不出术语/步骤）。这**不是失败** —— 后端现在返回空结果而不是报错，
   * 覆盖清单上也照旧算"已生成"。
   */
  const isEmptyResult = (k: AnalysisKind, v: unknown): boolean => {
    if (v == null) return false;
    if (k === "chapters" || k === "glossary") return Array.isArray(v) && v.length === 0;
    if (k === "concepts") return ((v as ConceptsResult).items?.length ?? 0) === 0;
    if (k === "summary") {
      const s = v as SummaryResult;
      return (s.points?.length ?? 0) === 0 && !(s.overview ?? "").trim();
    }
    const s = v as StructureResult;
    return (
      !isLesson(s) &&
      (s.flows?.length ?? 0) === 0 &&
      (s.comparisons?.length ?? 0) === 0 &&
      (s.highlights?.length ?? 0) === 0
    );
  };

  /** 当前标签这一项（含内容版本）有没有可导出的内容 —— 没生成 / 生成了但是空的，导出按钮都置灰 */
  const exportKey = kind === "qa" ? "qa" : curKey;
  const exportVal = data[exportKey];
  const canExport =
    !isChat &&
    exportVal != null &&
    (kind === "qa"
      ? ((exportVal as { items?: unknown[] }).items?.length ?? 0) > 0
      : !isEmptyResult(aKind, exportVal));
  const exportName =
    (TABS.find((t) => t.k === kind)?.label ?? "") +
    (kind !== "qa" && effectiveLang === "orig" && !singleVersion(kind) ? "（原文）" : "");

  /** 「导出 .md / .docx / .pdf」一组按钮：工具栏里一份；答疑页没有工具栏，放在它底部的操作行里 */
  const exportButtons = () => (
    <>
      <span className="tools-label" style={{ marginLeft: 16 }}>导出</span>
      <div className="lang-switch" title={`把当前的「${exportName}」导出成一份复习文档（排版同这里）`}>
        {(["md", "docx", "pdf"] as const).map((f) => (
          <button
            key={f}
            className="seg"
            disabled={anyBusy || busyExport !== null || !canExport}
            onClick={() => exportAs(f)}
            title={
              !canExport
                ? `「${exportName}」还没有内容，先生成再导出`
                : f === "md"
                ? `导出「${exportName}」为 Markdown（.md）`
                : f === "docx"
                ? `导出「${exportName}」为 Word 文档（.docx，A4）`
                : `导出「${exportName}」为 PDF（A4，中文可选中、可直接打印）`
            }
          >
            {busyExport === f ? "…" : `.${f}`}
          </button>
        ))}
      </div>
    </>
  );

  /** 渲染某个分类的内容（按语言版本） */
  const renderBody = (k: AnalysisKind, l: Lang) => {
    const key = keyOf(k, l);
    const val = data[key];
    const st = stOf(key);

    if (st === "running" || st === "queued") {
      const stage = stageOf(key);
      return (
        <div className="analysis-empty">
          {st === "queued"
            ? `排队中…${l === "orig" ? "（原文版）" : ""}`
            : stage === "base"
            ? `正在等${langLabel}版生成完：原文版以它为底稿逐条改写，之后才开始（精讲要多等一会儿，不用点重试）`
            : stage === "dup"
            ? "同一类已经在生成（刚才点过一次，或原文版正在替它生成底稿）：等它完成后直接用它的结果，不会重复扣费"
            : `生成中…${l === "orig" ? "（原文版）" : ""}`}
        </div>
      );
    }
    if (st === "error") {
      return (
        <div className="analysis-empty">
          <div className="analysis-err">{errOf(key) ?? "生成失败"}</div>
          <button className="small" style={{ width: "auto", marginTop: 8 }} onClick={() => guard(() => runOne(k, l, true))}>
            重试这一类
          </button>
        </div>
      );
    }
    if (val == null) {
      return (
        <div className="analysis-empty">
          还没有{langLabel === "中文" ? "" : langLabel}
          {labelOfKind(k)}{l === "orig" ? "（原文版）" : ""}。点右上「生成分析」——
          一次会把 章节 / 术语表 / 摘要 / 精讲 / 知识点 全部生成
          {l === "orig" || !sameLanguage ? "（含原文版）" : ""}。
          <br />
          只想补这一项：点上方覆盖清单里它后面的「补生成」。
        </div>
      );
    }
    if (isEmptyResult(k, val)) {
      // 已生成、只是这类内容里没有可抽的东西 —— 明确说清"不是失败"
      const what =
        k === "glossary"
          ? "术语"
          : k === "structure"
          ? "可讲解的课程内容"
          : k === "summary"
          ? "要点"
          : k === "concepts"
          ? "知识点"
          : "章节";
      return (
        <div className="analysis-empty">
          已生成：这段内容里没有可抽取的{what}（不是失败，覆盖清单里算已完成）。
          <br />
          内容太短或本就没有可整理的{what}时会出现这种情况。
        </div>
      );
    }

    if (k === "chapters") {
      const ch = val as Chapter[];
      return (
        <>
          {ch.map((c, i) => (
            <div className="chapter-row" key={i} onClick={() => onSeek(c.start_ms)}>
              <span className="chapter-idx">{i + 1}</span>
              <span className="chapter-time">{fmtTime(c.start_ms)}</span>
              <span className="chapter-title">
                {c.title}
                {c.note && <span className="chapter-note">{c.note}</span>}
              </span>
              <span className="jump">跳转 ▸</span>
            </div>
          ))}
        </>
      );
    }

    if (k === "glossary") {
      const terms = val as Term[];
      return (
        <table className="glossary">
          <thead>
            <tr>
              {SHOW_REFS && <th style={{ width: 62 }}>时间</th>}
              <th>原词</th>
              <th>中文</th>
            </tr>
          </thead>
          <tbody>
            {terms.map((t, i) => (
              <tr key={i} onClick={() => t.start_ms != null && onSeek(t.start_ms)}>
                {SHOW_REFS && (
                  <td className="glossary-time">{t.start_ms != null ? fmtTime(t.start_ms) : "—"}</td>
                )}
                <td className="glossary-term">
                  {t.term}
                  {t.note && <div className="glossary-note">{t.note}</div>}
                </td>
                <td>{t.zh}</td>
              </tr>
            ))}
          </tbody>
        </table>
      );
    }

    // ---- 摘要 / 精讲 / 知识点：阅读版式（用户 2026-10-15："字太靠近边框、精讲的标题跑到框外"，
    //      参考他给的学习文档样式重做：居中阅读栏 + 大标题分节 + 提示框 + 编号列表 / 步骤线 + 圆角表格）。
    //      原来的 .sum-block / .flow-block 是"有边框没内边距"的玻璃卡，标题就贴在边框上。
    if (k === "summary") {
      const s = val as SummaryResult;
      return (
        <article className="rd">
          {s.overview && (
            <section className="rd-overview">
              <div className="rd-eyebrow">本节概览</div>
              <p>{s.overview}</p>
            </section>
          )}
          {s.emphasis.length > 0 && (
            <Callout tone="warn" title="老师强调 / 可能考到">
              <ul className="rd-bullets">
                {s.emphasis.map((p, i) => (
                  <li key={i}>
                    <Rich text={p.text} />
                    <Refs refs={p.refs_ms} onSeek={onSeek} />
                  </li>
                ))}
              </ul>
            </Callout>
          )}
          {s.points.length > 0 && (
            <section className="rd-sec">
              <h3 className="rd-h">
                要点<span className="rd-count">{s.points.length}</span>
              </h3>
              <ol className="rd-points">
                {s.points.map((p, i) => (
                  <li key={i}>
                    <span className="rd-num">{i + 1}</span>
                    <div className="rd-text">
                      <Rich text={p.text} />
                      <Refs refs={p.refs_ms} onSeek={onSeek} />
                    </div>
                  </li>
                ))}
              </ol>
            </section>
          )}
        </article>
      );
    }

    if (k === "concepts") {
      const items = (val as ConceptsResult).items ?? [];
      const mastered = items.filter((c) => known.has(c.name)).length;
      const perLevel = (lv: string) => items.filter((c) => c.level === lv).length;
      return (
        <article className="rd">
          <div className="kp-summary">
            <span className="kp-score">
              已掌握 <b>{mastered}</b> / {items.length}
            </span>
            <span className="kp-bar" aria-hidden>
              <span style={{ width: `${items.length ? (mastered / items.length) * 100 : 0}%` }} />
            </span>
            {(["重点", "易错", "基础"] as const)
              .filter((lv) => perLevel(lv) > 0)
              .map((lv) => (
                <span key={lv} className={`kp-level ${LEVEL_CLASS[lv]}`}>
                  {lv} {perLevel(lv)}
                </span>
              ))}
          </div>
          <div className="kp-hint">点一行就能勾「已掌握」（只记在本机，不上传）</div>
          <ul className="kp-list">
            {items.map((c, i) => {
              const on = known.has(c.name);
              return (
                <li key={i} className={on ? "on" : ""}>
                  {/* 整行是 <label>：点哪里都只翻一次勾（浏览器原生行为），不用再手动拦行点击。
                      ⚠️ 勾选键必须和 toggleKnown 存进去的**完全一致**（裸名字，见 known 的注释）。 */}
                  <label className="kp-item">
                    <input
                      type="checkbox"
                      className="kp-check"
                      checked={on}
                      onChange={(e) => toggleKnown(c.name, e.target.checked)}
                    />
                    <span className="kp-body">
                      <span className="kp-name">{c.name}</span>
                      {c.note && <span className="kp-note">{c.note}</span>}
                    </span>
                    {c.level && <span className={`kp-level ${LEVEL_CLASS[c.level] ?? ""}`}>{c.level}</span>}
                  </label>
                  <Refs refs={c.refs_ms} onSeek={onSeek} />
                </li>
              );
            })}
          </ul>
        </article>
      );
    }

    const st2 = val as StructureResult;
    if (isLesson(st2)) return <LessonView doc={st2} onSeek={onSeek} />;
    // ---- 旧版精讲（2026-10-15 之前生成的"流程 + 对照 + 重点"）：照常显示，顶上提示可以升级 ----
    return (
      <article className="rd">
        <div className="ls-upgrade">
          <span>
            这是旧版精讲（只有步骤 / 对照）。新版是一份讲义：导读、分节讲解、概念、时间线、思考题、回顾要点。
          </span>
          <button
            className="small"
            disabled={anyBusy || !aiReady}
            onClick={() =>
              guard(async () => {
                // 原文版是照着目标版逐条改写的：先重做目标版，原文版再跟着改写（它的缓存键带底稿指纹，会自动判为过期）
                await runOne("structure", "target", true);
                if (!sameLanguage) await runOne("structure", "orig", false);
              })
            }
          >
            生成新版精讲
          </button>
        </div>
        {(st2.flows ?? []).map((f, fi) => (
          <section className="rd-sec" key={`f${fi}`}>
            <h3 className="rd-h">
              <span className="rd-tag">流程</span>
              {f.title}
            </h3>
            <ol className="rd-steps">
              {f.steps.map((s, si) => (
                <li key={si}>
                  <span className="rd-step-dot">{si + 1}</span>
                  <div className="rd-step-card">
                    <Rich text={s.text} />
                    <Refs refs={s.refs_ms} onSeek={onSeek} />
                  </div>
                </li>
              ))}
            </ol>
          </section>
        ))}
        {(st2.comparisons ?? []).map((c, ci) => (
          <section className="rd-sec" key={`c${ci}`}>
            <h3 className="rd-h">
              <span className="rd-tag cmp">对照</span>
              {c.title}
            </h3>
            <div className="rd-table-wrap">
              <table className="rd-table">
                <thead>
                  <tr>
                    <th className="rd-aspect">对比项</th>
                    <th>{c.left_title || "左"}</th>
                    <th>{c.right_title || "右"}</th>
                  </tr>
                </thead>
                <tbody>
                  {c.rows.map((r, ri) => (
                    <tr key={ri}>
                      <th scope="row" className="rd-aspect">
                        {r.aspect || "—"}
                      </th>
                      <td>{r.left}</td>
                      <td>{r.right}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <Refs refs={c.refs_ms} onSeek={onSeek} />
          </section>
        ))}
        {(st2.highlights?.length ?? 0) > 0 && (
          <Callout tone="key" title="重点">
            <ul className="rd-bullets">
              {(st2.highlights ?? []).map((p, i) => (
                <li key={i}>
                  <Rich text={p.text} />
                  <Refs refs={p.refs_ms} onSeek={onSeek} />
                </li>
              ))}
            </ul>
          </Callout>
        )}
      </article>
    );
  };

  const curMeta = meta[curKey];

  // ---------------- 答疑（只针对用户标记的段落） ----------------
  //
  // 为什么单独一段而不是并进 renderBody：它的输入不是整篇稿子，
  // 产物结构也不同（逐条讲解 + 复习建议），而且**没标记时不能生成**。
  const qaKey = "qa";
  const qaData = data[qaKey] as
    | { items?: { point: string; explain: string; refs_ms: number[] }[]; advice?: string }
    | undefined;
  const qaSt = stOf(qaKey);
  const renderQa = () => {
    if (qaSt === "running" || qaSt === "queued") {
      return <div className="analysis-empty">正在逐条讲解你标记的地方…</div>;
    }
    if (qaSt === "error") {
      return (
        <div className="analysis-empty">
          <div className="analysis-err">{errOf(qaKey) ?? "生成失败"}</div>
          <button
            className="small"
            style={{ width: "auto", marginTop: 8 }}
            onClick={() => guard(() => runOne("qa" as AnalysisKind, "target", true))}
          >
            重试
          </button>
        </div>
      );
    }
    if (!qaData?.items?.length) {
      return (
        <div className="analysis-empty">
          还没有答疑内容。
          <br />
          先在内容页的「字幕列表」里，点每行左边的「☆」标出没听懂的地方，再回到这里点
          「归纳我标记的地方」—— 只会把标记的那几句（连前后各一句）发给 AI，
          比整篇分析便宜得多。
          <br />
          <button
            className="small"
            style={{ width: "auto", marginTop: 10 }}
            onClick={() => guard(() => runOne("qa" as AnalysisKind, "target", true))}
          >
            归纳我标记的地方
          </button>
        </div>
      );
    }
    return (
      <article className="rd">
        {qaData.items.map((it, i) => (
          <section className="rd-qa" key={i}>
            <div className="rd-eyebrow">
              标记 {i + 1}
              <Refs refs={it.refs_ms} onSeek={onSeek} />
            </div>
            <blockquote className="rd-quote">{it.point}</blockquote>
            <p className="rd-para">{it.explain}</p>
          </section>
        ))}
        {qaData.advice && (
          <Callout tone="key" title="复习建议">
            <p className="rd-para">{qaData.advice}</p>
          </Callout>
        )}
        <div className="analysis-row-actions">
          <button
            className="small"
            style={{ width: "auto" }}
            onClick={() => guard(() => runOne("qa" as AnalysisKind, "target", true))}
            disabled={anyBusy}
          >
            重新归纳（标记改了之后点这个）
          </button>
          {exportButtons()}
        </div>
      </article>
    );
  };

  return (
    <div className="analysis">
      <div className="analysis-head">
        {/* 标签组放进一条"凹槽"里，选中项是凹槽里的透镜（用户 2026-10-15：原来每个标签单独一块、
            带描边和投影，选中 / 未选中边缘都有"突起"） */}
        <div className="tab-track" role="tablist">
        {TABS.map((t) => {
          // 状态只查一次（原来 running 和 error 各查一遍 = 每个标签两次 Map 组装）
          const st = stOf(tabKeyOf(t.k, lang));
          return (
            <button
              key={t.k}
              className={`tab ${kind === t.k ? "on" : ""}`}
              onClick={() => setKind(t.k)}
              title={t.hint}
            >
              {t.label}
              {st === "running" && " ⏳"}
              {st === "error" && " ⚠"}
            </button>
          );
        })}
        </div>
        <span className="analysis-spacer" />
        {/* 生成进度：摆在这里，用户不用去翻折叠的日志（用户 2026-09-29 报"首次不成功"） */}
        {anyBusy && (
          <span
            className="analysis-progress"
            title="任务在后端跑：可以切到别的内容、甚至关掉这个页面，回来时状态还在，结果照样落库。"
          >
            生成中 {doneCount}/{expected.length} 类 · 已用 {fmtTime(elapsedSec * 1000)}
          </span>
        )}
        {/* 当前时段提示（用户 2026-09 定）：
            和标签同一行、在「生成分析」按钮左侧，「不单独占一行」 ——
            单独一行会挤压正文。只报状态（两个词），不解释；想细看悬停有说明。
            字号比标签再小 1pt，作为状态提示而不是内容。 */}
        <span
          className="analysis-peak"
          data-peak={peak.peak ? "1" : "0"}
          title={
            "官方按 UTC 划分：周一至周五 01:00–04:00 与 06:00–10:00 为高峰" +
            "（北京时间 09–12 / 14–18），其余时间与周末为低谷；" +
            "高峰时输入/输出单价都约为低谷的两倍。"
          }
        >
          当前时段为：{peak.label}
        </span>

        {/* 知识点原来在这里有「汇总不花钱…」说明 +「试试用 AI 整理知识点」按钮；
            2026-10-15 起知识点随「生成分析」一起生成，两者都去掉（用户要求），用下面同一个按钮。 */}
        {!hideBatchUI && (batchComplete ? (
          <button
            className="small"
            onClick={() => guard(regenerateOne)}
            disabled={anyBusy}
            title={`只重跑当前这一类（${labelOfKind(kind)} · ${
              effectiveLang === "orig" ? "原文" : langLabel
            }），其它分类不动`}
          >
            {anyBusy ? "生成中…" : "重新分析"}
          </button>
        ) : (
          <button
            className="small"
            onClick={() => guard(() => generateAll(pendingJobs))}
            disabled={anyBusy}
            title="生成还没有的分类：章节 / 术语表 / 摘要 / 精讲 / 知识点（含原文版）；已生成的不会重跑"
          >
            {anyBusy ? "生成中…" : "生成分析"}
          </button>
        ))}
      </div>

      {/* 语言控件行（从头部挪出来的）：目标语言 + 中文/原文 全局切换。
          原先全挤在标签那一行，会把最左边的「章节/术语表」挤出可视区。 */}
      {!hideBatchUI && (
      <div className="analysis-tools">
        <span className="tools-label">目标语言</span>
        <GlassSelect
          className="settings-input"
          style={{ width: 110, flex: "0 0 auto" }}
          value={targetLang}
          onChange={(e) => onTargetLangChange(e.target.value)}
          title="目标语言（只对之后生成的分析生效；已生成的内容保持不变）"
        >
          {targetLangs.map((l) => (
            <option key={l.code} value={l.code}>
              {l.label}
            </option>
          ))}
        </GlassSelect>
        {!sameLanguage ? (
          <>
            <span className="tools-label" style={{ marginLeft: 12 }}>内容版本</span>
            <div className="lang-switch" title="切换所有分类的语言版本（原文版 = 用录音/文件原本的语言）">
              <button
                className={`seg ${effectiveLang === "target" ? "on" : ""}`}
                onClick={() => setLang("target")}
                disabled={singleVersion(kind)}
              >
                {langLabel}
              </button>
              <button
                className={`seg ${effectiveLang === "orig" ? "on" : ""}`}
                onClick={() => setLang("orig")}
                disabled={singleVersion(kind)}
                title={
                  kind === "glossary"
                    ? "术语表是词典性质，没有原文版"
                    : kind === "concepts"
                    ? "知识点只有一个版本：名称就是课堂原词，说明用目标语言"
                    : "用录音/文件原本的语言"
                }
              >
                原文
              </button>
            </div>
          </>
        ) : (
          <span className="settings-note" style={{ margin: 0, marginLeft: 12 }}>
            录音语言与目标语言相同，不需要原文版（已整体隐藏，也不会生成）
          </span>
        )}

        {/* 导出复习文档（用户 2026-09 要求三种格式都要；2026-10-25 起只导出**当前标签**，
            中文 / 原文跟着左边的「内容版本」）。当前这一项还没生成时禁用。 */}
        {exportButtons()}
      </div>
      )}

      {/* 2026-10-19：AI 分析用用户自己的 DeepSeek Key。
          没配 Key 时在分析页顶部放醒目的卡片，一键跳到 DeepSeek 开放平台（原来只有一行"还没有配置 AI 分析。去设置"）；
          配好后卡片收起。常驻入口在「设置 → AI 分析」顶部（用户指定的位置）。 */}
      {!aiReady && (
        <div className="ai-key-card">
          {/* 2026-10-20 用户：不限定 DeepSeek，只是推荐（设置里能选别的服务商） */}
          <div className="ai-key-title">🔑 AI 分析需要你自己的 AI 服务 API Key（推荐 DeepSeek，按用量付费，自行充值）</div>
          <div className="ai-key-actions">
            <button onClick={openDeepseek}>打开 DeepSeek 开放平台（登录 / 注册）</button>
            <button className="ghost" onClick={onOpenSettings}>
              我已有 Key，去设置填写
            </button>
          </div>
          <div className="ai-key-help">
            用 DeepSeek：登录后在左侧菜单点「API keys」→ 创建 → 复制，粘贴到「设置 → AI 分析」，余额不足时在左侧「充值」里充。
            用别家：在「设置 → AI 分析」里选服务商，再填它的 Key。
            <br />
            转写、翻译、实时字幕、录音都在本地运行，不需要 Key。
          </div>
        </div>
      )}

      {langStale && (
        <div className="analysis-warn">
          已经生成的内容还是用「{targetLangs.find((l) => l.code === langInfo?.lastAnalysisLang)?.label ?? langInfo?.lastAnalysisLang}
          」生成的。切换目标语言「不会」改动旧内容 —— 想按{langLabel}重做，请点右上「重新分析」。
        </div>
      )}

      {!hideBatchUI && kind === "glossary" && !sameLanguage && (
        <div className="analysis-meta">术语表是词典性质（原词 → 中文），不提供原文版。</div>
      )}
      {!hideBatchUI && kind === "concepts" && !sameLanguage && (
        <div className="analysis-meta">知识点只有一个版本：名称保留课堂原词，说明用{langLabel}。</div>
      )}

      {/* 覆盖清单：**常驻显示**该产出的 8 项（5 中文 + 3 原文）的逐项状态。
          以前只在"有状态"时才渲染，缺的那项（idle）直接不显示 ——
          于是用户看到"有的没生成"却不知道缺哪个，只能猜（正是这次报的 Bug）。
          现在缺什么、失败什么一目了然，且每项都能单独补生成。 */}
      {!hideBatchUI && (
      <div className={`coverage ${covShown ? "" : "folded"}`}>
        <div className="coverage-head">
          {/* 可折叠（用户 2026-10-15："生成完一次之后就没必要看状态了"）：
              全部齐全时默认收起成一行；缺项 / 失败 / 正在生成时默认展开；点这一行随时切换 */}
          <button
            className="cov-toggle"
            onClick={() => setCovOpen(!covShown)}
            aria-expanded={covShown}
            title={covShown ? "收起逐项状态" : "展开逐项状态"}
          >
            <svg className="cov-chev" viewBox="0 0 16 16" width="12" height="12" aria-hidden>
              <path d="M6 4l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            <span>
              分析覆盖：<b>{doneCount}/{expected.length}</b>
              {/* 有项目在跑时不能写「全部齐全」（用户 2026-12-10：5/8 还写着齐全，像是已经好了）：
                  「缺」只数未生成 + 失败的，在跑 / 排队的单独说 */}
              {anyBusy
                ? ` · 生成中（还有 ${expected.length - doneCount - missing.length - failed.length} 项）${
                    missing.length + failed.length > 0 ? `，缺 ${missing.length + failed.length} 项` : ""
                  }`
                : missing.length === 0 && failed.length === 0
                ? " · 全部齐全"
                : ` · 缺 ${missing.length + failed.length} 项`}
            </span>
          </button>
          {expected
            .filter(({ k, l }) => {
              const st = stOf(keyOf(k, l));
              return st === "idle" || st === "error";
            })
            .map(({ k, l }) => (
              <span key={keyOf(k, l)} className="cov-missing">
                {labelOfKind(k)}·{verLabel(l)}
              </span>
            ))}
          {!batchComplete && (
            <button
              className="link"
              onClick={() => guard(() => generateAll(pendingJobs))}
              disabled={anyBusy}
              title="只生成缺的和失败的那几项；已生成的不会重跑，不重复花钱"
            >
              {anyBusy ? "生成中…" : "补生成缺失项"}
            </button>
          )}
        </div>
        {covShown && (
        <div className="coverage-list">
          {expected.map(({ k, l }) => {
            const key = keyOf(k, l);
            const st = stOf(key);
            const stage = stageOf(key);
            const empty = st === "done" && isEmptyResult(k, data[key]);
            const txt =
              st === "idle"
                ? "未生成"
                : st === "queued"
                ? "等待中"
                : st === "running"
                ? stage === "base"
                  ? `等${langLabel}版…`
                  : stage === "dup"
                  ? "等上一次完成…"
                  : "生成中…"
                : st === "done"
                ? empty
                  ? "已生成（空）"
                  : "已生成"
                : "失败";
            return (
              <span
                className={`st-chip ${st} ${empty ? "void" : ""}`}
                key={key}
                title={
                  empty
                    ? "已生成：这段内容里没有可抽取的内容（不是失败）"
                    : st === "running" && stage === "base"
                    ? `原文版以${langLabel}版为底稿逐条改写：要先等${langLabel}版生成完，不用点重试`
                    : st === "running" && stage === "dup"
                    ? "同一类已经在生成：等它完成后直接用它的结果，不会重复扣费"
                    : undefined
                }
              >
                {labelOfKind(k)}·{verLabel(l)}：{txt}
                {/* 用户第九部分：精校完成后不自动重跑，但要标出"这份是基于未精校文本"的，
                    提示用户可重新生成；五类分析都要显示（台账在覆盖清单里） */}
                {meta[key]?.basedOn !== undefined && meta[key]?.basedOn !== "refined" && st === "done" && (
                  <span className="st-unrefined" title="这份分析是用实时缓存稿生成的，精校完成后可重新生成">
                    未精校
                  </span>
                )}
                {(st === "idle" || st === "error") && (
                  <button className="link" onClick={() => guard(() => runOne(k, l, false))}>
                    {st === "idle" ? "补生成" : "重试"}
                  </button>
                )}
              </span>
            );
          })}
        </div>
        )}
      </div>
      )}

      {!hideBatchUI && curMeta && (curMeta.model || curMeta.createdAt) && (
        <div className="analysis-meta">
          已生成
          {curMeta.model ? ` · ${curMeta.model}` : ""}
          {curMeta.createdAt ? ` · ${curMeta.createdAt.replace("T", " ").slice(0, 16)}` : ""}
          {effectiveLang === "orig"
            ? " · 原文版"
            : ` · 生成语言：${
                langInfo?.lastAnalysisLang
                  ? targetLangs.find((l) => l.code === langInfo.lastAnalysisLang)?.label ??
                    langInfo.lastAnalysisLang
                  : "未记录（旧版本生成）"
              }`}
        </div>
      )}

      {/* 未精校确认框（用户第八部分）：告知"此时生成的分析可能有瑕疵" */}
      {pendingRun && (
        <ConfirmDialog
          spec={{
            title: "文字还没校对完",
            body: "这条录音还在仔细校对中，现在用的是录音时的实时字幕。",
            detail:
              "现在生成的内容可能不够准确（用词、断句、专有名词都可能有偏差）。" +
              "确定现在就生成吗？也可以等校对完成后再生成。",
            confirmText: "仍然生成",
            cancelText: "取消",
          }}
          onConfirm={() => {
            const act = pendingRun;
            setPendingRun(null);
            act();
          }}
          onCancel={() => setPendingRun(null)}
        />
      )}

      <div className={`analysis-body ${isChat ? "chat-body" : ""}`}>
        {isChat ? (
          <ChatPanel
            videoId={videoId}
            onLog={onLog}
            aiReady={aiReady}
            onOpenSettings={onOpenSettings}
          />
        ) : kind === "qa" ? (
          renderQa()
        ) : (
          renderBody(kind as AnalysisKind, effectiveLang)
        )}
      </div>
    </div>
  );
}
