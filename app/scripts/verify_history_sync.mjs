/**
 * 校验「内容列表过期响应」闸门（app/src/historySync.ts）。
 *
 * 用户报的现象（2026-09）：
 *   「更改了几个录音文件的名字，刚改完仍正常显示更改后的名字，但在切换屏幕和
 *     录音文件的过程中，这些名字会在不知不觉间变回默认的录音文件名；
 *     而对录音进行任何更改后，它们又会恢复原状。」
 *
 * 已核实：data.db 里的标题**一直是改后的名字**（没有被写回默认名），
 * 所以问题出在界面 —— 一个"改名之前发出"的 list_history 响应回来得更晚，
 * 带着旧名字把界面盖了回去。
 *
 * 这个脚本用**真实模块**跑三种时序，断言旧响应永远盖不掉新状态。
 *
 * 用法（项目根目录）：node app\scripts\verify_history_sync.mjs
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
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

const dir = mkdtempSync(join(tmpdir(), "tn-hist-"));
const out = join(dir, "historySync.mjs");
try {
  const esbuild = await import(
    pathToFileURL(join(root, "app", "node_modules", "esbuild", "lib", "main.js")).href
  );
  await (esbuild.default ?? esbuild).build({
    entryPoints: [join(root, "app", "src", "historySync.ts")],
    outfile: out,
    format: "esm",
    platform: "neutral",
    logLevel: "silent",
  });
} catch (e) {
  console.error("esbuild 编译失败：", e?.message ?? e);
  process.exit(2);
}

const { createListGuard } = await import(pathToFileURL(out).href);

console.log("① 只有最新的请求能写界面");
{
  const g = createListGuard();
  const t1 = g.begin();
  const t2 = g.begin();
  ok(!g.accept(t1), "先发的请求过期了");
  ok(g.accept(t2), "后发的请求可以写");
}

console.log("\n② 本地改动会作废在飞的响应");
{
  const g = createListGuard();
  const t = g.begin();
  g.invalidate();
  ok(!g.accept(t), "改动后，改动之前发出的响应被作废");
  const t2 = g.begin();
  ok(g.accept(t2), "改动之后重新发起的仍然可以写");
}

console.log("\n③ 复现用户场景：改名后，慢的旧响应到达，名字不能被盖回默认名");
{
  const g = createListGuard();
  let ui = [
    { video_id: "rec-A", title: "录音 2026-09-25 20:00" },
    { video_id: "imp-B", title: "文件分析 2026-09-25 20:05" },
  ];

  // 改名之前就发出、但一直没回来的列表请求（带着"默认名"的旧数据）
  const slowTicket = g.begin();
  const stalePayload = [
    { video_id: "rec-A", title: "录音 2026-09-25 20:00" },
    { video_id: "imp-B", title: "文件分析 2026-09-25 20:05" },
  ];

  // 用户改名：本地立刻改 + 作废在飞响应
  g.invalidate();
  ui = ui.map((h) => (h.video_id === "rec-A" ? { ...h, title: "意大利语第一课" } : h));

  // 慢响应现在才回来
  if (g.accept(slowTicket)) ui = stalePayload;
  ok(
    ui.find((h) => h.video_id === "rec-A").title === "意大利语第一课",
    "旧响应被丢掉，改名后的名字保住了"
  );

  // 改名之后正常发起的刷新照常生效（数据库里就是新名字）
  const freshTicket = g.begin();
  const freshPayload = [
    { video_id: "rec-A", title: "意大利语第一课" },
    { video_id: "imp-B", title: "文件分析 2026-09-25 20:05" },
  ];
  if (g.accept(freshTicket)) ui = freshPayload;
  ok(ui.find((h) => h.video_id === "rec-A").title === "意大利语第一课", "正常刷新仍然是新名字");
}

console.log("\n④ 没有闸门的老行为（对照）：旧响应确实会盖回默认名");
{
  // 这一条用来证明断言不是空转：不加闸门时，上面那个场景真的会出错
  let ui = [{ video_id: "rec-A", title: "录音 2026-09-25 20:00" }];
  const stalePayload = [{ video_id: "rec-A", title: "录音 2026-09-25 20:00" }];
  ui = ui.map((h) => ({ ...h, title: "意大利语第一课" }));
  ui = stalePayload; // 老代码：response 回来直接 setHistory
  ok(ui[0].title === "录音 2026-09-25 20:00", "对照组：直接覆盖会把名字盖回默认名");
}

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 项通过，${fail} 项失败`);
process.exit(fail === 0 ? 0 : 1);
