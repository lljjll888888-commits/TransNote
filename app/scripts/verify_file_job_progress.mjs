/**
 * 校验文件分析的**总进度**（app/src/fileJobProgress.ts）。
 *
 * 背景（用户 2026-10-14）：「一个进度条从 0% 到 100%，满了就代表整个分析全部跑完；
 * 不要一个阶段一个进度条，满一下又归零」。旧实现直接用 worker 的块内 pct（每 ~2 分钟一块，
 * 每块 0→100），而且转写一结束就标 100%，后台翻译 / 章节还在跑。
 *
 * 用法（项目根目录）：
 *   node app\scripts\verify_file_job_progress.mjs
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
const src = join(root, "app", "src", "fileJobProgress.ts");

let pass = 0;
let fail = 0;
const ok = (cond, label, extra = "") => {
  if (cond) {
    pass += 1;
    console.log(`  ✓ ${label}`);
  } else {
    fail += 1;
    console.log(`  ✗ ${label}${extra ? ` — ${extra}` : ""}`);
  }
};

const dir = mkdtempSync(join(tmpdir(), "tn-fjp-"));
const out = join(dir, "fileJobProgress.mjs");
try {
  const esbuild = await import(
    pathToFileURL(join(root, "app", "node_modules", "esbuild", "lib", "main.js")).href
  );
  await (esbuild.default ?? esbuild).build({
    entryPoints: [src],
    outfile: out,
    format: "esm",
    platform: "neutral",
    logLevel: "silent",
  });
} catch (e) {
  console.error("esbuild 编译失败：", e?.message ?? e);
  process.exit(2);
}
const { settle, applyAsrProgress, applyRefineProgress } = await import(pathToFileURL(out).href);

const start = () => settle({ fileName: "a.mp3", sizeBytes: 1, phase: "", pct: 0, running: true, stage: "copy" });
const imported = (j) => settle({ ...j, stage: "transcribe", pct: 3, sessionId: "imp-1" });
const FILE = 56 * 60 * 1000; // 56 分钟
const CHUNK = 120 * 1000;

/** 模拟分块精校：每块里 pct 从 0 涨到 100（旧 bug 的来源），abs_end_ms 单调递增 */
function runChunks(j, { withFileMs = true } = {}) {
  const seen = [];
  for (let from = 0; from < FILE; from += CHUNK) {
    const to = Math.min(FILE, from + CHUNK);
    j = applyAsrProgress(j, { stage: "detected", file_ms: withFileMs ? FILE : undefined });
    for (let k = 1; k <= 4; k++) {
      const abs = from + ((to - from) * k) / 4;
      j = applyAsrProgress(j, { stage: "transcribing", pct: k * 25, abs_end_ms: abs, file_ms: withFileMs ? FILE : undefined });
      seen.push(j.pct);
    }
  }
  return { j, seen };
}

console.log("① 分块转写：块内 pct 反复 0→100，总进度却只走一遍、不倒退、不提前满");
{
  let j = imported(start());
  const r = runChunks(j);
  j = r.j;
  const mono = r.seen.every((p, i) => i === 0 || p >= r.seen[i - 1]);
  ok(mono, "总进度单调不减", r.seen.slice(0, 12).map((p) => p.toFixed(1)).join(","));
  ok(Math.max(...r.seen) <= 80.001, "转写阶段最多到 80%（留给翻译 / 章节）", `max=${Math.max(...r.seen)}`);
  ok(j.pct > 79, "转写到末尾时接近 80%", `pct=${j.pct}`);
  ok(j.running, "转写完了任务仍在跑（后台步骤还没完）");
  ok(/\d+:\d\d \/ 56:00/.test(j.phase), "阶段说明带位置 / 总长", j.phase);
}

console.log("② 翻译 + 章节：80 → 95 → 100，全部完成才 running=false");
{
  let j = runChunks(imported(start())).j;
  j = settle({ ...j, stage: "followups", segments: 812, follow: { translate: true, chapters: true } });
  ok(j.pct >= 80 && j.pct < 81, "转写返回：80%", `pct=${j.pct}`);
  j = applyAsrProgress(j, { stage: "translating", done: 400, total: 800, pct: 50 });
  ok(Math.abs(j.pct - 87.5) < 0.01, "翻译一半：87.5%", `pct=${j.pct}`);
  j = applyAsrProgress(j, { stage: "translating", done: 100, total: 800, pct: 12 });
  ok(Math.abs(j.pct - 87.5) < 0.01, "翻译进度回跳（另一批）：总进度不倒退", `pct=${j.pct}`);
  j = settle({ ...j, translateDone: true, translateOk: true, xl: 1 });
  ok(j.pct >= 95 && j.running, "翻译完成：≥95%，仍在跑（章节）", `pct=${j.pct}`);
  ok(/章节/.test(j.phase), "阶段说明切到章节", j.phase);
  ok(j.pct < 100, "章节没完不许到 100", `pct=${j.pct}`);
  j = settle({ ...j, chaptersDone: true, chaptersOk: true });
  ok(j.pct === 100 && !j.running && j.stage === "done", "章节完成：100% + 结束");
  ok(/全部完成：812 段/.test(j.phase), "完成说明", j.phase);
}

console.log("③ 后续步骤全关：转写返回即 100%");
{
  let j = runChunks(imported(start())).j;
  j = settle({ ...j, stage: "followups", segments: 10, follow: { translate: false, chapters: false } });
  ok(j.pct === 100 && !j.running, "直接完成", `pct=${j.pct} running=${j.running}`);
}

console.log("④ 竞态：翻译比转写命令的返回还先结束");
{
  let j = runChunks(imported(start())).j;
  j = applyAsrProgress(j, { stage: "translating", done: 5, total: 5, pct: 100 });
  ok(j.stage === "followups" && j.running, "翻译进度先到：进入后续阶段但不结束");
  j = settle({ ...j, translateDone: true, translateOk: true, xl: 1 });
  ok(j.running, "转写还没返回：不结束（不知道还有没有章节）");
  j = settle({ ...j, stage: "followups", segments: 5, follow: { translate: true, chapters: false } });
  ok(j.pct === 100 && !j.running, "转写返回（只开了翻译）：立即完成", `pct=${j.pct}`);
}

console.log("⑤ 失败的后续步骤也算结束，但说明里要讲清楚");
{
  let j = runChunks(imported(start())).j;
  j = settle({ ...j, stage: "followups", segments: 3, follow: { translate: true, chapters: false } });
  j = settle({ ...j, translateDone: true, translateOk: false });
  ok(!j.running && j.pct === 100, "结束");
  ok(/翻译失败/.test(j.phase), "说明里有失败提示", j.phase);
}

console.log("⑥ 双语模式（没有块内进度）：靠 refine://progress 推进");
{
  let j = imported(start());
  j = applyAsrProgress(j, { stage: "detected", file_ms: FILE });
  const ps = [];
  for (let d = CHUNK; d <= FILE; d += CHUNK) {
    j = applyRefineProgress(j, { done_ms: d, total_ms: 0 });
    ps.push(j.pct);
  }
  ok(ps.every((p, i) => i === 0 || p > ps[i - 1]), "每块推进一次", ps.slice(0, 5).map((p) => p.toFixed(1)).join(","));
  ok(j.pct > 79 && j.pct <= 80, "到末尾≈80%", `pct=${j.pct}`);
}

console.log("⑦ 旧 worker（不发 file_ms）：不乱跳、不满，只停在 3%");
{
  const r = runChunks(imported(start()), { withFileMs: false });
  ok(r.seen.every((p) => p === 3), "保持 3%", `max=${Math.max(...r.seen)}`);
}

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 通过，${fail} 失败`);
process.exit(fail ? 1 : 0);
