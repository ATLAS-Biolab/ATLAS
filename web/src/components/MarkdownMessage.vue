<template>
  <!-- Multi-root (markdown + lightbox teleport): inherit attrs onto the content node. -->
  <div
    ref="root"
    class="markdown-body md-zoom-images"
    :class="{ 'md-static': !interactive }"
    v-bind="attrs"
    :data-atlas-md-preview="exportable || undefined"
    @click="onMarkdownClick"
    @keydown="onMarkdownKeydown"
    @load.capture="onMarkdownMediaLoad"
    @error.capture="onMarkdownMediaError"
  />
  <SvgLightbox
    v-model:open="lightboxOpen"
    :title="lightboxTitle"
    :svg-html="lightboxSvg"
    :image-src="lightboxImageSrc"
    :download-name="lightboxDownloadName"
    download-format="png"
    :aria-label="t('preview.chartLightboxAria')"
    allow-html-labels
  />
</template>

<script setup lang="ts">
import { getActivePinia } from "pinia";
import { getCurrentInstance, nextTick, onBeforeUnmount, onMounted, ref, useAttrs, watch } from "vue";
import SvgLightbox from "@/components/SvgLightbox.vue";
import {
  enhanceMermaidFrames,
  mermaidSvgFromTarget,
} from "@/composables/enhanceMermaidFrames";
import {
  clearWorkspaceImagePlaceholder,
  hydrateWorkspaceImages,
  recordLoadedWorkspaceImage,
  revokeObjectUrls,
  workspaceImageScopeKey,
  type WorkspaceImageScope,
} from "@/composables/hydrateWorkspaceImages";
import { patchMarkdownDom } from "@/composables/patchMarkdownDom";
import { renderMarkdown, renderMermaidIn } from "@/composables/useMarkdownRender";
import { resolvedTheme } from "@/composables/useThemePreferences";
import { t } from "@/i18n";
import { downloadSvgAsPng } from "@/lib/downloadSvg";
import type { PreviewFileSource } from "@/lib/previewTabs";
import { useAuthStore } from "@/stores/auth";
import { copyTextToClipboard } from "@/utils/clipboard";
import "katex/dist/katex.min.css";
import "@/styles/markdown.css";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    content: string;
    /** Mark this render as the file-preview export source. */
    exportable?: boolean;
    /**
     * Chat (default): clickable file chips + external links.
     * Preview pane: set false — paths/links render as plain text only.
     */
    interactive?: boolean;
    /** Preview pane scope: hydrate `/workspace` images via authenticated raw API. */
    projectId?: string | null;
    sessionId?: string | null;
    /** Preview markdown path — resolves relative image srcs. */
    basePath?: string | null;
    /** Scoped external image source (e.g. snapshot); never falls back to viewer's raw API. */
    imageSource?: PreviewFileSource | null;
    /** 允许单斜杠站内路由渲染为可点击的 `a.md-app-link`（默认 false，保留 ASST-22 限制）。 */
    allowAppLinks?: boolean;
  }>(),
  { exportable: false, interactive: true, allowAppLinks: false },
);

const attrs = useAttrs();
// Unit tests mount without a router; read it off the app instead of inject().
const instance = getCurrentInstance();

/** Lazy — unit tests mount MarkdownMessage without Pinia (e.g. ChatUiBlock). */
function readAuthToken(): string | null {
  if (!getActivePinia()) return null;
  return useAuthStore().authSessionId;
}

const emit = defineEmits<{
  "open-file": [payload: { path: string; line?: number; isDir?: boolean }];
}>();

const root = ref<HTMLElement | null>(null);
const lightboxOpen = ref(false);
const lightboxSvg = ref("");
const lightboxImageSrc = ref("");
const lightboxTitle = ref("Mermaid");
const lightboxDownloadName = ref("diagram.png");
let mermaidTimer: number | undefined;
let htmlRaf: number | null = null;
let htmlTimer: number | undefined;
let hasRenderedOnce = false;
let pendingHtmlUpdate = false;
let lastRenderAt = 0;
let lastScopeKey = "";
let lastTheme = "";
let imageAbort: AbortController | null = null;
let imageObjectUrls: string[] = [];
const STREAM_RENDER_INTERVAL_MS = 32;

function openMermaidLightbox(svgHtml: string, index: string) {
  lightboxImageSrc.value = "";
  lightboxSvg.value = svgHtml;
  lightboxTitle.value = t("preview.mermaidTitle", { n: index });
  lightboxDownloadName.value = `mermaid-diagram-${index}.png`;
  lightboxOpen.value = true;
}

function isZoomablePreviewImage(img: HTMLImageElement): boolean {
  if (img.classList.contains("md-img-missing")) return false;
  const src = img.currentSrc || img.src || "";
  if (!src || src.startsWith("javascript:")) return false;
  if (img.naturalWidth > 0 && img.naturalWidth < 48 && img.naturalHeight < 48) return false;
  return true;
}

function imageDownloadName(alt: string, src: string): string {
  const cleaned = alt.trim().replace(/[\\/:*?"<>|]+/g, "").replace(/\s+/g, " ").slice(0, 48);
  const base = cleaned || "image";
  if (/\.(png|jpe?g|gif|webp|svg)$/i.test(base)) return base;
  const mime = /^data:image\/([a-z0-9.+-]+)/i.exec(src)?.[1]?.toLowerCase() || "";
  const ext = mime === "jpeg" ? "jpg" : mime === "svg+xml" ? "svg" : mime || "png";
  const safeExt = /^(png|jpg|gif|webp|svg|bmp)$/.test(ext) ? ext : "png";
  return `${base}.${safeExt}`;
}

function openImageLightbox(img: HTMLImageElement) {
  const src = img.currentSrc || img.src;
  const alt = img.alt?.trim() || "";
  lightboxSvg.value = "";
  lightboxImageSrc.value = src;
  lightboxTitle.value = alt || t("preview.imageTitle");
  lightboxDownloadName.value = imageDownloadName(alt, src);
  lightboxOpen.value = true;
}

function handleMermaidAction(target: HTMLElement, action: "zoom" | "download"): boolean {
  const hit = mermaidSvgFromTarget(target);
  if (!hit) return false;
  if (action === "download") {
    void downloadSvgAsPng(hit.svg, `mermaid-diagram-${hit.index}.png`);
    return true;
  }
  openMermaidLightbox(hit.svgHtml, hit.index);
  return true;
}

async function paintMermaid() {
  await nextTick();
  if (!root.value) return;
  try {
    await renderMermaidIn(root.value);
  } catch {
    return;
  }
  if (!root.value) return;
  enhanceMermaidFrames(root.value);
}

function scheduleMermaid() {
  if (mermaidTimer !== undefined) {
    window.clearTimeout(mermaidTimer);
  }
  mermaidTimer = window.setTimeout(() => {
    mermaidTimer = undefined;
    void paintMermaid();
  }, 320);
}

function clearHydratedImages() {
  imageAbort?.abort();
  imageAbort = null;
  revokeObjectUrls(imageObjectUrls);
  imageObjectUrls = [];
}

const IMAGE_SOURCE_IDS = new WeakMap<object, number>();
let nextImageSourceId = 1;

function imageSourceKey(source: PreviewFileSource): string {
  let id = IMAGE_SOURCE_IDS.get(source);
  if (id === undefined) {
    id = nextImageSourceId++;
    IMAGE_SOURCE_IDS.set(source, id);
  }
  return `image-source:${id}`;
}

function currentImageScope(): WorkspaceImageScope {
  if (props.imageSource) {
    const source = props.imageSource;
    return {
      authToken: null,
      projectId: null,
      sessionId: null,
      basePath: props.basePath,
      resolveUrl: (path) => source.url(path),
      sourceKey: imageSourceKey(source),
    };
  }
  return {
    authToken: readAuthToken(),
    projectId: props.projectId,
    sessionId: props.sessionId,
    basePath: props.basePath,
  };
}

function canHydrateWorkspaceImages(): boolean {
  if (props.imageSource) return true;
  return Boolean(props.exportable || props.projectId || props.sessionId);
}

async function paintWorkspaceImages(resetScope: boolean) {
  // Preview always hydrates. Chat hydrates when a workspace scope is passed in.
  if (!canHydrateWorkspaceImages()) return;
  if (!root.value) return;
  if (resetScope) {
    clearHydratedImages();
  }
  const scope = currentImageScope();
  const scopeKey = workspaceImageScopeKey(scope);
  const hasPending = Array.from(
    root.value.querySelectorAll<HTMLImageElement>("img[data-atlas-workspace-src]"),
  ).some(
    (img) =>
      !img.getAttribute("src") &&
      img.dataset.atlasHydratingScope !== scopeKey &&
      img.dataset.atlasFailedScope !== scopeKey,
  );
  if (!hasPending && !resetScope) return;

  if (!imageAbort || imageAbort.signal.aborted) {
    imageAbort = new AbortController();
  }
  const controller = imageAbort;
  const urls = await hydrateWorkspaceImages(root.value, scope, {
    signal: controller.signal,
  });
  if (controller.signal.aborted) {
    revokeObjectUrls(urls);
    return;
  }
  if (urls.length) {
    imageObjectUrls.push(...urls);
  }
}

function cancelPendingHtmlRender() {
  if (htmlRaf !== null && typeof window !== "undefined") {
    window.cancelAnimationFrame(htmlRaf);
    htmlRaf = null;
  }
  if (htmlTimer !== undefined && typeof window !== "undefined") {
    window.clearTimeout(htmlTimer);
    htmlTimer = undefined;
  }
}

function updateHtml() {
  cancelPendingHtmlRender();
  pendingHtmlUpdate = false;
  if (!root.value) return;
  const scope = currentImageScope();
  const scopeKey = workspaceImageScopeKey(scope);
  const theme = resolvedTheme.value;
  const scopeChanged = hasRenderedOnce && scopeKey !== lastScopeKey;
  const themeChanged = hasRenderedOnce && theme !== lastTheme;
  hasRenderedOnce = true;
  lastScopeKey = scopeKey;
  lastTheme = theme;
  lastRenderAt = typeof performance !== "undefined" ? performance.now() : Date.now();

  const rendered = renderMarkdown(props.content, {
    filePathChips: props.interactive,
    allowAppLinks: props.allowAppLinks,
  });
  patchMarkdownDom(root.value, rendered, {
    scope,
    canHydrateImages: canHydrateWorkspaceImages(),
    resetMermaid: themeChanged,
    resetImages: scopeChanged,
  });
  if (root.value.querySelector("pre.mermaid:not([data-processed='true'])")) {
    scheduleMermaid();
  }
  void paintWorkspaceImages(scopeChanged);
}

function scheduleHtmlUpdate() {
  if (!hasRenderedOnce) {
    updateHtml();
    return;
  }
  if (typeof document !== "undefined" && document.hidden) {
    pendingHtmlUpdate = true;
    cancelPendingHtmlRender();
    return;
  }
  const now = typeof performance !== "undefined" ? performance.now() : Date.now();
  const elapsed = now - lastRenderAt;
  if (elapsed >= STREAM_RENDER_INTERVAL_MS || typeof window === "undefined") {
    updateHtml();
    return;
  }
  pendingHtmlUpdate = true;
  if (htmlTimer !== undefined || htmlRaf !== null) return;
  htmlTimer = window.setTimeout(() => {
    htmlTimer = undefined;
    if (!pendingHtmlUpdate) return;
    if (typeof document !== "undefined" && document.hidden) return;
    if (typeof window.requestAnimationFrame === "function") {
      htmlRaf = window.requestAnimationFrame(() => {
        htmlRaf = null;
        if (pendingHtmlUpdate && !(typeof document !== "undefined" && document.hidden)) {
          updateHtml();
        }
      });
    } else {
      updateHtml();
    }
  }, Math.max(0, STREAM_RENDER_INTERVAL_MS - elapsed));
}

function onVisibilityChange() {
  if (typeof document === "undefined" || document.hidden) return;
  if (pendingHtmlUpdate) updateHtml();
}

if (typeof document !== "undefined") {
  document.addEventListener("visibilitychange", onVisibilityChange);
}

/** Scroll within the rendered document instead of pushing a hash onto the app URL. */
function jumpToAnchor(anchor: HTMLAnchorElement): boolean {
  const root_ = root.value;
  if (!root_) return false;
  const raw = anchor.getAttribute("href")?.slice(1) ?? "";
  if (!raw) return false;
  let slug = raw;
  try {
    slug = decodeURIComponent(raw);
  } catch {
    // Malformed escape — fall back to the raw form.
  }
  const heading = Array.from(root_.querySelectorAll<HTMLElement>("[id]")).find(
    (el) => el.id === slug,
  );
  if (!heading) return false;
  heading.scrollIntoView({ behavior: "smooth", block: "start" });
  return true;
}

function onMarkdownKeydown(event: KeyboardEvent) {
  if (event.key !== "Enter" && event.key !== " ") return;
  const target = event.target as HTMLElement | null;
  if (!target?.classList.contains("mermaid-zoomable")) return;
  event.preventDefault();
  handleMermaidAction(target, "zoom");
}

function onMarkdownMediaLoad(event: Event) {
  if (props.imageSource) return;
  const target = event.target;
  if (!(target instanceof HTMLImageElement)) return;
  recordLoadedWorkspaceImage(target, currentImageScope());
}

function onMarkdownMediaError(event: Event) {
  const target = event.target;
  if (!(target instanceof HTMLImageElement)) return;
  clearWorkspaceImagePlaceholder(target);
}

async function onMarkdownClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null;
  if (!target) return;

  const image = target.closest("img");
  if (image instanceof HTMLImageElement && isZoomablePreviewImage(image)) {
    event.preventDefault();
    openImageLightbox(image);
    return;
  }

  const mermaidBtn = target.closest<HTMLButtonElement>("[data-mermaid-action]");
  if (mermaidBtn) {
    event.preventDefault();
    const action = mermaidBtn.dataset.mermaidAction;
    if (action === "zoom" || action === "download") {
      handleMermaidAction(mermaidBtn, action);
    }
    return;
  }
  const zoomable = target.closest<HTMLElement>(".mermaid-zoomable");
  if (zoomable) {
    event.preventDefault();
    handleMermaidAction(zoomable, "zoom");
    return;
  }

  const appLink = target.closest<HTMLAnchorElement>("a.md-app-link");
  if (appLink) {
    // 修饰键 / 中键照常交给浏览器开新标签。
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
    event.preventDefault();
    const href = appLink.getAttribute("href") || "";
    const router = instance?.appContext.config.globalProperties.$router;
    if (router) void router.push(href);
    else window.location.assign(href);
    return;
  }

  const anchor = target.closest<HTMLAnchorElement>("a.md-anchor-link");
  if (anchor) {
    event.preventDefault();
    jumpToAnchor(anchor);
    return;
  }
  if (props.interactive) {
    const chip = target.closest<HTMLButtonElement>(".file-chip");
    if (chip) {
      event.preventDefault();
      const path = chip.dataset.path || "";
      if (!path) return;
      const lineRaw = chip.dataset.line;
      const line = lineRaw ? Number(lineRaw) : undefined;
      emit("open-file", {
        path,
        line: line && Number.isFinite(line) && line > 0 ? line : undefined,
        isDir: chip.dataset.dir === "1",
      });
      return;
    }
  }
  const button = target.closest<HTMLButtonElement>(".code-copy");
  if (!button) return;
  const code = button.dataset.copyCode || "";
  const ok = await copyTextToClipboard(code);
  if (!ok) return;
  button.classList.add("is-copied");
  button.setAttribute("aria-label", t("common.copied"));
  button.setAttribute("title", t("common.copied"));
  window.setTimeout(() => {
    button.classList.remove("is-copied");
    button.setAttribute("aria-label", t("common.copy"));
    button.setAttribute("title", t("common.copy"));
  }, 1200);
}

onMounted(() => {
  updateHtml();
});

// Mermaid bakes its palette into the rendered SVG, so a theme switch needs a full
// re-render — CSS alone cannot recolour an already-painted diagram.
watch(
  () =>
    [
      props.content,
      props.exportable,
      props.interactive,
      props.projectId,
      props.sessionId,
      props.basePath,
      props.imageSource,
      props.allowAppLinks,
      readAuthToken(),
      resolvedTheme.value,
    ] as const,
  () => scheduleHtmlUpdate(),
);

onBeforeUnmount(() => {
  cancelPendingHtmlRender();
  if (typeof document !== "undefined") {
    document.removeEventListener("visibilitychange", onVisibilityChange);
  }
  if (mermaidTimer !== undefined) {
    window.clearTimeout(mermaidTimer);
  }
  clearHydratedImages();
});
</script>
