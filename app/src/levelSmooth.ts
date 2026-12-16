/**
 * 麦克风电平条的"一帧"（用户 2026-09-27 要求刷新率 60 帧）。
 *
 * 为什么要有这个纯函数：后端只有 ~10Hz 的新数据（音频回调本身 ~100ms 一块），
 * 想要 60fps 的顺滑观感，只能在前端逐帧把"显示值"朝"目标值"逼近。
 * 把它抽出来是为了能真的测一测（`verify_level_smooth.mjs`）：
 *   - 每帧都要动（不然 60fps 白画，看着还是 10Hz 的台阶）；
 *   - 上升要快（说话立刻有反应）、回落要慢（一个短音节不该"闪一下就没"）；
 *   - 不越界、不过冲、最终能归零。
 */

/** 上升系数：一帧走完剩余距离的一半 → 3 帧到 ~87%，听觉上"立刻响应" */
export const LEVEL_ATTACK = 0.5;
/** 回落系数：慢得多 → 视觉上像真实电平表，不会闪烁 */
export const LEVEL_RELEASE = 0.12;
/** 低于这个值就直接归零（否则会永远留着一条几乎看不见的小白点） */
const LEVEL_EPSILON = 0.004;

/** 返回下一帧的显示值（输入输出都是 0..1） */
export function stepLevel(shown: number, target: number): number {
  const a = target > shown ? LEVEL_ATTACK : LEVEL_RELEASE;
  let next = shown + (target - shown) * a;
  if (target === 0 && next < LEVEL_EPSILON) next = 0;
  return Math.min(1, Math.max(0, next));
}
