import {
  computed,
  createVNode,
  getCurrentInstance,
  h,
  nextTick,
  onMounted,
  onUnmounted,
  ref,
  render,
  watch,
  type ComputedRef,
  type Ref,
} from "vue";
import { t } from "@/i18n";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import FileTypeGlyph from "@/components/FileTypeGlyph.vue";
import ComposerInlineChip from "@/components/ComposerInlineChip.vue";
import type ComposerMentionPicker from "@/components/ComposerMentionPicker.vue";
import type ComposerSlashMenu from "@/components/ComposerSlashMenu.vue";
import type { SlashCommand } from "@/components/ComposerSlashMenu.vue";
import PluginPackIcon from "@/components/PluginPackIcon.vue";
import {
  useComposerWorkspaceFiles,
  type PendingWorkspaceFile,
  type WorkspaceAttachmentRef,
} from "@/composables/useComposerWorkspaceFiles";
import {
  useComposerContext,
  type ComposerContext,
  type ComposerMention,
  type SlashCommandInvocation,
} from "@/composables/useComposerContext";
import { fileBasename } from "@/composables/filePathChip";
import {
  registerComposerCardAttachment,
  registerComposerInsert,
  type ComposerCardAttachment,
} from "@/composables/useComposerInsert";
import {
  dispatchWorkspaceCardOpen,
  emitWorkspaceCardCommit,
} from "@/extensions/workspaceBus";
import {
  captureSelection,
  chipBeforeCaret,
  COMPOSER_CHIP_ATTR,
  composeQuotedContentFromEditor,
  createChipHost,
  deletePlainBeforeCaret,
  insertNodeAtCaret,
  insertTextAtCaret,
  placeCaretEnd,
  readComposerPlainText,
  readLiveComposerRefs,
  restoreSelection,
  textBeforeCaret,
} from "@/lib/composerInlineEditor";
import {
  composeQuotedContent,
  fileQuoteChipText,
  isMessageQuote,
  MESSAGE_QUOTE_PATH,
  parseFileQuoteFences,
  sameFileQuote,
  type FileQuote,
} from "@/lib/selectionQuote";
import { useDraftEnhancement } from "@/composables/useDraftEnhancement";
import type { ToastVariant } from "@/composables/useToast";
import { readDraftSnapshot } from "@/lib/draftEditor";
import {
  commandNeedsArgs,
  isArgPickerCommand,
  isImmediateUiCommand,
  parseSlashLine,
  reconcileStagedSlash,
  SLASH_COMMANDS_ENABLED,
  type SlashArgKind,
} from "@/lib/composerSlash";
import {
  computeComposerMenuPosition,
  type ComposerMenuPosition,
} from "@/lib/composerMenuPosition";
import { classifyComposerPaste, extractDataTransferFiles } from "@/lib/composerPaste";
import { openableMentionPath } from "@/lib/userMessageDisplay";
import { useLlmStore } from "@/stores/llm";
import { mentionChipIcon } from "./chatTurnHelpers";

export interface ComposerEditorOptions {
  modelValue: ComputedRef<string>;
  projectId: ComputedRef<string | null | undefined>;
  sessionId: ComputedRef<string | null | undefined>;
  placeholder: ComputedRef<string>;
  historyLoading: ComputedRef<boolean>;
  querying: ComputedRef<boolean>;
  cancelling: ComputedRef<boolean>;
  queueEnabled: ComputedRef<boolean>;
  queueFull: ComputedRef<boolean>;
  readonly: ComputedRef<boolean>;
  reviewQuerying: ComputedRef<boolean>;
  editingUser: ComputedRef<boolean>;
  waitingForAssistantChoice: ComputedRef<boolean>;
  composerAttachments: ComputedRef<boolean>;
  hasOpenChemFileListener: ComputedRef<boolean>;
  editorRef: Ref<HTMLElement | null>;
  composerRef: Ref<HTMLElement | null>;
  fileInputRef: Ref<HTMLInputElement | null>;
  mentionPickerRef: Ref<InstanceType<typeof ComposerMentionPicker> | null>;
  slashMenuRef: Ref<InstanceType<typeof ComposerSlashMenu> | null>;
  onModelValue: (value: string) => void;
  onSend: (context: ComposerContext, attachments: WorkspaceAttachmentRef[], text?: string) => void;
  onSlashCommand: (command: SlashCommand) => void;
  onOpenFile: (path: string) => void;
  onOpenChemFile: (path: string) => void;
  onWorkspaceFileUploaded: (path: string) => void;
  onNotice: (variant: ToastVariant, message: string) => void;
}

const COMPOSER_MIN_HEIGHT = Math.round(15 * 1.625 * 2);
const COMPOSER_MAX_HEIGHT = 200;

function tokenizeArgs(input: string): string[] {
  const out: string[] = [];
  const re = /"([^"]*)"|'([^']*)'|(\S+)/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(input)) !== null) {
    out.push(match[1] ?? match[2] ?? match[3]);
  }
  return out;
}

function parseSlashInvocation(text: string): SlashCommandInvocation | null {
  const trimmed = text.trim();
  if (!trimmed.startsWith("/")) return null;
  const tokens = tokenizeArgs(trimmed.slice(1));
  if (!tokens.length) return null;
  const [name, ...args] = tokens;
  if (!/^[a-z][a-z0-9._-]*$/.test(name)) return null;
  return { name, args, raw: trimmed };
}

function uiSlashCommand(name: string): SlashCommand | null {
  if (name === "help") {
    return { name: "help", description: t("chat.slash.help"), args_schema: null, scope: "ui" };
  }
  if (name === "clear") {
    return { name: "clear", description: t("chat.slash.clear"), args_schema: null, scope: "ui" };
  }
  if (name === "theme") {
    return { name: "theme", description: t("chat.slash.theme"), args_schema: null, scope: "ui" };
  }
  return null;
}

/**
 * Rich contenteditable composer controller: inline mention/quote chips, @/# trigger
 * menus, workspace file & extension card attachments, draft enhancement, and submission.
 */
export function useComposerEditor(options: ComposerEditorOptions) {
  const { editorRef, composerRef, fileInputRef, mentionPickerRef, slashMenuRef } = options;

  const instance = getCurrentInstance();
  const llmStore = useLlmStore();
  const inputModel = ref(options.modelValue.value);

  const {
    mentions,
    slashCommand,
    hasMentions,
    addMention,
    removeMention,
    setSlashCommand,
    clear: clearContext,
    serialize,
  } = useComposerContext(() => options.sessionId.value);

  const fileQuotes = ref<FileQuote[]>([]);
  const chipQuotes = new WeakMap<HTMLElement, FileQuote>();
  let quoteChipSeq = 0;

  const {
    files: workspaceFiles,
    hasFiles: hasWorkspaceFiles,
    hasReadyFiles: hasReadyWorkspaceFiles,
    isUploading: workspaceFilesUploading,
    hasFailed: hasFailedWorkspaceFiles,
    firstError: workspaceFilesFirstError,
    addFiles: addWorkspaceFiles,
    retry: retryWorkspaceFile,
    remove: removeWorkspaceFile,
    clear: clearWorkspaceFiles,
    serializeAttachments,
  } = useComposerWorkspaceFiles({
    scope: () => ({ projectId: options.projectId.value, sessionId: options.sessionId.value }),
    onUploaded: (path) => options.onWorkspaceFileUploaded(path),
    onError: (message) => {
      options.onNotice("danger", message);
    },
  });

  const chemAttachments = ref<ComposerCardAttachment[]>([]);
  const hasChemAttachments = computed(() => chemAttachments.value.length > 0);
  const dropActive = ref(false);

  const mentionOpen = ref(false);
  const mentionQuery = ref("");
  const mentionTriggerStart = ref(-1);
  const slashOpen = ref(false);
  const slashQuery = ref("");
  const slashArgKind = ref<SlashArgKind | null>(null);
  const slashArgQuery = ref("");

  const mentionArgOpen = computed(
    () => slashArgKind.value === "skill" || slashArgKind.value === "agent",
  );
  const mentionArgKind = computed(() => {
    if (slashArgKind.value === "skill") return "skill" as const;
    if (slashArgKind.value === "agent") return "agent_profile" as const;
    return null;
  });

  const slashArgItems = computed((): SlashCommand[] | null => {
    if (slashArgKind.value === "model") {
      const auto: SlashCommand = {
        name: "auto",
        description: t("chat.model.auto"),
        args_schema: null,
        scope: "session",
      };
      return [
        auto,
        ...llmStore.models.map((model) => ({
          name: model.id,
          description: model.display_name,
          args_schema: null,
          scope: "session" as const,
        })),
      ];
    }
    if (slashArgKind.value === "plan") {
      return [
        { name: "on", description: t("chat.slash.planOn"), args_schema: null, scope: "session" },
        { name: "off", description: t("chat.slash.planOff"), args_schema: null, scope: "session" },
      ];
    }
    return null;
  });

  /** IME 组字中；此期间 Enter 用于确认候选，不能发送。 */
  const composerComposing = ref(false);
  const composerMenuPosition = ref<ComposerMenuPosition>({
    left: 0,
    width: 420,
    maxHeight: 420,
  });

  const canSend = computed(
    () =>
      Boolean(
        inputModel.value.trim() ||
          hasMentions.value ||
          hasReadyWorkspaceFiles.value ||
          hasChemAttachments.value ||
          fileQuotes.value.length,
      ) && !workspaceFilesUploading.value,
  );

  const hasInlineRefs = computed(() => fileQuotes.value.length > 0 || hasMentions.value);
  const editorEmpty = computed(() => !inputModel.value.trim() && !hasInlineRefs.value);
  const composerPlaceholder = computed(() => {
    if (options.historyLoading.value) return t("chat.composer.loading");
    if (hasInlineRefs.value) return "";
    if (options.placeholder.value) return options.placeholder.value;
    if (
      options.queueEnabled.value &&
      options.querying.value &&
      !options.waitingForAssistantChoice.value &&
      !options.cancelling.value &&
      !options.reviewQuerying.value &&
      !options.editingUser.value
    ) {
      return options.queueFull.value
        ? t("chat.composer.placeholderQueueFull")
        : t("chat.composer.placeholderRunning");
    }
    return t("chat.composer.placeholder");
  });

  function upsertChemAttachment(incoming: ComposerCardAttachment): "inserted" | "updated" {
    const existingIdx = chemAttachments.value.findIndex((item) => item.path === incoming.path);
    if (existingIdx >= 0) {
      chemAttachments.value = chemAttachments.value.map((item, idx) =>
        idx === existingIdx ? { ...incoming } : item,
      );
      return "updated";
    }
    chemAttachments.value = [...chemAttachments.value, { ...incoming }];
    return "inserted";
  }

  function removeChemAttachment(path: string) {
    chemAttachments.value = chemAttachments.value.filter((item) => item.path !== path);
  }

  function clearChemAttachments() {
    if (chemAttachments.value.length) chemAttachments.value = [];
  }

  function onChemAttachmentClick(item: ComposerCardAttachment) {
    if (options.hasOpenChemFileListener.value) {
      options.onOpenChemFile(item.path);
    } else if (!dispatchWorkspaceCardOpen(item.path, item.kind)) {
      options.onOpenFile(item.path);
    }
  }

  function openAttachmentPicker() {
    fileInputRef.value?.click();
  }

  async function addComposerFiles(incoming: Iterable<File>) {
    const list = Array.from(incoming);
    if (list.length === 0) return;
    await addWorkspaceFiles(list);
  }

  function onWorkspaceFileChipClick(item: PendingWorkspaceFile) {
    if (item.status === "ready") {
      options.onOpenFile(item.path);
    } else if (item.status === "failed") {
      void retryWorkspaceFile(item.key);
    }
  }

  function onRemoveWorkspaceFile(key: string) {
    removeWorkspaceFile(key);
  }

  function onAttachmentStripWheel(event: WheelEvent) {
    const el = event.currentTarget as HTMLElement | null;
    if (!el || el.scrollWidth <= el.clientWidth) return;
    if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
      event.preventDefault();
      el.scrollLeft += event.deltaY;
    }
  }

  async function onAttachmentPick(event: Event) {
    const input = event.target as HTMLInputElement;
    await addComposerFiles(input.files ?? []);
    // 清空 value，否则连续选同一文件不会再触发 change。
    input.value = "";
  }

  async function onComposerPaste(event: ClipboardEvent) {
    if (options.historyLoading.value || options.reviewQuerying.value) {
      event.preventDefault();
      return;
    }
    const clipboard = event.clipboardData;
    if (!clipboard) return;
    const action = classifyComposerPaste(clipboard, {
      allowAttachments: options.composerAttachments.value,
    });
    // 始终接管 contenteditable 的默认粘贴，防止纯 HTML / <img> 直接灌入输入框 DOM。
    event.preventDefault();
    if (action.kind === "files") {
      await addComposerFiles(action.files);
      return;
    }
    if (action.kind === "text") {
      insertPlainOrQuotes(action.text);
    }
  }

  function onComposerDragOver(event: DragEvent) {
    if (options.historyLoading.value || options.reviewQuerying.value) return;
    if (!Array.from(event.dataTransfer?.types ?? []).includes("Files")) return;
    event.preventDefault();
    dropActive.value = true;
  }

  function onComposerDragLeave() {
    dropActive.value = false;
  }

  async function onComposerDrop(event: DragEvent) {
    if (options.historyLoading.value || options.reviewQuerying.value) {
      dropActive.value = false;
      return;
    }
    const files = extractDataTransferFiles(event.dataTransfer);
    if (files.length === 0) return;
    event.preventDefault();
    dropActive.value = false;
    await addComposerFiles(files);
  }

  function isComposerMenuVisible(): boolean {
    return mentionOpen.value || slashOpen.value || mentionArgOpen.value;
  }

  function updateComposerMenuPosition() {
    const el = composerRef.value ?? editorRef.value;
    if (!el) return;
    composerMenuPosition.value = computeComposerMenuPosition(el.getBoundingClientRect(), {
      width: window.innerWidth,
      height: window.innerHeight,
    });
  }

  function onWindowScroll() {
    if (!isComposerMenuVisible()) return;
    updateComposerMenuPosition();
  }

  let autoResizeScheduled = false;

  function autoResize() {
    autoResizeScheduled = false;
    const el = editorRef.value;
    if (!el) return;
    el.style.height = "auto";
    const contentHeight = el.scrollHeight;
    const newHeight = Math.min(Math.max(contentHeight, COMPOSER_MIN_HEIGHT), COMPOSER_MAX_HEIGHT);
    el.style.height = `${newHeight}px`;
    el.style.overflowY = contentHeight > COMPOSER_MAX_HEIGHT ? "auto" : "hidden";
  }

  function scheduleAutoResize() {
    if (autoResizeScheduled) return;
    autoResizeScheduled = true;
    void nextTick(autoResize);
  }

  let composerCaret: Range | null = null;

  function rememberComposerCaret() {
    const el = editorRef.value;
    if (!el) return;
    const range = captureSelection(el);
    if (range) composerCaret = range;
  }

  function restoreComposerCaret() {
    const el = editorRef.value;
    if (!el) return;
    restoreSelection(el, composerCaret);
  }

  const mountedChipHosts = new Set<HTMLElement>();

  function unmountChipHost(host: HTMLElement) {
    mountedChipHosts.delete(host);
    render(null, host);
  }

  function renderChip(vnode: ReturnType<typeof createVNode>, host: HTMLElement) {
    if (instance?.appContext) vnode.appContext = instance.appContext;
    render(vnode, host);
  }

  function pruneDetachedRefs() {
    const el = editorRef.value;
    const live = readLiveComposerRefs(el);
    for (const host of [...mountedChipHosts]) {
      if (el?.contains(host)) continue;
      unmountChipHost(host);
    }
    for (const mention of mentions.value) {
      if (!live.mentionIds.has(mention.id)) removeMention(mention.id);
    }
    if (!fileQuotes.value.length) return;
    const liveQuotes: FileQuote[] = [];
    for (const host of live.quoteHosts) {
      const quote = chipQuotes.get(host);
      if (quote) liveQuotes.push(quote);
    }
    const unchanged =
      liveQuotes.length === fileQuotes.value.length &&
      liveQuotes.every((item, index) => sameFileQuote(item, fileQuotes.value[index]));
    if (!unchanged) fileQuotes.value = liveQuotes;
  }

  function syncEditorToModel() {
    const el = editorRef.value;
    if (!el) return;
    inputModel.value = readComposerPlainText(el);
    rememberComposerCaret();
    pruneDetachedRefs();
  }

  function clearComposerEditor() {
    const el = editorRef.value;
    if (!el) return;
    el.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`).forEach(unmountChipHost);
    el.innerHTML = "";
    pruneDetachedRefs();
  }

  function syncSlashWithEditor() {
    const staged = slashCommand.value;
    if (!staged) return;
    const next = reconcileStagedSlash(
      inputModel.value,
      staged,
      parseSlashInvocation(inputModel.value),
    );
    if (next !== staged) setSlashCommand(next);
  }

  function writeComposerText(text: string) {
    const el = editorRef.value;
    if (!el || readComposerPlainText(el) === text) return;
    clearComposerEditor();
    el.textContent = text;
    inputModel.value = text;
    syncSlashWithEditor();
    placeCaretEnd(el);
    rememberComposerCaret();
    void nextTick(autoResize);
  }

  function captureDraft() {
    const el = editorRef.value;
    if (!el) return null;
    return readDraftSnapshot(
      el,
      (host) => {
        const mention = mentions.value.find((item) => item.id === host.dataset.chipId);
        if (!mention) return undefined;
        const { icon_url: _icon, scope_type: _scope, origin: _origin, ...wire } = mention;
        return wire;
      },
      (host) => chipQuotes.get(host),
      {
        session: options.sessionId.value,
        project: options.projectId.value,
        model: llmStore.selection,
        attachments: workspaceFiles.value.map((item) => ({ key: item.key, name: item.name })),
      },
    );
  }

  const draftEnhancement = useDraftEnhancement({
    read: captureDraft,
    scope: () => ({
      session_id: options.sessionId.value ?? null,
      project_id: options.projectId.value ?? null,
      model_selection: llmStore.selection,
    }),
    afterApply: () => {
      syncEditorToModel();
      if (editorRef.value) placeCaretEnd(editorRef.value);
      void nextTick(autoResize);
    },
  });

  const canEnhanceDraft = computed(() => {
    const text = inputModel.value;
    if (/^\s*\//.test(text) && !/^\s*\/(skill|model|agent|plan)\b/.test(text)) return false;
    return Boolean(text.trim());
  });

  let draftObserver: MutationObserver | null = null;
  watch(
    editorRef,
    (el) => {
      draftObserver?.disconnect();
      if (!el) return;
      draftObserver = new MutationObserver(() => draftEnhancement.invalidate());
      draftObserver.observe(el, { childList: true, characterData: true, subtree: true });
    },
    { flush: "post" },
  );

  watch(
    () => {
      if (
        !draftEnhancement.loading.value &&
        !draftEnhancement.error.value &&
        draftEnhancement.undoState.value === null
      ) {
        return null;
      }
      return [
        inputModel.value,
        options.sessionId.value,
        options.projectId.value,
        llmStore.selection,
        JSON.stringify(serialize()),
        workspaceFiles.value.map((item) => `${item.key}:${item.status}`).join(","),
        chemAttachments.value.map((item) => item.path).join(","),
      ];
    },
    (next) => {
      if (next !== null) draftEnhancement.invalidate();
    },
  );

  function mentionIconVNode(mention: ComposerMention) {
    if (mention.icon_url) {
      return h(PluginPackIcon, {
        src: mention.icon_url,
        fallback: mentionChipIcon(mention),
        size: "sm",
      });
    }
    if (mention.kind === "workspace_path") {
      return h(FileTypeGlyph, { filename: mention.label, compact: true });
    }
    return h(AtlasIcon, { name: mentionChipIcon(mention), size: "sm" });
  }

  function removeChipHost(host: HTMLElement) {
    const kind = host.getAttribute(COMPOSER_CHIP_ATTR);
    const id = host.dataset.chipId || "";
    if (kind === "mention" && id) removeMention(id);
    if (kind === "quote") {
      const quote = chipQuotes.get(host);
      if (quote) {
        fileQuotes.value = fileQuotes.value.filter((item) => !sameFileQuote(item, quote));
      }
    }
    const next = host.nextSibling;
    unmountChipHost(host);
    host.remove();
    if (next?.nodeType === Node.TEXT_NODE) {
      const text = next as Text;
      if (/^\s/.test(text.data)) text.deleteData(0, 1);
    }
    syncEditorToModel();
    void nextTick(autoResize);
  }

  function onComposerMentionActivate(mention: ComposerMention) {
    const path = openableMentionPath({
      kind: mention.kind,
      id: mention.id,
      label: mention.label,
      resource_kind: mention.resource_kind,
    });
    if (path) options.onOpenFile(path);
  }

  function mountMentionChip(mention: ComposerMention): HTMLElement {
    const host = createChipHost("mention", mention.id);
    mountedChipHosts.add(host);
    renderChip(
      createVNode(
        ComposerInlineChip,
        {
          label: `@${mention.label}`,
          removable: true,
          removeLabel: t("chat.mention.remove", { label: mention.label }),
          onActivate: () => onComposerMentionActivate(mention),
          onRemove: () => removeChipHost(host),
        },
        { icon: () => mentionIconVNode(mention) },
      ),
      host,
    );
    return host;
  }

  function onQuoteChipActivate(quote: FileQuote) {
    if (isMessageQuote(quote)) return;
    options.onOpenFile(quote.path);
  }

  function mountQuoteChip(quote: FileQuote): HTMLElement {
    const host = createChipHost("quote", `q${++quoteChipSeq}`);
    chipQuotes.set(host, quote);
    mountedChipHosts.add(host);
    const message = isMessageQuote(quote);
    const name = message ? t("chat.composer.quote") : fileBasename(quote.path);
    renderChip(
      createVNode(
        ComposerInlineChip,
        {
          label: fileQuoteChipText(quote.path, quote.excerpt),
          preview: quote.excerpt,
          previewTitle: name,
          removable: true,
          removeLabel: t("chat.composer.quoteRemove"),
          onActivate: () => onQuoteChipActivate(quote),
          onRemove: () => removeChipHost(host),
        },
        {
          icon: () =>
            message
              ? h(AtlasIcon, { name: "i-quote", size: "sm" })
              : h(FileTypeGlyph, { filename: name, compact: true }),
        },
      ),
      host,
    );
    return host;
  }

  function addFileQuotes(incoming: FileQuote[]) {
    if (!incoming.length) return;
    const next = [...fileQuotes.value];
    for (const quote of incoming) {
      if (next.some((item) => sameFileQuote(item, quote))) continue;
      next.push(quote);
    }
    fileQuotes.value = next;
  }

  function clearFileQuotes() {
    if (fileQuotes.value.length) fileQuotes.value = [];
  }

  function insertFileQuoteAtCaret(quote: FileQuote) {
    const el = editorRef.value;
    if (!el) return;
    if (fileQuotes.value.some((item) => sameFileQuote(item, quote))) {
      restoreComposerCaret();
      return;
    }
    addFileQuotes([quote]);
    restoreComposerCaret();
    insertNodeAtCaret(el, mountQuoteChip(quote));
    rememberComposerCaret();
  }

  function insertPlainOrQuotes(text: string) {
    const el = editorRef.value;
    if (el) {
      const live = captureSelection(el);
      if (live) composerCaret = live;
      restoreComposerCaret();
    }
    const parsed = parseFileQuoteFences(text);
    if (parsed.quotes.length) {
      for (const quote of parsed.quotes) insertFileQuoteAtCaret(quote);
      if (parsed.rest && el) insertTextAtCaret(el, parsed.rest);
    } else if (el) {
      insertTextAtCaret(el, text);
    } else {
      inputModel.value = inputModel.value ? `${inputModel.value.trimEnd()}\n\n${text}` : text;
    }
    syncEditorToModel();
    syncSlashWithEditor();
    void nextTick(autoResize);
  }

  function closeMention() {
    mentionOpen.value = false;
    mentionTriggerStart.value = -1;
  }

  function closeSlash() {
    slashOpen.value = false;
    slashArgKind.value = null;
    slashArgQuery.value = "";
  }

  function detectTriggers() {
    const el = editorRef.value;
    const before = el ? textBeforeCaret(el) : inputModel.value;

    if (SLASH_COMMANDS_ENABLED) {
      const slash = parseSlashLine(before);
      if (slash) {
        closeMention();
        if (slash.hasSpace && isArgPickerCommand(slash.name)) {
          slashArgKind.value = slash.name;
          slashArgQuery.value = slash.arg;
          slashOpen.value = slash.name === "model" || slash.name === "plan";
          slashQuery.value = slash.arg;
          if (slashOpen.value) updateComposerMenuPosition();
          return;
        }
        slashArgKind.value = null;
        slashArgQuery.value = "";
        slashOpen.value = true;
        slashQuery.value = slash.name;
        updateComposerMenuPosition();
        return;
      }
    }
    closeSlash();

    const atMatch = /(?:^|\s)@(\S*)$/.exec(before);
    if (atMatch) {
      mentionOpen.value = true;
      mentionQuery.value = atMatch[1];
      mentionTriggerStart.value = before.length - atMatch[1].length - 1;
      updateComposerMenuPosition();
    } else {
      closeMention();
    }
  }

  function onEditorClick() {
    rememberComposerCaret();
    detectTriggers();
  }

  function onInput() {
    syncEditorToModel();
    syncSlashWithEditor();
    autoResize();
    detectTriggers();
  }

  /** 剪切在部分浏览器里不跟 input 同步；等 DOM 更新后再对齐引用。 */
  function onComposerCut() {
    void nextTick(() => {
      syncEditorToModel();
      syncSlashWithEditor();
      autoResize();
    });
  }

  function onViewportChange() {
    if (isComposerMenuVisible()) updateComposerMenuPosition();
    autoResize();
  }

  function onGlobalPointerDown(event: PointerEvent) {
    if (!mentionOpen.value && !slashOpen.value && !mentionArgOpen.value) return;
    const target = event.target as Node | null;
    if (target && composerRef.value?.contains(target)) return;
    closeMention();
    closeSlash();
  }

  function onKeyup(event: KeyboardEvent) {
    rememberComposerCaret();
    if (mentionOpen.value || slashOpen.value) return;
    if (["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) detectTriggers();
  }

  function onMentionSelect(mention: ComposerMention) {
    const el = editorRef.value;
    if (!el) return;
    const before = textBeforeCaret(el);
    const atMatch = /(?:^|\s)@(\S*)$/.exec(before);
    if (atMatch) deletePlainBeforeCaret(el, atMatch[1].length + 1);
    if (!mentions.value.some((item) => item.id === mention.id)) {
      addMention(mention);
      insertNodeAtCaret(el, mountMentionChip(mention));
    }
    closeMention();
    syncEditorToModel();
    void nextTick(autoResize);
  }

  function setComposerPlain(text: string, keepChips = true) {
    const el = editorRef.value;
    if (!el) {
      inputModel.value = text;
      return;
    }
    const chips = keepChips
      ? Array.from(el.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`))
      : [];
    if (!keepChips) {
      el.querySelectorAll<HTMLElement>(`[${COMPOSER_CHIP_ATTR}]`).forEach(unmountChipHost);
    }
    el.innerHTML = "";
    for (const chip of chips) {
      el.appendChild(chip);
      el.appendChild(document.createTextNode(" "));
    }
    if (text) el.appendChild(document.createTextNode(text));
    placeCaretEnd(el);
    rememberComposerCaret();
    syncEditorToModel();
    void nextTick(autoResize);
  }

  function focusComposer(caret: "end" | "keep" = "end") {
    void nextTick(() => {
      const el = editorRef.value;
      if (!el) return;
      if (caret === "keep") restoreComposerCaret();
      else {
        el.focus();
        placeCaretEnd(el);
        rememberComposerCaret();
      }
      detectTriggers();
    });
  }

  /** Appends a staged line into the composer (continue rail / review suggestions). */
  function appendDraftText(value: string) {
    if (!value) return;
    const el = editorRef.value;
    if (el) {
      placeCaretEnd(el);
      const draft = readComposerPlainText(el).trimEnd();
      insertTextAtCaret(el, draft ? `\n${value}` : value);
      syncEditorToModel();
      scheduleAutoResize();
    } else {
      const draft = inputModel.value.trimEnd();
      inputModel.value = draft ? `${draft}\n${value}` : value;
      scheduleAutoResize();
    }
    focusComposer();
  }

  function onSlashSelect(cmd: SlashCommand) {
    if (slashArgKind.value === "model") {
      options.onSlashCommand({ ...cmd, name: "model", invocationArgs: [cmd.name] });
      setComposerPlain("", true);
      closeSlash();
      return;
    }
    if (slashArgKind.value === "plan") {
      if (
        options.readonly.value ||
        options.editingUser.value ||
        options.historyLoading.value ||
        options.reviewQuerying.value ||
        options.waitingForAssistantChoice.value ||
        !guardQueryingSubmit()
      ) {
        return;
      }
      const raw = cmd.name === "off" ? "/plan off" : "/plan";
      setSlashCommand({ name: "plan", args: cmd.name === "off" ? ["off"] : [], raw });
      setComposerPlain("", true);
      closeSlash();
      void dispatchSend();
      return;
    }
    const needsPicker = isArgPickerCommand(cmd.name) || commandNeedsArgs(cmd.args_schema);
    if (needsPicker) {
      setComposerPlain(`/${cmd.name} `, true);
      closeMention();
      focusComposer("end");
      return;
    }
    if (cmd.scope === "ui" || isImmediateUiCommand(cmd.name)) {
      options.onSlashCommand(cmd);
      setSlashCommand(null);
      setComposerPlain("", true);
      closeSlash();
      return;
    }
    setComposerPlain(`/${cmd.name} `, true);
    setSlashCommand({ name: cmd.name, args: [], raw: `/${cmd.name}` });
    closeSlash();
    focusComposer("end");
  }

  function onSlashMentionArg(mention: ComposerMention) {
    const kind = slashArgKind.value;
    if (kind === "skill" || kind === "agent") {
      setComposerPlain("", true);
      if (!mentions.value.some((item) => item.id === mention.id)) {
        addMention(mention);
        const el = editorRef.value;
        if (el) {
          placeCaretEnd(el);
          insertNodeAtCaret(el, mountMentionChip(mention));
          rememberComposerCaret();
          syncEditorToModel();
        }
      }
      closeSlash();
      focusComposer("keep");
    }
  }

  function isImeComposing(event: KeyboardEvent): boolean {
    return composerComposing.value || event.isComposing || event.keyCode === 229;
  }

  function onCompositionStart() {
    composerComposing.value = true;
  }

  function onCompositionEnd() {
    composerComposing.value = false;
  }

  function onComposerFieldClick(event: MouseEvent) {
    const target = event.target as HTMLElement | null;
    if (target?.closest(".inline-ref")) return;
    editorRef.value?.focus();
  }

  function onKeydown(event: KeyboardEvent) {
    if (
      (event.metaKey || event.ctrlKey) &&
      event.key.toLowerCase() === "z" &&
      !event.shiftKey &&
      draftEnhancement.undoState.value &&
      !isImeComposing(event)
    ) {
      event.preventDefault();
      draftEnhancement.undo();
      return;
    }
    if (
      (mentionOpen.value || mentionArgOpen.value) &&
      mentionPickerRef.value?.onKeydown(event)
    ) {
      return;
    }
    if (SLASH_COMMANDS_ENABLED && slashOpen.value && slashMenuRef.value?.onKeydown(event)) return;
    const el = editorRef.value;
    if (
      SLASH_COMMANDS_ENABLED &&
      event.key === "Tab" &&
      el &&
      parseSlashLine(textBeforeCaret(el))
    ) {
      event.preventDefault();
      return;
    }
    if (event.key === "Backspace" && el) {
      const chip = chipBeforeCaret(el);
      if (chip) {
        event.preventDefault();
        removeChipHost(chip);
        return;
      }
    }
    if (event.key === "Enter" && event.shiftKey) {
      event.preventDefault();
      if (el) {
        insertTextAtCaret(el, "\n");
        syncEditorToModel();
        autoResize();
      }
      return;
    }
    if (event.key === "Enter" && !event.shiftKey) {
      if (isImeComposing(event)) return;
      event.preventDefault();
      submit();
    }
  }

  function guardQueryingSubmit(): boolean {
    if (!options.querying.value) return true;
    if (!options.queueEnabled.value || options.cancelling.value) return false;
    if (options.queueFull.value) {
      options.onNotice("warning", t("chat.composer.queue.fullHint"));
      return false;
    }
    return true;
  }

  function submit() {
    if (
      options.editingUser.value ||
      options.historyLoading.value ||
      options.reviewQuerying.value ||
      options.waitingForAssistantChoice.value ||
      !canSend.value
    ) {
      return;
    }
    let parsed: SlashCommandInvocation | null = null;
    if (SLASH_COMMANDS_ENABLED) {
      parsed = parseSlashInvocation(inputModel.value);
      const uiCommand = parsed ? uiSlashCommand(parsed.name) : null;
      if (uiCommand) {
        if (options.querying.value && !options.queueEnabled.value) return;
        options.onSlashCommand(uiCommand);
        setSlashCommand(null);
        closeMention();
        closeSlash();
        return;
      }
    }
    if (!guardQueryingSubmit()) return;
    setSlashCommand(SLASH_COMMANDS_ENABLED ? parsed : null);
    void dispatchSend();
  }

  /** Send text, mentions, and uploaded workspace attachments. */
  async function dispatchSend(): Promise<void> {
    draftEnhancement.dismiss();
    if (workspaceFilesUploading.value) return;
    if (hasFailedWorkspaceFiles.value) {
      options.onNotice(
        "danger",
        workspaceFilesFirstError.value || t("chat.composer.attachment.uploadFailed"),
      );
      return;
    }
    pruneDetachedRefs();
    const attached = serializeAttachments();
    const quotes = [...fileQuotes.value];
    const hasMentionsNow = hasMentions.value;
    let wire = "";
    if (editorRef.value && (quotes.length || hasMentionsNow)) {
      wire = composeQuotedContentFromEditor(
        editorRef.value,
        (host) => chipQuotes.get(host),
        (host) => mentions.value.find((item) => item.id === host.dataset.chipId)?.label,
        (host, start, end) => {
          const mention = mentions.value.find((item) => item.id === host.dataset.chipId);
          if (mention) mention.range = { start, end };
        },
      );
    }
    if (
      quotes.length &&
      !wire.includes(":/workspace") &&
      !wire.includes(":/public") &&
      !wire.includes(`quote:${MESSAGE_QUOTE_PATH}`)
    ) {
      wire = composeQuotedContent(inputModel.value, quotes);
    }
    const context = serialize();
    for (const chem of chemAttachments.value) {
      if (!context.mentions.some((item) => item.id === chem.path)) {
        context.mentions.push({
          kind: "workspace_path",
          id: chem.path,
          label: chem.label,
        });
      }
    }
    options.onSend(
      context,
      attached,
      (quotes.length || hasMentionsNow) && wire ? wire : undefined,
    );
    emitWorkspaceCardCommit(chemAttachments.value.map((item) => item.path));
    clearComposerEditor();
    clearFileQuotes();
    clearContext();
    clearWorkspaceFiles({ cancelInFlight: false });
    clearChemAttachments();
    closeMention();
    closeSlash();
    inputModel.value = "";
    composerCaret = null;
    void nextTick(autoResize);
  }

  function resetForSessionSwitch() {
    clearComposerEditor();
    clearContext();
    clearFileQuotes();
    clearWorkspaceFiles({ cancelInFlight: true });
    clearChemAttachments();
    closeMention();
    closeSlash();
    if (inputModel.value) inputModel.value = "";
    scheduleAutoResize();
  }

  watch(options.modelValue, (value) => {
    const previous = inputModel.value;
    if (value === previous) return;
    inputModel.value = value;
    if (value === "" && previous !== "") {
      clearComposerEditor();
      clearContext();
      clearFileQuotes();
      closeMention();
      closeSlash();
    } else if (value) {
      writeComposerText(value);
    }
    scheduleAutoResize();
  });

  watch(inputModel, (value) => {
    options.onModelValue(value);
  });

  if (!options.readonly.value) {
    registerComposerInsert((text) => {
      insertPlainOrQuotes(text);
      focusComposer("keep");
    });
    registerComposerCardAttachment((payload) => {
      const status = upsertChemAttachment(payload);
      focusComposer("keep");
      void nextTick(autoResize);
      return status;
    });
  }

  onMounted(() => {
    window.addEventListener("resize", onViewportChange);
    window.addEventListener("scroll", onWindowScroll, true);
    window.addEventListener("pointerdown", onGlobalPointerDown);

    const el = editorRef.value;
    const parsed = parseFileQuoteFences(inputModel.value);
    if (parsed.quotes.length) {
      inputModel.value = parsed.rest;
      for (const quote of parsed.quotes) insertFileQuoteAtCaret(quote);
      if (parsed.rest && el) insertTextAtCaret(el, parsed.rest);
    } else if (el && parsed.rest) {
      el.textContent = parsed.rest;
      placeCaretEnd(el);
    }
    void nextTick(autoResize);
  });

  onUnmounted(() => {
    draftObserver?.disconnect();
    window.removeEventListener("resize", onViewportChange);
    window.removeEventListener("scroll", onWindowScroll, true);
    window.removeEventListener("pointerdown", onGlobalPointerDown);
    clearComposerEditor();
    clearWorkspaceFiles({ cancelInFlight: true });
    clearChemAttachments();
  });

  return {
    SLASH_COMMANDS_ENABLED,
    workspaceFiles,
    hasWorkspaceFiles,
    chemAttachments,
    hasChemAttachments,
    dropActive,
    mentionOpen,
    mentionQuery,
    mentionArgOpen,
    mentionArgKind,
    slashOpen,
    slashQuery,
    slashArgQuery,
    slashArgItems,
    composerMenuPosition,
    composerComposing,
    editorEmpty,
    composerPlaceholder,
    canSend,
    canEnhanceDraft,
    draftEnhancement,
    removeChemAttachment,
    onChemAttachmentClick,
    openAttachmentPicker,
    onWorkspaceFileChipClick,
    onRemoveWorkspaceFile,
    onAttachmentStripWheel,
    onAttachmentPick,
    onComposerPaste,
    onComposerDragOver,
    onComposerDragLeave,
    onComposerDrop,
    onCompositionStart,
    onCompositionEnd,
    onKeydown,
    onInput,
    onEditorClick,
    onKeyup,
    rememberComposerCaret,
    onComposerCut,
    onComposerFieldClick,
    onMentionSelect,
    onSlashSelect,
    onSlashMentionArg,
    closeMention,
    closeSlash,
    submit,
    appendDraftText,
    resetForSessionSwitch,
  };
}
