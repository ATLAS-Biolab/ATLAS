import type { InjectionKey } from "vue";

export interface SessionListActions {
  renameSession: (sessionId: string, title: string) => Promise<boolean>;
  markSessionUnread: (sessionId: string) => Promise<boolean>;
}

export const sessionListActionsKey: InjectionKey<SessionListActions> = Symbol("atlas.sessionListActions");
