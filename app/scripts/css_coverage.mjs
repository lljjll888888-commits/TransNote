// 找"死规则"：把 css_shots.py 里的全部页面 × 状态在无头 Edge 里走一遍，记下每条样式规则有没有匹配到过任何元素。
//
// 为什么要它（2026-10-16 样式合并方案）：四层样式叠了 5000 多行，
// 很多旧规则早就被后面的文件完全盖住、或者对应的元素已经不存在了 —— 留在文件里只会误导人。
// 但"没匹配到"不等于"能删"：悬停 / 按下 / 聚焦 / 禁用、弹窗、报错、拖拽中这些状态截图里没有，
// 它们的规则也会显示成"没用到"。所以这里只出**候选清单**，删之前必须逐条看、并用 css_shots.py 证明删了没变化。
//
// 用法（在 TransNote 目录下；开发预览要先跑着：npm --prefix app run dev）：
//   node app/scripts/css_coverage.mjs [--only 关键字] [--out 报告.md]
import { spawn, execFileSync } from "node:child_process";
import { mkdtempSync, rmSync, writeFileSync, readFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, basename } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const APP = dirname(HERE);
const PY = join(APP, "runtime", "venv", "Scripts", "python.exe");
const EDGE = "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe";
const FILES = ["tokens.css", "base.css", "shell.css", "transcript.css", "analysis.css", "chat.css", "settings.css", "files.css", "overlays.css"];
const args = process.argv.slice(2);
const only = args.includes("--only") ? args[args.indexOf("--only") + 1] : "";
const outPath = args.includes("--out") ? args[args.indexOf("--out") + 1] : "";

const states = JSON.parse(execFileSync(PY, [join(HERE, "css_shots.py"), "urls"], { encoding: "utf-8" })).filter(
  (s) => !only || s.key.includes(only)
);
const sources = Object.fromEntries(FILES.map((f) => [f, readFileSync(join(APP, "src", f), "utf-8")]));

const PORT = 9333;
const prof = mkdtempSync(join(tmpdir(), "tn-cov-"));
const edge = spawn(EDGE, ["--headless=new", "--disable-gpu", `--remote-debugging-port=${PORT}`, `--user-data-dir=${prof}`,
  "--no-first-run", "--window-size=1440,1000", "about:blank"], { stdio: "ignore" });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let wsUrl;
for (let i = 0; i < 40 && !wsUrl; i++) {
  await sleep(500);
  try {
    const list = await (await fetch(`http://127.0.0.1:${PORT}/json/list`)).json();
    wsUrl = list.find((t) => t.type === "page")?.webSocketDebuggerUrl;
  } catch {}
}
if (!wsUrl) throw new Error("连不上无头 Edge");
const ws = new WebSocket(wsUrl);
await new Promise((r) => (ws.onopen = r));
let id = 0;
const pending = new Map();
const sheets = new Map(); // styleSheetId → 文件名
const newSheets = [];
ws.onmessage = (m) => {
  const d = JSON.parse(m.data);
  if (d.id && pending.has(d.id)) {
    pending.get(d.id)(d.result ?? d.error);
    pending.delete(d.id);
  } else if (d.method === "CSS.styleSheetAdded") newSheets.push(d.params.header.styleSheetId);
};
const send = (method, params = {}) =>
  new Promise((r) => {
    const i = ++id;
    pending.set(i, r);
    ws.send(JSON.stringify({ id: i, method, params }));
  });

await send("Page.enable");
await send("DOM.enable");
await send("CSS.enable");

// 每个文件：规则区间 → { 出现过, 用到过 }
const seen = Object.fromEntries(FILES.map((f) => [f, new Map()]));
const sheetText = {};
for (const s of states) {
  await send("Emulation.setDeviceMetricsOverride", { width: s.w, height: s.h, deviceScaleFactor: 1, mobile: false });
  newSheets.length = 0;
  await send("CSS.startRuleUsageTracking");
  await send("Page.navigate", { url: s.url });
  await sleep(4500); // 等 devMock 的点击序列（每 300ms 一个）和主题切换都跑完
  // 把这一页新加的样式表对上文件（Vite 开发模式下样式表文字就是源文件内容）
  for (const sid of newSheets) {
    if (sheets.has(sid)) continue;
    const t = (await send("CSS.getStyleSheetText", { styleSheetId: sid }))?.text ?? "";
    const f = FILES.find((f) => t.length > 200 && sources[f].slice(0, 200).trim() && t.includes(sources[f].slice(0, 200).trim()));
    sheets.set(sid, f ?? null);
    if (f) sheetText[f] = t;
  }
  const { ruleUsage = [] } = await send("CSS.stopRuleUsageTracking");
  for (const u of ruleUsage) {
    const f = sheets.get(u.styleSheetId);
    if (!f) continue;
    const k = `${u.startOffset}-${u.endOffset}`;
    const cur = seen[f].get(k) ?? { start: u.startOffset, end: u.endOffset, used: false };
    cur.used ||= u.used;
    seen[f].set(k, cur);
  }
  process.stdout.write(".");
}
ws.close();
edge.kill();
await sleep(500);
try { rmSync(prof, { recursive: true, force: true }); } catch {}

// 自己把样式表拆成"一条条规则"的区间。⚠ 浏览器的 ruleUsage 只报**用到过**的规则，没用到的根本不在名单里
// （第一版直接拿它算"没用到"，结果永远是 0 条 —— 自测时发现的）。所以全部规则要自己数，再减去用到过的。
function parseRules(t) {
  const rules = [];
  let i = 0;
  const n = t.length;
  const skipWsComments = () => {
    for (;;) {
      while (i < n && /\s/.test(t[i])) i++;
      if (t.startsWith("/*", i)) {
        const e = t.indexOf("*/", i + 2);
        i = e < 0 ? n : e + 2;
      } else return;
    }
  };
  const matchBrace = (open) => {
    // 从 open（"{" 的位置）找到配对的 "}"，跳过注释与字符串
    let depth = 0;
    for (let k = open; k < n; k++) {
      if (t.startsWith("/*", k)) { const e = t.indexOf("*/", k + 2); k = e < 0 ? n : e + 1; continue; }
      const c = t[k];
      if (c === '"' || c === "'") { k++; while (k < n && t[k] !== c) { if (t[k] === "\\") k++; k++; } continue; }
      if (c === "{") depth++;
      else if (c === "}" && --depth === 0) return k;
    }
    return n - 1;
  };
  const walk = (end) => {
    while (i < end) {
      skipWsComments();
      if (i >= end) break;
      const start = i;
      const brace = t.indexOf("{", i);
      const semi = t.indexOf(";", i);
      if (semi >= 0 && (brace < 0 || semi < brace)) { i = semi + 1; continue; } // @import / @charset 之类
      if (brace < 0 || brace >= end) break;
      const prelude = t.slice(start, brace).trim();
      const close = matchBrace(brace);
      if (/^@(media|supports|layer|container)\b/.test(prelude)) {
        i = brace + 1;
        walk(close);
        i = close + 1;
      } else {
        if (!prelude.startsWith("@")) rules.push({ start, end: close + 1, sel: prelude }); // @keyframes / @font-face 不算
        i = close + 1;
      }
    }
  };
  walk(n);
  return rules;
}

const HOVERISH = /:(hover|active|focus|focus-visible|focus-within|disabled|checked|placeholder|-webkit-scrollbar)|::?(selection|placeholder)|dragover|drag-|\.modal|dialog|confirm|ctx-menu|toast|err|warn/i;
// 和组件代码交叉核对：规则里的类名在 .tsx / .ts 里一个都找不到 → 组件已经不用了，才是真死规则。
// 类名都还在 → 只是演示数据 / 截图状态没走到（例如术语没有说明文字、知识点没勾选），删了会出事。
const SRC = join(APP, "src");
// （不能用 cmd 的 dir 列文件：它按系统代码页输出，路径里的中文会变成乱码、读不到文件）
const codeText = readdirSync(SRC, { recursive: true })
  .filter((p) => /\.(tsx|ts)$/.test(p))
  .map((p) => readFileSync(join(SRC, p), "utf-8"))
  .join("\n");
const missingClasses = (sel) =>
  [...new Set([...sel.matchAll(/\.([A-Za-z_][\w-]*)/g)].map((m) => m[1]))].filter(
    (c) => !new RegExp(`(^|[^\\w-])${c.replace(/[-]/g, "\\-")}([^\\w-]|$)`).test(codeText)
  );

let md = `# 样式死规则候选（css_coverage.mjs，${new Date().toISOString().slice(0, 16)}，${states.length} 个页面 / 状态）\n\n` +
  "每条「从没匹配到」的规则分三类：\n" +
  "- 🗑 **类名在组件代码里已经找不到** → 组件早就不用了，基本可以删（删完照样要截图对比）；\n" +
  "- ⏸ 类名都还在组件里，只是演示数据 / 截图状态没走到（例如术语没有说明、知识点没勾选）→ **不要删**；\n" +
  "- ⚠ 悬停 / 聚焦 / 禁用 / 弹窗 / 报错这类截图覆盖不到的交互状态 → **不要删**。\n\n";
let total = 0;
const tally = { dead: 0, keep: 0, warn: 0 };
console.log("");
for (const f of FILES) {
  const t = sheetText[f];
  if (!t) {
    console.log(`${f}：这次没加载到（?）`);
    continue;
  }
  const usedRanges = [...seen[f].values()].filter((r) => r.used);
  const rules = parseRules(t);
  // 一条规则算"用到过"：有一段用到的区间落在它里面（浏览器报的区间起点可能是选择器或花括号，容差几个字符）
  const dead = rules.filter((r) => !usedRanges.some((u) => u.start >= r.start - 2 && u.start < r.end && u.end <= r.end + 2));
  total += dead.length;
  console.log(`${f}：${rules.length} 条规则，从没匹配到 ${dead.length} 条`);
  md += `## ${f}（${rules.length} 条规则，从没匹配到 ${dead.length} 条）\n\n`;
  for (const r of dead) {
    const line = t.slice(0, r.start).split("\n").length;
    const sel = r.sel.replace(/\s+/g, " ").trim();
    const gone = missingClasses(sel);
    let tag;
    if (gone.length) { tag = `🗑 类名已无人用（${gone.join("、")}）`; tally.dead++; }
    else if (HOVERISH.test(sel)) { tag = "⚠ 交互状态"; tally.warn++; }
    else { tag = "⏸ 类名还在用，演示数据没走到"; tally.keep++; }
    md += `- 第 ${line} 行 \`${sel.slice(0, 140)}\` — ${tag}\n`;
  }
  md += "\n";
}
if (outPath) {
  writeFileSync(outPath, md, "utf-8");
  console.log(`报告：${outPath}`);
}
console.log(`合计从没匹配到 ${total} 条：🗑 类名已无人用 ${tally.dead} 条（基本可删）｜⏸ 类名还在用 ${tally.keep} 条（别删）｜⚠ 交互状态 ${tally.warn} 条（别删）`);
process.exit(0);
