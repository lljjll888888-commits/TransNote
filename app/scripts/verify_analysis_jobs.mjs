/**
 * 校验「分析在后台跑」的核心仓库（app/src/analysisJobs.ts）。
 *
 * 背景（用户 2026-09 报的问题）：
 *   切换录音文件时，正在进行的分析看起来被中断/暂停了；切回来显示"未生成"。
 *   真实情况是后端从来没停（spawn_blocking），断的是**界面状态**：
 *   原来状态放在常驻挂载的面板里、键只有 kind（没有 videoId），
 *   于是旧录音的任务完成时会把结果写进新录音的界面。
 *
 * 这个脚本把 TS 源码编译成临时 ESM，用假 invoke 模拟"任务正在跑"，
 * 断言：键按 videoId 分开、切走再回来状态还在、失败有原因、
 *       完成的任务不会被误当成"正在跑"。
 *
 * 用法（在项目根目录）：
 *   app\runtime\venv\Scripts\python.exe app\scripts\verify_analysis_jobs.py
 * 或直接：
 *   node app\scripts\verify_analysis_jobs.mjs
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
const src = join(root, "app", "src", "analysisJobs.ts");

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

const dir = mkdtempSync(join(tmpdir(), "tn-jobs-"));
const out = join(dir, "analysisJobs.mjs");
try {
  // 直接用 esbuild 的 JS API（Windows 上 node 不能直接 spawn .cmd）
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

const mod = await import(pathToFileURL(out).href);
const { jobsOf, forget, jobKey, runAnalysisJob } = mod;

/** 查某个任务：仓库只按 videoId 分组，所以这里包一层（原来是 getJob） */
const getJob = (key) => {
  const [vid, kind] = key.split("|");
  return jobsOf(vid).get(kind);
};
/** 全局在跑数（原来是 anyRunning；现在直接从仓库算，不留一个只给提示用的函数） */
const runningCount = () =>
  [...new Set(["rec-A", "rec-B", "rec-C"])]
    .flatMap((v) => [...jobsOf(v).values()])
    .filter((j) => j.phase === "running").length;

console.log("① 键必须带 videoId（否则不同录音互相覆盖）");
ok(jobKey("a", "chapters") !== jobKey("b", "chapters"), "不同录音的同类任务键不同");
ok(jobKey("a", "chapters") !== jobKey("a", "summary"), "同一录音的不同类任务键不同");

console.log("\n② 任务在后端跑：切走（换 videoId）再回来看，仓库里的状态还在");
/** 可控的假 invoke：手动决定什么时候 resolve */
function deferred() {
  let resolve;
  let reject;
  const p = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { p, resolve, reject };
}

const d = deferred();
const running = runAnalysisJob((cmd) => {
  ok(cmd === "generate_analysis", "调用的是 generate_analysis 命令");
  return d.p;
}, "rec-A", "summary", false, "意大利语第一课");

ok(runningCount() === 1, "全局在跑数 = 1");
ok(getJob(jobKey("rec-A", "summary"))?.phase === "running", "rec-A 的 summary 标记为 running");
ok(getJob(jobKey("rec-A", "summary"))?.title === "意大利语第一课", "记录了录音标题（日志用）");
ok(jobsOf("rec-B").size === 0, "另一条录音看不到这个任务（不串台）");
ok(jobsOf("rec-A").size === 1, "切回 rec-A 仍能看到 1 个任务");

console.log("\n③ 成功后**不留记录**（结果以数据库/组件 state 为准，留记录只会只涨不降）");
d.resolve({ ok: 1 });
const res = await running;
ok(res.ok === 1, "Promise 返回后端结果");
ok(getJob(jobKey("rec-A", "summary")) === undefined, "成功后仓库里没有这条记录了");
ok(runningCount() === 0, "全局在跑数回到 0");

console.log("\n④ 失败要留下原因（界面切走再回来还能显示）");
const d2 = deferred();
const failing = runAnalysisJob(() => d2.p, "rec-A", "chapters", true);
d2.reject(new Error("模型没有返回可解析的 JSON"));
await failing.catch(() => undefined);
const j = getJob(jobKey("rec-A", "chapters"));
ok(j?.phase === "error", "状态变 error");
ok(String(j?.error).includes("可解析的 JSON"), "失败原因原样保留", String(j?.error));

console.log("\n⑤ 遗忘（'失败过'的记录要能被清掉，否则一直挂着红点）");
ok(getJob(jobKey("rec-A", "chapters")) !== undefined, "遗忘前查得到失败记录");
forget(jobKey("rec-A", "chapters"));
ok(getJob(jobKey("rec-A", "chapters")) === undefined, "forget 后查不到该任务");

console.log("\n⑥ 订阅者会被通知（useSyncExternalStore 靠它重渲染）");
let hits = 0;
const un = mod.subscribe(() => {
  hits += 1;
});
const d3 = deferred();
const p3 = runAnalysisJob(() => d3.p, "rec-C", "glossary", false);
ok(hits >= 1, "开始任务时通知了一次");
d3.resolve({});
await p3;
ok(hits >= 2, "结束时又通知了一次");
un();
const before = hits;
const d4 = deferred();
const p4 = runAnalysisJob(() => d4.p, "rec-C", "chapters", false);
d4.resolve({});
await p4;
ok(hits === before, "退订后不再收到通知");

console.log("\n⑦ 阶段（analysis://stage）：原文版等底稿 / 等同一类，界面要能说清楚（用户 2026-12-10）");
const { setJobStage } = mod;
const d5 = deferred();
const p5 = runAnalysisJob(() => d5.p, "rec-A", "structure@orig", false);
ok(getJob(jobKey("rec-A", "structure@orig"))?.stage === undefined, "刚开始没有阶段（界面按「生成中」显示）");
setJobStage("rec-A", "structure@orig", "base");
ok(getJob(jobKey("rec-A", "structure@orig"))?.stage === "base", "收到 base → 显示「等底稿」");
setJobStage("rec-A", "structure@orig", "run");
ok(getJob(jobKey("rec-A", "structure@orig"))?.stage === "run", "收到 run → 真的在调模型");
setJobStage("rec-B", "structure@orig", "dup");
ok(jobsOf("rec-B").size === 0, "别的录音没在跑：迟到的事件不凭空造出任务");
d5.reject(new Error("超时"));
await p5.catch(() => undefined);
setJobStage("rec-A", "structure@orig", "dup");
ok(getJob(jobKey("rec-A", "structure@orig"))?.phase === "error", "已失败的不会被迟到的事件改回「在跑」");
ok(getJob(jobKey("rec-A", "structure@orig"))?.stage !== "dup", "已失败的阶段不再变");
forget(jobKey("rec-A", "structure@orig"));

console.log("\n⑧ 排队中记在仓库里（面板中途重建后，还没轮到的几项要显示「等待中」，不是「未生成」）");
const { markQueued, clearQueued, onJobDone } = mod;
markQueued("rec-D", "summary@orig", "第二课");
ok(getJob(jobKey("rec-D", "summary@orig"))?.phase === "queued", "markQueued → 仓库里是 queued");
const d6 = deferred();
const p6 = runAnalysisJob(() => d6.p, "rec-D", "summary@orig", false);
ok(getJob(jobKey("rec-D", "summary@orig"))?.phase === "running", "轮到它时 queued 被 running 取代");
markQueued("rec-D", "summary@orig");
ok(getJob(jobKey("rec-D", "summary@orig"))?.phase === "running", "已经在跑的不会被改回排队");
d6.resolve({});
await p6;
ok(getJob(jobKey("rec-D", "summary@orig")) === undefined, "跑完照样不留记录");
markQueued("rec-D", "structure@orig");
const d7 = deferred();
const p7 = runAnalysisJob(() => d7.p, "rec-D", "chapters", false);
d7.reject(new Error("超时"));
await p7.catch(() => undefined);
clearQueued("rec-D", ["structure@orig", "chapters", "glossary"]);
ok(getJob(jobKey("rec-D", "structure@orig")) === undefined, "批量结束：没轮到的排队记录被清掉");
ok(getJob(jobKey("rec-D", "chapters"))?.phase === "error", "批量结束：失败记录不被清掉（界面要显示失败）");
forget(jobKey("rec-D", "chapters"));
markQueued("rec-D", "chapters");
ok(getJob(jobKey("rec-D", "chapters"))?.phase === "queued", "失败过的再排队 → queued（这次批量会重跑它）");
clearQueued("rec-D", ["chapters"]);

console.log("\n⑨ 成功结束要通知当前面板去库里读（任务可能是重建前的旧面板发起的）");
const seen = [];
const unDone = onJobDone((vid, kind) => seen.push(`${vid}|${kind}`));
const d8 = deferred();
const p8 = runAnalysisJob(() => d8.p, "rec-E", "structure@orig", false);
ok(seen.length === 0, "还没结束时不通知");
d8.resolve({});
await p8;
ok(seen.length === 1 && seen[0] === "rec-E|structure@orig", "成功后通知一次，带录音和类别", JSON.stringify(seen));
ok(getJob(jobKey("rec-E", "structure@orig")) === undefined, "通知时仓库里已经没有它（订阅者读库，不读仓库）");
const d9 = deferred();
const p9 = runAnalysisJob(() => d9.p, "rec-E", "summary", false);
d9.reject(new Error("模型没有返回可解析的 JSON"));
await p9.catch(() => undefined);
ok(seen.length === 1, "失败不通知（失败记录留在仓库里，新面板本来就看得到）");
forget(jobKey("rec-E", "summary"));
const boom = onJobDone(() => {
  throw new Error("订阅者自己出错");
});
const d10 = deferred();
const p10 = runAnalysisJob(() => d10.p, "rec-E", "chapters", false);
d10.resolve({ ok: 2 });
const r10 = await p10.catch((e) => ({ thrown: String(e) }));
ok(r10?.ok === 2, "某个订阅者出错不影响任务结果", JSON.stringify(r10));
ok(seen.length === 2, "也不影响其它订阅者收到通知");
boom();
unDone();
const d11 = deferred();
const p11 = runAnalysisJob(() => d11.p, "rec-E", "glossary", false);
d11.resolve({});
await p11;
ok(seen.length === 2, "退订后不再收到");

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 项通过，${fail} 项失败`);
process.exit(fail === 0 ? 0 : 1);
