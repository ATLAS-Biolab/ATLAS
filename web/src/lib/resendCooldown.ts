/** 「发送验证码」按钮的前端冷却：按截止时间戳推算剩余秒数，组件用 interval 驱动刷新。 */

export const RESEND_COOLDOWN_SECONDS = 60;

export function cooldownDeadlineMs(nowMs: number, seconds: number = RESEND_COOLDOWN_SECONDS): number {
  return nowMs + seconds * 1000;
}

/** 剩余秒数（向上取整，保证最后一秒仍显示 1）；过期/非法输入返回 0 = 可重发。 */
export function cooldownRemainingSeconds(deadlineMs: number, nowMs: number): number {
  const remaining = deadlineMs - nowMs;
  if (!Number.isFinite(remaining) || remaining <= 0) return 0;
  return Math.ceil(remaining / 1000);
}
