export interface AdminUserIdentity {
  nickname?: string | null;
  username?: string | null;
}

/** 后台统一用户展示名：优先昵称，缺省回退用户名（不展示底层 user_id）。 */
export function adminUserName(
  user?: AdminUserIdentity | null,
  fallback = "—",
): string {
  const nickname = (user?.nickname ?? "").trim();
  if (nickname) return nickname;
  const username = (user?.username ?? "").trim();
  if (username) return username;
  return fallback;
}
