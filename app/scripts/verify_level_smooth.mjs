/**
 * 校验电平条的 60fps 平滑逻辑（app/src/levelSmooth.ts）。
 *
 * 背景（用户 2026-09-27）：「麦克风电平请把刷新率提高到 60 帧」。
 * 后端只发 ~10Hz（音频回调就是 100ms 一块），60fps 的观感靠前端每帧逼近。
 * 这个脚本把那一步单独测掉 —— 不需要浏览器、不需要麦克风。
 *
 * 用法（项目根目录）：
 *   node app\scripts\verify_level_smooth.mjs
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
const src = join(root, "app", "src", "levelSmooth.ts");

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

const dir = mkdtempSync(join(tmpdir(), "tn-lvl-"));
const out = join(dir, "levelSmooth.mjs");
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

const mod = await import(pathToFileURL(out).href);
const { stepLevel, LEVEL_ATTACK, LEVEL_RELEASE } = mod;

console.log("① 每帧都要动（这就是 60fps 的意义：不能等下一个数据包才变）");
{
  let v = 0;
  const frames = [];
  for (let i = 0; i < 4; i++) {
    v = stepLevel(v, 1);
    frames.push(v);
  }
  ok(frames[0] > 0, `第一帧就抬起来（${frames[0].toFixed(3)}）`);
  ok(frames.every((x, i) => i === 0 || x > frames[i - 1]), "之后每帧都比上一帧高");
  ok(frames[3] > 0.85, `3~4 帧就到 85% 以上（实得 ${frames[3].toFixed(3)}）`);
}

console.log("\n② 上升快、回落慢（短音节不闪、长音不拖沓）");
{
  ok(LEVEL_ATTACK > LEVEL_RELEASE, `上升系数 ${LEVEL_ATTACK} > 回落系数 ${LEVEL_RELEASE}`);
  let up = 0;
  for (let i = 0; i < 3; i++) up = stepLevel(up, 1);
  let down = 1;
  for (let i = 0; i < 3; i++) down = stepLevel(down, 0);
  ok(up > 1 - down, `3 帧上升幅度 ${up.toFixed(3)} > 3 帧回落幅度 ${(1 - down).toFixed(3)}`);
}

console.log("\n③ 不越界、不过冲、不抖动");
{
  let v = 0;
  let maxV = 0;
  for (let i = 0; i < 120; i++) {
    v = stepLevel(v, 0.7);
    maxV = Math.max(maxV, v);
  }
  ok(Math.abs(v - 0.7) < 0.001, `收敛到目标值（实得 ${v.toFixed(4)}）`);
  ok(maxV <= 0.7 + 1e-9, "从不超过目标值");
  let w = 1;
  for (let i = 0; i < 5; i++) w = stepLevel(w, 1);
  ok(w === 1, `目标已是 1 时保持 1（实得 ${w}）`);
}

console.log("\n④ 安静下来要能真正归零（不留一条看不见的小白点）");
{
  let v = 0.3;
  let n = 0;
  while (v > 0 && n < 200) {
    v = stepLevel(v, 0);
    n += 1;
  }
  ok(v === 0, `归零（用了 ${n} 帧 ≈ ${(n / 60).toFixed(2)} 秒）`);
  ok(n < 60, "一秒内归零，不会拖泥带水");
}

console.log("\n⑤ 边界输入不产生 NaN / 负数");
{
  ok(stepLevel(0, 0) === 0, "0 → 0");
  ok(Number.isFinite(stepLevel(1, 0)), "1 → 0 有限值");
  ok(stepLevel(0.5, -1) >= 0, "负数目标被夹到 0");
  ok(stepLevel(0.5, 2) <= 1, "超界目标被夹到 1");
}

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 项通过，${fail} 项失败`);
process.exit(fail === 0 ? 0 : 1);
