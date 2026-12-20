import { onUnmounted, shallowRef } from "vue";

export interface ComposerCardAttachment {
  /** Workspace virtual path (also unique dedup key). */
  path: string;
  /** Display filename. */
  label: string;
  /** Rendered thumbnail data URL; empty string renders a fallback icon card. */
  previewDataUrl: string;
  /** Optional text notation for hover tooltip. */
  summary?: string;
  /** Optional extension-defined content kind. */
  kind?: string;
}

export type ComposerCardAttachResult = "inserted" | "updated" | "unavailable";

/** Backward-compatible aliases for existing chemical-structure attachment callers. */
export type ComposerChemAttachment = ComposerCardAttachment;
export type ComposerChemAttachResult = ComposerCardAttachResult;

const insert = shallowRef<((text: string) => void) | null>(null);
const attachCard = shallowRef<
  ((payload: ComposerCardAttachment) => ComposerCardAttachResult) | null
>(null);

/** ChatPanel registers the live composer; preview / message quote bars call this. */
export function registerComposerInsert(fn: (text: string) => void): void {
  insert.value = fn;
  onUnmounted(() => {
    if (insert.value === fn) insert.value = null;
  });
}

/** ChatPanel registers rich workspace-path card attachments shown above the input box. */
export function registerComposerCardAttachment(
  fn: (payload: ComposerCardAttachment) => ComposerCardAttachResult,
): void {
  attachCard.value = fn;
  onUnmounted(() => {
    if (attachCard.value === fn) attachCard.value = null;
  });
}

/** @deprecated Prefer `registerComposerCardAttachment`. */
export const registerComposerChemAttachment = registerComposerCardAttachment;

/** False on pages without a live composer (e.g. read-only snapshots). */
export function canInsertIntoComposer(): boolean {
  return insert.value !== null;
}

export function insertIntoComposer(text: string): boolean {
  const fn = insert.value;
  if (!fn || !text) return false;
  fn(text);
  return true;
}

export function attachCardToComposer(
  payload: ComposerCardAttachment,
): ComposerCardAttachResult {
  const fn = attachCard.value;
  if (!fn) return "unavailable";
  return fn(payload);
}

/** @deprecated Prefer `attachCardToComposer`. */
export const attachChemStructureToComposer = attachCardToComposer;
