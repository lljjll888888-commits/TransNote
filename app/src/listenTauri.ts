/**
 * `listenSafeWith` 的 Tauri 适配层（把真实 `listen` 注入进去）。
 *
 * 单独一个文件是为了让 `listenSafe.ts` 保持**纯逻辑、零依赖** ——
 * 那样 `app/scripts/verify_listen_safe.mjs` 才能在 Node 里直接跑它、
 * 用假 listen 复现"卸载早于兑现"的泄漏时序。
 */
import { listen } from "@tauri-apps/api/event";
import { listenSafeWith, type ListenFn, type UnlistenFn } from "./listenSafe";

/** 把 Tauri 的 `listen`（回调收整个 Event 对象）适配成只给 payload */
const tauriListen: ListenFn = (event, handler) =>
  listen(event, (e) => handler((e as { payload: unknown }).payload));

/** 注册一个竞态安全的事件监听，返回**同步可用**的取消函数。 */
export function listenSafe<T>(event: string, handler: (payload: T) => void): UnlistenFn {
  return listenSafeWith<T>(tauriListen, event, handler);
}

/**
 * 同上，但回调收到的是**整个事件对象**（`e.payload`）——
 * 与 Tauri 原生 `listen` 的回调形状一致，方便把已有代码原地换过来
 * （调用点只需要改函数名与 cleanup，不用动回调体）。
 */
const rawListen: ListenFn = (event, handler) => listen(event, handler as never);

export function listenSafeEvent<T>(
  event: string,
  handler: (e: { payload: T }) => void
): UnlistenFn {
  return listenSafeWith<{ payload: T }>(rawListen, event, handler);
}
