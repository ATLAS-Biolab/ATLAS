const HOME_DRAFT_KEY = "atlas.home.draft";

/** 首页进入助手线程时预填到输入框的草稿（不自动发送）。 */
export function stashHomeHandoff(text = ""): void {
  const value = text.trim();
  if (value) sessionStorage.setItem(HOME_DRAFT_KEY, value);
  else sessionStorage.removeItem(HOME_DRAFT_KEY);
}

export function takeHomeHandoff(): string {
  const draft = sessionStorage.getItem(HOME_DRAFT_KEY)?.trim() || "";
  sessionStorage.removeItem(HOME_DRAFT_KEY);
  return draft;
}
