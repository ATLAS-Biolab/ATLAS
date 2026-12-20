import { isUserFacingChatSessionId } from "@/lib/sessionId";

/** Minimal session shape needed to choose which chat to reopen. */
export interface BootstrapSessionRef {
  id: string;
  title: string;
}

/**
 * Choose the session to reconnect on /agent (or /assistant) load.
 *
 * Untitled rows are placeholders (hidden from the sidebar). If any titled
 * conversation exists, never land on a placeholder — otherwise a leftover
 * "新会话" looks like history vanished.
 */
export function pickBootstrapSessionId(
  sessions: readonly BootstrapSessionRef[],
  options: {
    preferredSessionId?: string | null;
    storedSessionId?: string | null;
  } = {},
): string | null {
  const primary = sessions.filter((session) => isUserFacingChatSessionId(session.id));
  const titled = primary.filter((session) => session.title.trim().length > 0);
  const pool = titled.length > 0 ? titled : primary;

  const preferred = options.preferredSessionId;
  if (
    preferred &&
    isUserFacingChatSessionId(preferred) &&
    primary.some((session) => session.id === preferred)
  ) {
    return preferred;
  }

  const stored = options.storedSessionId;
  if (stored && pool.some((session) => session.id === stored)) {
    return stored;
  }

  return pool[0]?.id ?? null;
}
