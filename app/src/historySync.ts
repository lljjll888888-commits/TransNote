/**
 * 内容列表响应的**「最新者胜」闸门**。
 *
 * 解决的问题（用户 2026-09 报的现象）：
 *   改完名字界面上是对的（数据库里也确实改了），但**切屏幕/切录音的过程中名字会
 *   悄悄变回默认的录音文件名**；对录音再做一次改动又恢复。
 *
 * 原因不是数据库写丢了，而是**过期的响应盖回来的**：
 *   `list_history` 的数据要通过 IPC 回来，只要有一个"改名之前发出"的请求还在飞，
 *   它回来时带着旧名字，就会把界面覆盖成旧的 —— 看起来就是"名字自己变回去了"。
 *
 * 所以每次请求都领一张票号，回来时必须**仍然是最新的票**才允许写界面；
 * 本地做了改动（改名/移动/删除）就立刻 `invalidate()`，把在飞的旧票全部作废。
 *
 * 单独放一个文件是为了能脱离 React 直接测（见 app/scripts/verify_history_sync.mjs）：
 * 这个 bug 的本质是时序，只有可重复的时序测试才拦得住它再回来。
 */

export interface ListGuard {
  /** 发起一次请求，领一张票 */
  begin(): number;
  /** 这份响应还能用吗（之后没有更新的请求、也没有本地改动） */
  accept(ticket: number): boolean;
  /** 本地已经改过了 → 作废所有在飞的响应 */
  invalidate(): void;
}

export function createListGuard(): ListGuard {
  let ticket = 0;
  return {
    begin: () => (ticket += 1),
    accept: (t) => t === ticket,
    invalidate: () => {
      ticket += 1;
    },
  };
}
