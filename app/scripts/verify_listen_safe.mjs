/**
 * 校验「竞态安全的 Tauri 监听」真的堵住了泄漏（app/src/listenSafe.ts）。
 *
 * 背景（审计发现）：全项目原来用
 *     const un = listen(...);  return () => un.then(f => f());
 * 这个 cleanup 在"组件卸载早于 listen 兑现"时**什么都取消不了**，
 * 监听器会永久留在事件总线上。这个脚本用假 listen 复现那个时序，
 * 断言新实现两种时序都不漏。
 *
 * 用法（项目根目录）：node app\scripts\verify_listen_safe.mjs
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

const dir = mkdtempSync(join(tmpdir(), "tn-listen-"));
const out = join(dir, "listenSafe.mjs");
try {
  const esbuild = await import(
    pathToFileURL(join(root, "app", "node_modules", "esbuild", "lib", "main.js")).href
  );
  await (esbuild.default ?? esbuild).build({
    entryPoints: [join(root, "app", "src", "listenSafe.ts")],
    outfile: out,
    format: "esm",
    platform: "neutral",
    logLevel: "silent",
  });
} catch (e) {
  console.error("esbuild 编译失败：", e?.message ?? e);
  process.exit(2);
}
const { listenSafeWith } = await import(pathToFileURL(out).href);

/** 可控的假 listen：手动决定什么时候兑现「取消函数」 */
function fakeListen() {
  const calls = [];
  let resolveFn;
  let handler;
  const fn = (event, h) => {
    handler = h;
    calls.push(event);
    return new Promise((res) => {
      resolveFn = res;
    });
  };
  return {
    fn,
    calls,
    fire: (payload) => handler?.(payload),
    /** 模拟 "listen 兑现，给出取消函数" */
    settle: () => {
      const un = () => calls.push("UNLISTENED");
      resolveFn(un);
      return un;
    },
    get unlistened() {
      return calls.includes("UNLISTENED");
    },
  };
}

console.log("① 正常时序：先注册兑现，再卸载 → 应当取消");
{
  const t = fakeListen();
  const got = [];
  const off = listenSafeWith(t.fn, "ev", (p) => got.push(p));
  t.settle();
  await Promise.resolve(); // 兑现回调是微任务：等它跑完，取消函数才被记下来
  t.fire(1);
  off();
  const before = t.calls.length;
  t.fire(2); // 取消之后再发事件：不该再回调
  ok(got.length === 1, `卸载前收到 1 次（实得 ${got.length}）`);
  ok(t.unlistened, "卸载时调用了取消函数");
  ok(t.calls.length === before, "取消后事件不再进来");
}

console.log("\n② 泄漏时序（老写法漏掉的）：卸载早于注册兑现 → 兑现时自我取消");
{
  const t = fakeListen();
  const got = [];
  const off = listenSafeWith(t.fn, "ev", (p) => got.push(p));
  off(); // 立刻卸载（还没兑现）
  t.settle(); // 之后才拿到取消函数
  await new Promise((r) => setTimeout(r, 10));
  ok(t.unlistened, "兑现时自己取消了（不再永久挂在事件总线上）");
  t.fire(1);
  ok(got.length === 0, `卸载后不再回调（实得 ${got.length} 次）`);
}

console.log("\n③ 注册失败（窗口正在关）不能让异常冒出去");
{
  const failing = () => Promise.reject(new Error("window closing"));
  const off = listenSafeWith(failing, "ev", () => {});
  await new Promise((r) => setTimeout(r, 10));
  off(); // 也应无害
  ok(true, "注册失败时既不抛错，取消也无害");
}

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 项通过，${fail} 项失败`);
process.exit(fail === 0 ? 0 : 1);
