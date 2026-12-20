/** Scroll the active session row into view inside a session menu / list. */
export function scrollActiveSessionIntoView(root?: ParentNode | null): void {
  if (!root || !(root instanceof Element)) return;
  const active = root.querySelector<HTMLElement>(
    ".sess-item.active, .session-item.active",
  );
  active?.scrollIntoView({ block: "center", inline: "nearest" });
}
