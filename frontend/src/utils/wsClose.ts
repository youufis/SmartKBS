/**
 * WebSocket 关闭码：这几种重连也不会变（未认证/无权限/房间不存在）。
 *
 * 后端为了把 4401/4403 这类应用码送到浏览器，必须"先 accept 再 close()"，
 * 所以前端会先收到一次 onopen 再收到 onclose(code)。任何"onopen 里把重试计数
 * 清零"的实现，如果 onclose 不看关闭码，就会变成无限重连的 3 秒循环。
 */
export const NON_RETRYABLE_WS_CODES = new Set([4001, 4401, 4403, 4404, 4410])

export function isNonRetryableClose(code: number): boolean {
  return NON_RETRYABLE_WS_CODES.has(code)
}
