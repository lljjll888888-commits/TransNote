/**
 * 竞态安全的 Tauri 事件监听。
 *
 * 为什么需要它（2026-09 代码审计发现的泄漏）
 * ------------------------------------------
 * `listen()` 返回的是 **Promise**，所以全项目原来是这么写的：
 *
 * ```ts
 * const un = listen("x", cb);
 * return () => { un.then((f) => f()); };   // ← 有洞
 * ```
 *
 * 组件在 Promise 兑现**之前**卸载时，cleanup 里那个 `un` 还只是个 promise，
 * 拿不到取消函数 —— 什么也取消不掉。于是监听器永久留在事件总线上，
 * 之后每次事件都会 `setState` 到一个已卸载的组件（React 会报警/浪费渲染）。
 * 页面切换越频繁（录音页 ↔ 字幕页 ↔ 设置页）漏得越多。
 *
 * 这里的做法：用一个 `dead` 标记兜住竞态 ——
 *   * 卸载前兑现 → cleanup 正常调用取消函数；
 *   * 卸载后兑现 → 兑现时自己把自己取消（`if (dead) f()`）。
 *
 * 单独一个文件 + 可注入的 `listenFn` 是为了能脱离 Tauri 直接测
 * （见 `app/scripts/verify_listen_safe.mjs`：用假 listen 复现"卸载早于兑现"）。
 */

export type UnlistenFn = () => void;

/** 只要求调用方给的东西：一个返回 Promise<取消函数> 的 listen */
export type ListenFn = (
  event: string,
  handler: (payload: unknown) => void
) => Promise<UnlistenFn>;

/**
 * 注册监听并返回**同步可用**的取消函数。
 *
 * @param listenFn 实际的 listen（正常用 `@tauri-apps/api/event` 的 listen；
 *                 测试里注入假的以便复现竞态）
 * @param event    事件名
 * @param handler  只接 payload（Tauri 的 event 对象里我们只用 payload）
 */
export function listenSafeWith<T>(
  listenFn: ListenFn,
  event: string,
  handler: (payload: T) => void
): UnlistenFn {
  let dead = false;
  let un: UnlistenFn | undefined;
  listenFn(event, (payload) => {
    // ⚠️ 这个 dead 判断不能省：取消函数要等 Promise 兑现才拿得到，
    // 而"卸载"可能就发生在同一轮微任务里 —— 那一瞬间监听器还挂着，
    // 事件仍会被投递进来。先判断再回调，窗口就彻底关上了
    // （测试里第 ② 组就是靠它才严格通过的）。
    if (!dead) handler(payload as T);
  })
    .then((f) => {
      if (dead) {
        // 已经卸载了才拿到取消函数 → 立刻自我取消，别把监听器留在总线上
        try {
          f();
        } catch {
          /* 取消失败也没别的办法，静默总比抛到事件回调里好 */
        }
      } else {
        un = f;
      }
    })
    .catch(() => {
      /* 注册失败（窗口正在关闭等）：没有监听器，也就没什么要取消的 */
    });
  return () => {
    dead = true;
    try {
      un?.();
    } catch {
      /* 同上 */
    }
  };
}
