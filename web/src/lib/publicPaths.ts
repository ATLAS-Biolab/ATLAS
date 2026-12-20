/** 未登录也可进入的前端路径。 */
export const PUBLIC_AUTH_PATHS = new Set(["/", "/login"]);

/** 去掉多余的结尾斜杠。`/login/` 必须和 `/login` 是同一条路由。 */
export function normalizeRoutePath(path: string): string {
  if (path.length > 1 && path.endsWith("/")) return path.slice(0, -1);
  return path;
}

export function isPublicAuthPath(path: string): boolean {
  return PUBLIC_AUTH_PATHS.has(normalizeRoutePath(path));
}
