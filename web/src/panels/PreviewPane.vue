<template>
  <section class="preview-pane" :class="{ 'preview-pane-fill': isFillView }">
    <div v-if="!hideHead" class="pane-head">
      <span class="pane-title" :title="headerTitle">{{ headerTitle }}</span>
      <div class="pane-head-spacer" />
      <PreviewToolbarActions
        :path="previewPath"
        :content="displayContent"
        :filename="headerTitle"
        :project-id="source ? null : projectId"
        :session-id="source ? null : sessionId"
        :in-session="effectiveInSession"
        :show-export="!source"
        button-class="pane-tool"
        :downloading="downloading"
        @download="downloadFile"
      />
      <button
        type="button"
        class="pane-tool"
        :title="t('chat.tabs.closePreview')"
        :aria-label="t('chat.tabs.closePreview')"
        @click="emit('close')"
      >
        <AtlasIcon name="i-x" size="sm" />
      </button>
    </div>
    <component
      :is="banner.component"
      v-for="banner in matchingBanners"
      :key="banner.id"
      :path="previewPath!"
      :project-id="projectId"
      :session-id="sessionId"
    />
    <div v-if="activeTruncation" class="preview-truncation" role="status">
      <span class="preview-truncation-text">
        {{
          t("preview.truncated", {
            total: formatBytes(activeTruncation.totalBytes),
            shown: formatBytes(activeTruncation.shownBytes),
          })
        }}
      </span>
      <span v-if="fullError" class="preview-truncation-error">{{ fullError }}</span>
      <button
        v-if="!usesHeadTextPreview(kind)"
        type="button"
        class="preview-truncation-btn"
        :disabled="fullLoading"
        @click="loadFullText"
      >
        {{
          fullLoading
            ? t("preview.loadingFull")
            : t("preview.loadFull", { size: formatBytes(activeTruncation.totalBytes) })
        }}
      </button>
      <button
        type="button"
        class="preview-truncation-btn"
        :disabled="downloading"
        @click="downloadFile"
      >
        {{ t("common.download") }}
      </button>
    </div>
    <main ref="quoteRoot" class="preview-body" :class="{ 'preview-body-fill': isFillView }">
      <PreviewLoading v-if="showTextLoading" />
      <p v-else-if="showTextError" class="error">{{ error }}</p>
      <div v-else-if="!previewPath" class="preview-unsupported">
        <div class="preview-unsupported-icon" aria-hidden="true">
          <AtlasIcon name="i-doc" size="lg" />
        </div>
        <h3>{{ t("preview.pickFile") }}</h3>
      </div>
      <div
        v-else-if="kind === 'unsupported_office' || kind === 'binary'"
        class="preview-unsupported"
      >
        <div class="preview-unsupported-icon" aria-hidden="true">
          <AtlasIcon :name="kind === 'binary' ? 'i-archive' : 'i-doc'" size="lg" />
        </div>
        <h3>{{ t("preview.unsupported") }}</h3>
        <p v-if="kind === 'unsupported_office'">{{ t("preview.unsupportedOffice") }}</p>
        <p v-else>{{ t("preview.unsupportedBinary") }}</p>
      </div>
      <div v-else-if="kind === 'image'" class="image-preview">
        <p v-if="binaryError" class="error">{{ binaryError }}</p>
        <template v-else>
          <img
            v-if="binaryUrl"
            :src="binaryUrl"
            :alt="previewPath || ''"
            @load="imageReady = true"
            @error="onImageError"
          />
          <PreviewLoading
            v-if="binaryLoading || (binaryUrl && !imageReady)"
            class="preview-pending"
          />
        </template>
      </div>
      <div v-else-if="kind === 'html' || kind === 'svg'" class="viewer-slot html-viewer-slot">
        <PreviewLoading v-if="htmlLoading" />
        <p v-else-if="htmlError" class="error">{{ htmlError }}</p>
        <iframe
          v-else-if="kind === 'html'"
          ref="htmlFrameRef"
          class="html-preview"
          sandbox="allow-scripts"
          referrerpolicy="no-referrer"
          allow=""
          :srcdoc="safeHtml"
          :title="t('preview.htmlTitle')"
        />
        <iframe
          v-else
          class="html-preview"
          sandbox=""
          :srcdoc="safeHtml"
          :title="t('preview.htmlTitle')"
        />
      </div>
      <div v-else-if="extensionPreview" class="viewer-slot">
        <component
          :is="extensionPreview.component"
          :path="previewPath"
          :kind="kind"
          :content="displayContent"
          :binary-url="binaryUrl"
          :binary-data="binaryData"
          :binary-loading="binaryLoading"
          :binary-error="binaryError"
          :project-id="projectId"
          :session-id="sessionId"
          :active="active"
          :source="source"
          :header-title="headerTitle"
          :mint-raw-url="mintPreviewRawUrl"
        />
      </div>
      <div v-else-if="kind === 'pdf'" class="viewer-slot">
        <p v-if="binaryError" class="error">{{ binaryError }}</p>
        <PdfPreview v-else :source="binaryUrl || null" :busy="binaryLoading" />
      </div>
      <div v-else-if="kind === 'docx'" class="viewer-slot">
        <p v-if="binaryError" class="error">{{ binaryError }}</p>
        <DocxPreview v-else :data="binaryData" :busy="binaryLoading" />
      </div>
      <div v-else-if="kind === 'excel'" class="viewer-slot">
        <p v-if="binaryError" class="error">{{ binaryError }}</p>
        <ExcelPreview v-else :src="binaryUrl || null" :busy="binaryLoading" />
      </div>
      <div v-else-if="kind === 'csv'" class="viewer-slot">
        <CsvPreview :path="previewPath" :content="displayContent" />
      </div>
      <div v-else-if="kind === 'pptx'" class="viewer-slot">
        <p v-if="binaryError" class="error">{{ binaryError }}</p>
        <PptxPreview v-else :src="binaryData" :busy="binaryLoading" />
      </div>
      <div v-else-if="kind === 'video' || kind === 'audio'" class="viewer-slot">
        <PreviewLoading v-if="binaryLoading" />
        <p v-else-if="binaryError" class="error">{{ binaryError }}</p>
        <MediaPreview v-else-if="binaryUrl" :kind="kind" :src="binaryUrl" />
      </div>
      <MarkdownMessage
        v-else-if="kind === 'markdown' && displayContent.length <= TEXT_FULL_MAX_BYTES"
        exportable
        :interactive="false"
        :content="displayContent"
        :project-id="source ? null : projectId"
        :session-id="source ? null : sessionId"
        :base-path="previewPath"
        :image-source="source"
      />
      <CodePreview
        v-else
        :path="previewPath"
        :content="displayContent"
      />
    </main>
    <SelectionQuoteBar
      v-if="quoteBar"
      :top="quoteBar.top"
      :left="quoteBar.left"
      @quote="commitQuote"
    />
    <SvgLightbox
      v-model:open="imageLightboxOpen"
      :title="imageLightboxTitle"
      :svg-html="imageLightboxSvg"
      :image-src="imageLightboxSrc"
      :download-name="imageLightboxName"
      :aria-label="t('preview.zoomAria')"
    />
  </section>
</template>

<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, onMounted, ref, watch, type Component } from "vue";
import { apiFetch } from "@/api/client";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import MarkdownMessage from "@/components/MarkdownMessage.vue";
import SvgLightbox from "@/components/SvgLightbox.vue";
import SelectionQuoteBar from "@/components/SelectionQuoteBar.vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import PreviewToolbarActions from "@/components/preview/PreviewToolbarActions.vue";
import { getMatchingPreviewBanners, getPreviewContribution } from "@/extensions/registry";
import { iframeQuoteBarState, useSelectionQuote } from "@/composables/useSelectionQuote";
import type { QuoteSource } from "@/lib/selectionQuote";
import { t } from "@/i18n";
import { sanitizeChatSvg } from "@/lib/chatUiSvg";
import {
  inlineWorkspaceImages,
  inlineWorkspaceStylesheets,
  mimeForWorkspaceImage,
  parsePreviewImageMessage,
  parsePreviewQuoteMessage,
  prepareIsolatedHtmlPreview,
  previewImageDownloadName,
  wrapSvgForHtmlPreview,
} from "@/lib/htmlPreview";
import {
  extensionFromPath,
  isQuotablePreviewKind,
  previewKindFromPath,
  usesDirectRawUrl,
  usesHeadTextPreview,
  usesRawBinary,
} from "@/lib/previewKind";
import type { PreviewFileSource } from "@/lib/previewTabs";
import { formatBytes } from "@/lib/formatNumber";
import { mintRawUrlPost, triggerBrowserDownload } from "@/lib/workspaceRawUrl";
import {
  TEXT_FULL_MAX_BYTES,
  fetchWorkspaceText,
  rawFileUrl as workspaceRawFileUrl,
} from "@/lib/workspaceText";
import type { TextTruncation } from "@/lib/workspaceText";
import { useAuthStore } from "@/stores/auth";

function lazyPreview(loader: () => Promise<{ default: Component }>) {
  return defineAsyncComponent({
    loader,
    delay: 0,
    loadingComponent: PreviewLoading,
  });
}

const PdfPreview = lazyPreview(() => import("@/components/preview/PdfPreview.vue"));
const DocxPreview = lazyPreview(() => import("@/components/preview/DocxPreview.vue"));
const ExcelPreview = lazyPreview(() => import("@/components/preview/ExcelPreview.vue"));
const CsvPreview = lazyPreview(() => import("@/components/preview/CsvPreview.vue"));
const PptxPreview = lazyPreview(() => import("@/components/preview/PptxPreview.vue"));
const MediaPreview = lazyPreview(() => import("@/components/preview/MediaPreview.vue"));
const CodePreview = lazyPreview(() => import("@/components/preview/CodePreview.vue"));

const props = withDefaults(
  defineProps<{
    previewPath: string | null;
    previewContent: string;
    loading: boolean;
    error: string;
    projectId?: string | null;
    sessionId?: string | null;
    active?: boolean;
    hideHead?: boolean;
    source?: PreviewFileSource | null;
    /** False on standalone FilesView or read-only snapshots where session workbench actions do not exist. */
    inSession?: boolean;
    /** Text kinds: set when only the leading bytes of a large file were loaded. */
    truncation?: TextTruncation | null;
  }>(),
  { active: true, hideHead: false, source: null, inSession: true, truncation: null },
);

const emit = defineEmits<{
  "open-artifact": [path: string];
  close: [];
}>();

const auth = useAuthStore();
const binaryUrl = ref("");
const binaryData = ref<ArrayBuffer | null>(null);
const binaryLoading = ref(false);
const imageReady = ref(false);
const binaryError = ref("");
const htmlSource = ref("");
const htmlLoading = ref(false);
const htmlError = ref("");
const downloading = ref(false);
let binaryRequestSeq = 0;
let htmlRequestSeq = 0;

const headerTitle = computed(() => {
  const path = props.previewPath;
  if (!path) return t("preview.title");
  const parts = path.split("/").filter(Boolean);
  return parts[parts.length - 1] || t("preview.title");
});

const extension = computed(() => extensionFromPath(props.previewPath));
const kind = computed(() => previewKindFromPath(props.previewPath));
const extensionPreview = computed(() => getPreviewContribution(kind.value));
const effectiveInSession = computed(() => Boolean(props.inSession) && !props.source);
const matchingBanners = computed(() =>
  props.previewPath
    ? getMatchingPreviewBanners(props.previewPath, extension.value, effectiveInSession.value)
    : [],
);
const quoteRoot = ref<HTMLElement | null>(null);
const htmlFrameRef = ref<HTMLIFrameElement | null>(null);
const imageLightboxOpen = ref(false);
const imageLightboxSrc = ref("");
const imageLightboxSvg = ref("");
const imageLightboxTitle = ref("");
const imageLightboxName = ref("image.png");

function resolveFileQuoteSource(el: Element): QuoteSource | null {
  if (!isQuotablePreviewKind(kind.value)) return null;
  if (!props.previewPath || props.loading || props.error) return null;
  if (binaryLoading.value || binaryError.value) return null;
  if (el.closest(".muted, .error, .preview-unsupported, .viewer-loading, .skeleton-loader")) return null;
  return { kind: "file", path: props.previewPath };
}

const { quoteBar, commitQuote, dismissQuote, applyExternalQuote } = useSelectionQuote({
  root: quoteRoot,
  resolve: resolveFileQuoteSource,
});

function onPreviewQuoteMessage(event: MessageEvent) {
  const frame = htmlFrameRef.value;
  if (!frame || event.source !== frame.contentWindow) return;
  const image = parsePreviewImageMessage(event.data);
  if (image) {
    if (kind.value !== "html" || htmlLoading.value || htmlError.value) return;
    if (image.kind === "image") {
      imageLightboxSrc.value = image.src;
      imageLightboxSvg.value = "";
      imageLightboxName.value = previewImageDownloadName(image.alt, image.src);
    } else {
      imageLightboxSrc.value = "";
      imageLightboxSvg.value = sanitizeChatSvg(image.svg);
      imageLightboxName.value = previewImageDownloadName(image.alt, "data:image/svg+xml");
    }
    imageLightboxTitle.value = image.alt || t("preview.imageTitle");
    imageLightboxOpen.value = true;
    return;
  }
  const parsed = parsePreviewQuoteMessage(event.data);
  if (!parsed) return;
  if (
    parsed === "clear" ||
    kind.value !== "html" ||
    htmlLoading.value ||
    htmlError.value ||
    !props.previewPath
  ) {
    dismissQuote();
    return;
  }
  applyExternalQuote(
    iframeQuoteBarState(parsed.text, parsed.rect, frame.getBoundingClientRect(), {
      kind: "file",
      path: props.previewPath,
    }),
  );
}

onMounted(() => {
  window.addEventListener("message", onPreviewQuoteMessage);
});
const isBinaryKind = computed(() => usesRawBinary(kind.value));
const isFillView = computed(
  () =>
    Boolean(props.previewPath) &&
    (kind.value === "html" ||
      kind.value === "svg" ||
      kind.value === "image" ||
      Boolean(extensionPreview.value?.fillView) ||
      kind.value === "pdf" ||
      kind.value === "docx" ||
      kind.value === "excel" ||
      kind.value === "csv" ||
      kind.value === "pptx" ||
      kind.value === "video" ||
      kind.value === "audio"),
);

const isHtmlKind = computed(() => kind.value === "html" || kind.value === "svg");
const showTextLoading = computed(
  () => !isBinaryKind.value && !isHtmlKind.value && props.loading,
);
const showTextError = computed(
  () => !isBinaryKind.value && !isHtmlKind.value && Boolean(props.error),
);

const safeHtml = computed(() =>
  kind.value === "svg"
    ? wrapSvgForHtmlPreview(htmlSource.value)
    : prepareIsolatedHtmlPreview(htmlSource.value),
);

function rawFileUrl(path = props.previewPath || ""): string {
  return workspaceRawFileUrl(path, { projectId: props.projectId, sessionId: props.sessionId });
}

/** "Load full" result for a truncated text file; dropped whenever the parent content changes. */
const fullText = ref<string | null>(null);
const fullLoading = ref(false);
const fullError = ref("");
let fullRequestSeq = 0;

const displayContent = computed(() => fullText.value ?? props.previewContent);
const activeTruncation = computed(() =>
  fullText.value === null && !props.loading && !props.error ? props.truncation : null,
);

watch(
  () => [props.previewPath, props.previewContent] as const,
  () => {
    fullRequestSeq += 1;
    fullText.value = null;
    fullLoading.value = false;
    fullError.value = "";
  },
);

async function loadFullText() {
  const path = props.previewPath;
  if (!path || props.source || !auth.authSessionId || fullLoading.value) return;
  const seq = ++fullRequestSeq;
  fullLoading.value = true;
  fullError.value = "";
  try {
    const result = await fetchWorkspaceText({
      path,
      scope: { projectId: props.projectId, sessionId: props.sessionId },
      authToken: auth.authSessionId,
      mode: "full",
    });
    if (seq !== fullRequestSeq) return;
    fullText.value = result.text;
  } catch {
    if (seq !== fullRequestSeq) return;
    fullError.value = t("preview.loadFailed");
  } finally {
    if (seq === fullRequestSeq) fullLoading.value = false;
  }
}

/** 自带 source（如公开快照）时不依赖登录态，否则需要会话才能读工作区。 */
const canRead = computed(() => Boolean(props.source || auth.authSessionId));

async function mintPreviewRawUrl(path: string, download = false): Promise<string> {
  try {
    if (props.source) return await props.source.url(path);
    const authToken = auth.authSessionId;
    if (!authToken) throw new Error("unauthenticated");
    return await mintRawUrlPost({
      path,
      authToken,
      csrfToken: auth.csrfToken,
      projectId: props.projectId,
      sessionId: props.sessionId,
      download,
    });
  } catch {
    throw new Error(t("preview.loadFailed"));
  }
}

const MAX_INLINE_IMAGE_BYTES = 20 * 1024 * 1024;

async function fetchSourceText(path: string): Promise<string> {
  if (props.source) return props.source.text(path);
  const res = await apiFetch(rawFileUrl(path), {
    auth: false,
    headers: { Authorization: `Bearer ${auth.authSessionId}` },
  });
  if (!res.ok) {
    throw new Error(
      t("common.error.withStatus", { message: t("common.error.load"), status: res.status }),
    );
  }
  return res.text();
}

function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error ?? new Error("read failed"));
    reader.readAsDataURL(blob);
  });
}

async function fetchWorkspaceDataUrl(path: string): Promise<string> {
  const res = props.source
    ? await apiFetch(await props.source.url(path), { auth: false })
    : await apiFetch(rawFileUrl(path), {
        auth: false,
        headers: { Authorization: `Bearer ${auth.authSessionId}` },
      });
  if (!res.ok) {
    throw new Error(
      t("common.error.withStatus", { message: t("common.error.load"), status: res.status }),
    );
  }
  const raw = await res.blob();
  if (raw.size > MAX_INLINE_IMAGE_BYTES) {
    throw new Error("image too large to inline");
  }
  const mime = mimeForWorkspaceImage(path, raw.type);
  const blob = raw.type === mime ? raw : new Blob([raw], { type: mime });
  return blobToDataUrl(blob);
}

function clearHtml() {
  htmlSource.value = "";
  htmlError.value = "";
  htmlLoading.value = false;
}

async function loadHtmlFile() {
  const seq = ++htmlRequestSeq;
  clearHtml();
  if (!props.previewPath || !isHtmlKind.value || !canRead.value) return;
  htmlLoading.value = true;
  try {
    const rawHtml = await fetchSourceText(props.previewPath);
    if (seq !== htmlRequestSeq) return;
    const withCss = await inlineWorkspaceStylesheets(
      rawHtml,
      props.previewPath,
      fetchSourceText,
    );
    if (seq !== htmlRequestSeq) return;
    const withImages = await inlineWorkspaceImages(
      withCss,
      props.previewPath,
      fetchWorkspaceDataUrl,
    );
    if (seq !== htmlRequestSeq) return;
    htmlSource.value = withImages;
  } catch (exc) {
    if (seq !== htmlRequestSeq) return;
    htmlError.value = exc instanceof Error ? exc.message : t("preview.htmlFailed");
  } finally {
    if (seq === htmlRequestSeq) htmlLoading.value = false;
  }
}

async function downloadFile() {
  const path = props.previewPath;
  if (!path || !canRead.value || downloading.value) return;
  downloading.value = true;
  try {
    const url = await mintPreviewRawUrl(path, true);
    triggerBrowserDownload(url, headerTitle.value || "download");
  } catch {
    // keep silent; button state reflects attempt
  } finally {
    downloading.value = false;
  }
}

function revokeBinaryUrl() {
  // Streamable media uses signed http(s) URLs; only blob: ObjectURLs need revoke.
  // A custom source keeps its own URLs alive across tab switches.
  if (!props.source && binaryUrl.value.startsWith("blob:")) URL.revokeObjectURL(binaryUrl.value);
  binaryUrl.value = "";
}

function clearBinary() {
  revokeBinaryUrl();
  binaryData.value = null;
  binaryError.value = "";
  binaryLoading.value = false;
  imageReady.value = false;
}

function onImageError() {
  if (!binaryUrl.value) return;
  imageReady.value = false;
  binaryError.value = t("preview.loadFailed");
}

async function loadBinaryFile() {
  const seq = ++binaryRequestSeq;
  clearBinary();
  if (!props.previewPath || !isBinaryKind.value || !canRead.value) return;

  binaryLoading.value = true;
  try {
    const k = kind.value;
    // Most binary kinds: signed URL as viewer src (Range / progressive where supported).
    if (usesDirectRawUrl(k)) {
      const url = await mintPreviewRawUrl(props.previewPath);
      if (seq !== binaryRequestSeq) return;
      binaryUrl.value = url;
      return;
    }

    // docx / pptx parsers need the whole file as one ArrayBuffer, fetched once per open.
    const url = await mintPreviewRawUrl(props.previewPath);
    if (seq !== binaryRequestSeq) return;
    const res = await apiFetch(url, { auth: false });
    if (seq !== binaryRequestSeq) return;
    if (!res.ok) {
      throw new Error(
        t("common.error.withStatus", { message: t("preview.loadFailed"), status: res.status }),
      );
    }
    binaryData.value = await res.arrayBuffer();
  } catch (exc) {
    if (seq !== binaryRequestSeq) return;
    binaryError.value = exc instanceof Error ? exc.message : t("preview.loadFailed");
  } finally {
    if (seq === binaryRequestSeq) binaryLoading.value = false;
  }
}

watch(
  () =>
    [
      props.previewPath,
      kind.value,
      props.projectId,
      props.sessionId,
      props.source,
      auth.authSessionId,
    ] as const,
  () => {
    if (isHtmlKind.value) {
      clearBinary();
      void loadHtmlFile();
      return;
    }
    clearHtml();
    if (!isBinaryKind.value) {
      clearBinary();
      return;
    }
    void loadBinaryFile();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  window.removeEventListener("message", onPreviewQuoteMessage);
  binaryRequestSeq += 1;
  htmlRequestSeq += 1;
  clearBinary();
  clearHtml();
});
</script>

<style scoped>
.preview-pane {
  min-width: 0;
  min-height: 0;
  height: 100%;
  display: flex;
  flex-direction: column;
  background: var(--bg);
}
.preview-pane-fill {
  overflow: hidden;
  min-width: 0;
}
.pane-head {
  height: var(--pane-head-h);
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 10px 0 14px;
  font-size: 12.5px;
  font-weight: 650;
  letter-spacing: 0.02em;
  color: var(--ink-2);
  background: var(--bg);
}
.pane-title {
  min-width: 0;
  max-width: min(48vw, 420px);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pane-head-spacer {
  flex: 1;
  min-width: 8px;
}
.pane-head :deep(.pane-tool) {
  flex: none;
  width: 28px;
  height: 28px;
  padding: 0;
  display: grid;
  place-items: center;
  border: 0;
  border-radius: 999px;
  background: transparent;
  color: var(--muted);
  cursor: pointer;
}
.pane-head :deep(.pane-tool:hover:not(:disabled)) {
  background: var(--surface-2);
  color: var(--ink);
}
.pane-head :deep(.pane-tool:disabled) {
  opacity: 0.35;
  cursor: default;
}
.html-viewer-slot {
  position: relative;
}
.preview-truncation {
  flex: none;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding: 6px 14px;
  border-bottom: 1px solid var(--line);
  background: var(--surface-2);
  color: var(--muted);
  font-size: 12px;
}
.preview-truncation-text {
  flex: 1;
  min-width: 0;
}
.preview-truncation-error {
  color: var(--err, #cf4034);
}
.preview-truncation-btn {
  flex: none;
  height: 24px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: var(--r-sm, 6px);
  background: var(--bg);
  color: var(--ink);
  font-size: 12px;
  cursor: pointer;
}
.preview-truncation-btn:hover:not(:disabled) {
  background: var(--surface-2);
}
.preview-truncation-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.preview-body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 22px;
  display: flex;
  flex-direction: column;
}
.preview-body-fill {
  padding: 0;
  min-width: 0;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.html-preview {
  flex: 1;
  width: 100%;
  min-height: 0;
  border: 0;
  border-radius: 0;
  margin: 0;
  padding: 0;
  background: #fff;
  display: block;
}
.viewer-slot {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  position: relative;
}
.image-preview {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  width: 100%;
  height: 100%;
  box-sizing: border-box;
  padding: 16px;
  display: grid;
  grid-template: minmax(0, 1fr) / minmax(0, 1fr);
  place-items: center;
  overflow: hidden;
}
.preview-pending {
  position: absolute;
  inset: 0;
  z-index: 1;
}
.image-preview img {
  display: block;
  min-width: 0;
  min-height: 0;
  max-width: 100%;
  max-height: 100%;
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: var(--atlas-radius-md);
  border: 1px solid var(--atlas-border);
}
.preview-unsupported {
  flex: 1;
  min-height: 12rem;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  text-align: center;
  margin: auto;
  padding: 2rem 1.25rem;
  max-width: 22rem;
  color: var(--muted, var(--atlas-fg-subtle));
}
.preview-unsupported-icon {
  width: 48px;
  height: 48px;
  margin: 0 auto 14px;
  border-radius: 12px;
  display: grid;
  place-items: center;
  color: var(--ink-2, #3a3d44);
  background: var(--surface-2, #f4f5f7);
  border: 1px solid var(--line, #ebecf0);
}
.preview-unsupported h3 {
  margin: 0 0 8px;
  font-size: 15px;
  font-weight: 600;
  color: var(--ink, var(--atlas-fg));
}
.preview-unsupported p {
  margin: 0;
  font-size: 13px;
  line-height: 1.55;
}
.muted {
  color: var(--atlas-fg-subtle);
}
.error {
  color: var(--atlas-danger);
}
</style>
