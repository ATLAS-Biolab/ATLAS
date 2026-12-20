import { markRaw, reactive, type Component } from "vue";
import type { FileTypeIcon } from "@/lib/fileTypeIcon";
import type { WorkspaceRawScope } from "@/lib/workspaceRawUrl";
import type { PreviewFileSource } from "@/lib/previewTabs";

export type PreviewFetchMode = "text" | "text-head" | "signed-url" | "array-buffer" | "html" | "none";

export interface PreviewRendererProps {
  path: string | null;
  kind: string;
  content: string;
  binaryUrl: string;
  binaryData: ArrayBuffer | null;
  binaryLoading: boolean;
  binaryError: string;
  projectId?: string | null;
  sessionId?: string | null;
  active: boolean;
  source?: PreviewFileSource | null;
  headerTitle: string;
  mintRawUrl: (path: string) => Promise<string>;
}

export interface PreviewContribution {
  id: string;
  label: string;
  match: (ext: string, basename: string) => boolean;
  fetchMode: PreviewFetchMode;
  component: Component;
  fillView?: boolean;
  quotable?: boolean;
}

export interface PreviewToolContribution {
  id: string;
  order?: number;
  /** True when this tool requires an active chat/workbench session (hidden on standalone FilesView). */
  requiresSession?: boolean;
  component: Component;
}

export interface PreviewBannerContribution {
  id: string;
  match: (path: string, ext: string) => boolean;
  /** True when the banner invokes live workbench session actions (hidden on FilesView / read-only SnapshotView). */
  requiresSession?: boolean;
  component: Component;
}

export interface ChatUiBlockContribution {
  kind: string;
  interactive?: boolean;
  hideTitle?: boolean;
  frameless?: boolean;
  blockClass?: string;
  component: Component;
}

export interface WorkbenchTabContribution {
  id: string;
  order?: number;
  isEnabled: () => boolean;
  isOpen: () => boolean;
  isActive: () => boolean;
  title: () => string;
  activate: () => void;
  deactivate: () => void;
  close: () => void;
  /** Optional reactive counter; bumping triggers narrow-viewport center reveal. */
  focusSignal?: () => number;
  /** When true, FilePreviewStage mounts a teleport target inside FileTabStrip #actions. */
  hasStripActions?: boolean;
  hostClass?: string;
  component: Component;
}

export interface ComposerToolbarContribution {
  id: string;
  order?: number;
  isEnabled: () => boolean;
  component: Component;
}

interface ExtensionRegistryState {
  previews: PreviewContribution[];
  previewTools: PreviewToolContribution[];
  previewBanners: PreviewBannerContribution[];
  chatUiBlocks: Record<string, ChatUiBlockContribution>;
  workbenchTabs: WorkbenchTabContribution[];
  composerToolbar: ComposerToolbarContribution[];
  extraTextExtensions: Record<string, true>;
  fileTypeIcons: Record<string, FileTypeIcon>;
  registeredPacks: Record<string, true>;
}

const state = reactive<ExtensionRegistryState>({
  previews: [],
  previewTools: [],
  previewBanners: [],
  chatUiBlocks: {},
  workbenchTabs: [],
  composerToolbar: [],
  extraTextExtensions: {},
  fileTypeIcons: {},
  registeredPacks: {},
});

function upsertById<T extends { id: string; order?: number }>(list: T[], item: T): void {
  const idx = list.findIndex((existing) => existing.id === item.id);
  if (idx >= 0) list.splice(idx, 1, item);
  else list.push(item);
  list.sort((a, b) => (a.order ?? 100) - (b.order ?? 100));
}

export function isExtensionPackRegistered(packId: string): boolean {
  return Boolean(state.registeredPacks[packId]);
}

export function markExtensionPackRegistered(packId: string): void {
  state.registeredPacks[packId] = true;
}

export function registerPreviewContribution(contrib: PreviewContribution): void {
  const wrapped: PreviewContribution = { ...contrib, component: markRaw(contrib.component) };
  const idx = state.previews.findIndex((item) => item.id === wrapped.id);
  if (idx >= 0) state.previews.splice(idx, 1, wrapped);
  else state.previews.push(wrapped);
}

export function registerPreviewTool(contrib: PreviewToolContribution): void {
  upsertById(state.previewTools, { ...contrib, component: markRaw(contrib.component) });
}

export function registerPreviewBanner(contrib: PreviewBannerContribution): void {
  const wrapped: PreviewBannerContribution = { ...contrib, component: markRaw(contrib.component) };
  const idx = state.previewBanners.findIndex((item) => item.id === wrapped.id);
  if (idx >= 0) state.previewBanners.splice(idx, 1, wrapped);
  else state.previewBanners.push(wrapped);
}

export function registerChatUiBlock(contrib: ChatUiBlockContribution): void {
  state.chatUiBlocks[contrib.kind] = { ...contrib, component: markRaw(contrib.component) };
}

export function registerWorkbenchTab(contrib: WorkbenchTabContribution): void {
  upsertById(state.workbenchTabs, { ...contrib, component: markRaw(contrib.component) });
}

export function registerComposerToolbarItem(contrib: ComposerToolbarContribution): void {
  upsertById(state.composerToolbar, { ...contrib, component: markRaw(contrib.component) });
}

export function registerExtraTextExtensions(extensions: readonly string[]): void {
  for (const ext of extensions) {
    const clean = ext.trim().toLowerCase();
    if (clean) state.extraTextExtensions[clean] = true;
  }
}

export function registerFileTypeIcons(icons: Record<string, FileTypeIcon>): void {
  for (const [ext, icon] of Object.entries(icons)) {
    state.fileTypeIcons[ext.trim().toLowerCase()] = icon;
  }
}

// --- Query APIs consumed by core host ---

export function matchPreviewContribution(ext: string, basename: string): PreviewContribution | null {
  for (const item of state.previews) {
    if (item.match(ext, basename)) return item;
  }
  return null;
}

export function getPreviewContribution(kind: string): PreviewContribution | null {
  return state.previews.find((item) => item.id === kind) ?? null;
}

export function isRegisteredTextExtension(ext: string): boolean {
  return Boolean(state.extraTextExtensions[ext.toLowerCase()]);
}

export function getRegisteredFileTypeIcon(ext: string): FileTypeIcon | null {
  return state.fileTypeIcons[ext.toLowerCase()] ?? null;
}

export function getPreviewTools(): readonly PreviewToolContribution[] {
  return state.previewTools;
}

export function getMatchingPreviewBanners(
  path: string,
  ext: string,
  inSession = true,
): PreviewBannerContribution[] {
  return state.previewBanners.filter(
    (banner) => (!banner.requiresSession || inSession) && banner.match(path, ext),
  );
}

export function getChatUiBlockContribution(kind: string): ChatUiBlockContribution | null {
  return state.chatUiBlocks[kind] ?? null;
}

export function getWorkbenchTabs(allowedIds?: readonly string[] | null): WorkbenchTabContribution[] {
  if (!allowedIds) return state.workbenchTabs.filter((tab) => tab.isEnabled());
  const allow = new Set(allowedIds);
  return state.workbenchTabs.filter((tab) => allow.has(tab.id) && tab.isEnabled());
}

export function hasOpenWorkbenchTab(allowedIds?: readonly string[] | null): boolean {
  return getWorkbenchTabs(allowedIds).some((tab) => tab.isOpen());
}

export function getActiveWorkbenchTab(
  allowedIds?: readonly string[] | null,
): WorkbenchTabContribution | null {
  return getWorkbenchTabs(allowedIds).find((tab) => tab.isOpen() && tab.isActive()) ?? null;
}

export function deactivateAllWorkbenchTabs(exceptId?: string): void {
  for (const tab of state.workbenchTabs) {
    if (exceptId && tab.id === exceptId) continue;
    tab.deactivate();
  }
}

export function activateFirstOpenWorkbenchTab(
  allowedIds?: readonly string[] | null,
): WorkbenchTabContribution | null {
  const next = getWorkbenchTabs(allowedIds).find((tab) => tab.isOpen()) ?? null;
  if (!next) return null;
  deactivateAllWorkbenchTabs(next.id);
  next.activate();
  return next;
}

export function closeAllWorkbenchTabs(): void {
  for (const tab of state.workbenchTabs) {
    tab.close();
  }
}

export function getWorkbenchTabFocusSum(): number {
  let sum = 0;
  for (const tab of state.workbenchTabs) {
    if (tab.focusSignal) sum += tab.focusSignal();
  }
  return sum;
}

export function getComposerToolbarItems(): ComposerToolbarContribution[] {
  return state.composerToolbar.filter((item) => item.isEnabled());
}

export function resetExtensionRegistry(): void {
  state.previews.splice(0);
  state.previewTools.splice(0);
  state.previewBanners.splice(0);
  for (const k of Object.keys(state.chatUiBlocks)) delete state.chatUiBlocks[k];
  state.workbenchTabs.splice(0);
  state.composerToolbar.splice(0);
  for (const k of Object.keys(state.extraTextExtensions)) delete state.extraTextExtensions[k];
  for (const k of Object.keys(state.fileTypeIcons)) delete state.fileTypeIcons[k];
  for (const k of Object.keys(state.registeredPacks)) delete state.registeredPacks[k];
}

export type { WorkspaceRawScope };
