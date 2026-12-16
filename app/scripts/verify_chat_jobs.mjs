/**
 * 校验 AI 对话「正在问」的仓库（app/src/chatJobs.ts）。
 *
 * 背景（用户 2026-12-12）：对话页发了问题、模型在思考，一换页面问题和「正在思考」就不见了，
 * 输入框也解锁了；要等回答完再切一次页面才看得到。原因是这两样只记在对话面板自己身上，
 * 面板一换页面就被拆掉重建；回答到了也只交给了已经拆掉的旧面板。
 *
 * 这个脚本把 TS 源码编译成临时 ESM，用可控的假 invoke 模拟"模型在想"，断言：
 *   正在问的问题记在仓库里（面板重建后还看得到）、同一条录音不能同时问两问、
 *   问完通知的是**当前**订阅的面板（模拟旧面板拆掉、新面板接手）、失败也通知且清掉登记。
 *
 * 用法（在项目根目录）：
 *   node app\scripts\verify_chat_jobs.mjs
 */
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const root = process.cwd();
const src = join(root, "app", "src", "chatJobs.ts");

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

const dir = mkdtempSync(join(tmpdir(), "tn-chatjobs-"));
const out = join(dir, "chatJobs.mjs");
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

const { runAsk, pendingAsk, subscribe, onAskDone, stampNow, getVersion, publishRecord, onRecord } =
  await import(pathToFileURL(out).href);

/** 可控的假 invoke：手动决定什么时候 resolve / reject；记下收到的参数 */
function deferred() {
  let resolve;
  let reject;
  const p = new Promise((res, rej) => {
    resolve = res;
    reject = rej;
  });
  const calls = [];
  const invoke = (cmd, args) => {
    calls.push({ cmd, args });
    return p;
  };
  return { p, resolve, reject, invoke, calls };
}

console.log("① 发出去的问题记在仓库里（面板重建后照样显示、照样锁住输入框）");
let bumps = 0;
const unsub = subscribe(() => (bumps += 1));
const v0 = getVersion();
const d1 = deferred();
const p1 = runAsk(d1.invoke, "rec-A", "纳什均衡和占优策略有什么区别？", true);
const pa = pendingAsk("rec-A");
ok(pa?.question === "纳什均衡和占优策略有什么区别？", "正在问的问题记下了");
ok(pa?.web === true, "记下这一问开没开联网（「正在思考」的提示语用）");
ok(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/.test(pa?.at ?? ""), "发出时间和后端 now() 同格式（YYYY-MM-DD HH:MM）", pa?.at);
ok(bumps === 1 && getVersion() === v0 + 1, "开始问时通知订阅者（面板据此显示「正在思考」）");
ok(
  d1.calls.length === 1 &&
    d1.calls[0].cmd === "chat_ask" &&
    d1.calls[0].args.videoId === "rec-A" &&
    d1.calls[0].args.question === "纳什均衡和占优策略有什么区别？" &&
    d1.calls[0].args.web === true,
  "调的是 chat_ask，参数原样传给后端",
  JSON.stringify(d1.calls),
);
ok(pendingAsk("rec-B") === undefined, "别的录音不受影响");

console.log("\n② 同一条录音同时只能有一问（原来面板重建后输入框解锁，能再发一问）");
const d2 = deferred();
const second = await runAsk(d2.invoke, "rec-A", "第二问", false).then(
  () => "resolved",
  (e) => String(e),
);
ok(second.includes("还没回答完"), "第二问被拒绝，并说清原因", second);
ok(d2.calls.length === 0, "被拒绝的那一问没有发到后端（不花钱）");
ok(pendingAsk("rec-A")?.question === "纳什均衡和占优策略有什么区别？", "正在问的还是第一问");
const d3 = deferred();
const p3 = runAsk(d3.invoke, "rec-B", "另一条录音的问题", false);
ok(pendingAsk("rec-B")?.question === "另一条录音的问题", "不同录音可以同时问");

console.log("\n③ 问完通知**当前**的面板（发起提问的旧面板可能早就拆掉了）");
const seenOld = [];
const seenNew = [];
const unOld = onAskDone((vid, o) => seenOld.push({ vid, o }));
unOld(); // 旧面板拆掉 = 退订
const unNew = onAskDone((vid, o) => seenNew.push({ vid, o, stillPending: pendingAsk(vid) !== undefined }));
const record = { messages: [{ role: "user", content: "纳什均衡和占优策略有什么区别？" }, { role: "assistant", content: "……" }] };
d1.resolve({ record, ok: true });
const r1 = await p1;
ok(r1?.record === record, "runAsk 原样返回后端的结果", JSON.stringify(r1));
ok(seenOld.length === 0, "已经拆掉的旧面板收不到");
ok(seenNew.length === 1 && seenNew[0].vid === "rec-A", "新面板收到一次，带着是哪条录音", JSON.stringify(seenNew));
ok(seenNew[0]?.o.ok === true && seenNew[0]?.o.value?.record === record, "收到的是后端返回的整份记录（直接拿来刷新，不用再读盘）");
ok(seenNew[0]?.stillPending === false, "通知时「正在问」已经清掉（问题不会和记录里的同一条重复显示）");
ok(pendingAsk("rec-A") === undefined, "问完后这条录音可以接着问");
ok(pendingAsk("rec-B")?.question === "另一条录音的问题", "另一条录音还在问，不受影响");

console.log("\n④ 调用失败也要通知、也要清掉登记（否则输入框永远锁住）");
d3.reject(new Error("还没有配置 AI"));
const r3 = await p3.then(
  () => "resolved",
  (e) => String(e),
);
ok(r3.includes("还没有配置 AI"), "runAsk 把错误原样抛给调用方（日志里能看到）", r3);
ok(pendingAsk("rec-B") === undefined, "失败后登记清掉了");
const last = seenNew[seenNew.length - 1];
ok(last?.vid === "rec-B" && last?.o.ok === false && String(last?.o.error).includes("还没有配置 AI"), "面板收到失败和原因", JSON.stringify(last));

console.log("\n⑤ 订阅者自己出错，不影响这一问的结果和其它订阅者");
const boom = onAskDone(() => {
  throw new Error("订阅者自己出错");
});
const before = seenNew.length;
const d4 = deferred();
const p4 = runAsk(d4.invoke, "rec-C", "第三问", false);
d4.resolve({ ok: 2 });
const r4 = await p4.catch((e) => ({ thrown: String(e) }));
ok(r4?.ok === 2, "这一问的结果照常返回", JSON.stringify(r4));
ok(seenNew.length === before + 1, "其它订阅者照常收到");
boom();
unNew();
const d5 = deferred();
const p5 = runAsk(d5.invoke, "rec-C", "第四问", false);
d5.resolve({});
await p5;
ok(seenNew.length === before + 1, "退订后不再收到");
unsub();
const b0 = bumps;
const d6 = deferred();
const p6 = runAsk(d6.invoke, "rec-C", "第五问", false);
d6.resolve({});
await p6;
ok(bumps === b0, "退订「正在问」的变化后不再收到");

console.log("\n⑥ 上传 / 移除附件的结果交给当前面板（识别扫描件几十秒，这期间可能换过页面）");
const gotOld = [];
const gotNew = [];
const unRecOld = onRecord((vid, rec) => gotOld.push({ vid, rec }));
unRecOld(); // 发起上传的旧面板拆掉
// 先登记一个会出错的订阅者（排在前面），再登记当前面板：证明前面的出错不挡后面的
const boomRec = onRecord(() => {
  throw new Error("订阅者自己出错");
});
const unRecNew = onRecord((vid, rec) => gotNew.push({ vid, rec }));
const uploaded = { files: [{ name: "扫描件.pdf" }], messages: [] };
let threw = false;
try {
  publishRecord("rec-A", uploaded);
} catch {
  threw = true;
}
ok(!threw, "订阅者出错不会抛到上传那边（上传结果照常处理）");
ok(gotOld.length === 0, "已经拆掉的旧面板收不到");
ok(gotNew.length === 1 && gotNew[0].vid === "rec-A" && gotNew[0].rec === uploaded, "当前面板收到最新记录，带着是哪条录音；排在它前面的订阅者出错也不挡", JSON.stringify(gotNew));
boomRec();
unRecNew();
publishRecord("rec-A", uploaded);
ok(gotNew.length === 1, "退订后不再收到");

console.log("\n⑦ 时间格式");
ok(stampNow(new Date(2026, 0, 5, 9, 7)) === "2026-01-05 09:07", "个位数补 0", stampNow(new Date(2026, 0, 5, 9, 7)));

rmSync(dir, { recursive: true, force: true });
console.log(`\n结果：${pass} 项通过，${fail} 项失败`);
process.exit(fail === 0 ? 0 : 1);
