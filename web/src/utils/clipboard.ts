/**
 * Copy text to the system clipboard.
 *
 * Prefer the async Clipboard API (HTTPS / localhost). Fall back to a hidden
 * textarea + execCommand for HTTP deployments and older browsers where
 * `navigator.clipboard` is missing or blocked.
 */
export async function copyTextToClipboard(text: string): Promise<boolean> {
  const value = text;
  if (!value) return false;

  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      // Fall through to legacy path (common on non-HTTPS origins).
    }
  }

  return copyTextViaExecCommand(value);
}

/**
 * Copy text that is still being fetched. Safari drops the click's user activation
 * once a network round-trip is awaited, so hand the pending text to ClipboardItem
 * synchronously when supported; otherwise await it and copy normally.
 */
export async function copyPendingTextToClipboard(pending: Promise<string>): Promise<boolean> {
  const canWriteItem =
    typeof ClipboardItem !== "undefined" &&
    typeof navigator !== "undefined" &&
    typeof navigator.clipboard?.write === "function";
  if (canWriteItem) {
    try {
      const blob = pending.then((text) => new Blob([text], { type: "text/plain" }));
      await navigator.clipboard.write([new ClipboardItem({ "text/plain": blob })]);
      return true;
    } catch {
      // Fall through: pending text may still resolve, copy it the classic way.
    }
  }
  try {
    return await copyTextToClipboard(await pending);
  } catch {
    return false;
  }
}

function copyTextViaExecCommand(text: string): boolean {
  if (typeof document === "undefined") return false;

  const textarea = document.createElement("textarea");
  textarea.value = text;
  textarea.setAttribute("readonly", "");
  textarea.style.position = "fixed";
  textarea.style.top = "0";
  textarea.style.left = "0";
  textarea.style.width = "1px";
  textarea.style.height = "1px";
  textarea.style.padding = "0";
  textarea.style.border = "none";
  textarea.style.outline = "none";
  textarea.style.boxShadow = "none";
  textarea.style.background = "transparent";
  textarea.style.opacity = "0";

  document.body.appendChild(textarea);
  textarea.focus();
  textarea.select();
  textarea.setSelectionRange(0, textarea.value.length);

  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  } finally {
    document.body.removeChild(textarea);
  }
  return ok;
}
