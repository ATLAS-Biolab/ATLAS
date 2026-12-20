import { apiFetch } from "@/api/client";
import { isUnderShared, resolveWorkspaceHref } from "@/lib/htmlPreview";
import {
  mintRawUrlGet,
  peekCachedRawUrl,
  peekWorkspaceImageSize,
  rememberWorkspaceImageSize,
} from "@/lib/workspaceRawUrl";

export interface WorkspaceImageScope {
  projectId?: string | null;
  sessionId?: string | null;
  authToken?: string | null;
  /** Markdown file path — used to resolve relative image srcs. */
  basePath?: string | null;
  /** Custom scoped resolver (e.g. snapshots); bypasses viewer's raw filesystem API. */
  resolveUrl?: ((workspacePath: string) => Promise<string>) | null;
  /** Cache-busting key paired with ``resolveUrl`` when the backing source changes. */
  sourceKey?: string | null;
}

const ATTR_WORKSPACE_SRC = "data-atlas-workspace-src";

export function workspaceImageScopeKey(scope: WorkspaceImageScope): string {
  return [
    scope.sourceKey || "",
    scope.authToken || "",
    scope.projectId || "",
    scope.sessionId || "",
    scope.basePath || "",
  ].join("\0");
}

function isExternalOrInlineUrl(raw: string): boolean {
  const trimmed = String(raw || "").trim();
  return (
    trimmed.startsWith("blob:") ||
    trimmed.startsWith("data:") ||
    /^https?:\/\//i.test(trimmed) ||
    trimmed.startsWith("//")
  );
}

function stripBlockedImage(img: HTMLImageElement, original: string, restricted: boolean): void {
  img.removeAttribute("srcset");
  img.removeAttribute("sizes");
  if (!restricted) return;
  const trimmed = String(original || "").trim();
  if (!trimmed || isExternalOrInlineUrl(trimmed)) return;
  img.removeAttribute("src");
  img.removeAttribute(ATTR_WORKSPACE_SRC);
  delete img.dataset.atlasHydratedScope;
  img.classList.add("md-img-missing");
}

/**
 * Prepare workspace `<img>` elements inside an offscreen fragment BEFORE attaching
 * them to the live DOM:
 * - If a signed raw URL is already cached, attach it synchronously (zero flash / zero fetch).
 * - Otherwise strip the unauthenticated `/workspace/...` `src` so the browser never fires
 *   a bogus 404 request or flashes a broken-image icon while `mintRawUrlGet` is in flight.
 */
export function prepareWorkspaceImages(
  container: ParentNode,
  scope: WorkspaceImageScope,
  options?: { canHydrate?: boolean },
): void {
  const hasResolver = typeof scope.resolveUrl === "function";
  const canHydrate =
    options?.canHydrate ??
    Boolean(hasResolver || (scope.authToken && (scope.projectId || scope.sessionId)));
  if (!canHydrate || (!hasResolver && !scope.authToken)) return;
  const restricted = hasResolver || isUnderShared(scope.basePath || "");
  const scopeKey = workspaceImageScopeKey(scope);
  for (const img of Array.from(container.querySelectorAll<HTMLImageElement>("img"))) {
    const original = img.getAttribute(ATTR_WORKSPACE_SRC) || img.getAttribute("src") || "";
    const workspacePath = resolveMarkdownImageSrc(original, scope.basePath);
    if (!workspacePath) {
      stripBlockedImage(img, original, restricted);
      continue;
    }
    img.removeAttribute("srcset");
    img.removeAttribute("sizes");
    img.setAttribute(ATTR_WORKSPACE_SRC, workspacePath);
    if (hasResolver) {
      img.removeAttribute("src");
      delete img.dataset.atlasHydratedScope;
      continue;
    }
    const dims = peekWorkspaceImageSize(scope, workspacePath);
    if (dims) {
      img.setAttribute("data-atlas-known-dims", "1");
      img.style.width = `${dims.width}px`;
      img.style.aspectRatio = `${dims.width} / ${dims.height}`;
    }
    const cached = peekCachedRawUrl({
      path: workspacePath,
      authToken: scope.authToken!,
      projectId: scope.projectId,
      sessionId: scope.sessionId,
    });
    if (cached) {
      img.setAttribute("src", cached);
      img.dataset.atlasHydratedScope = scopeKey;
    } else {
      img.removeAttribute("src");
      delete img.dataset.atlasHydratedScope;
    }
  }
}

/** Absolute workspace/public path, or a relative path resolvable via basePath. */
export function resolveMarkdownImageSrc(
  src: string,
  basePath?: string | null,
): string | null {
  const raw = String(src || "")
    .trim()
    .replace(/\\/g, "/");
  if (!raw) return null;
  if (isExternalOrInlineUrl(raw)) {
    return null;
  }
  const sharedContext = isUnderShared(basePath || "");
  if (raw.startsWith("/")) {
    const normalized = resolveWorkspaceHref(sharedContext ? "/workspace/_" : basePath || "/workspace/_", raw);
    if (!normalized || normalized.startsWith("/data/")) return null;
    if (sharedContext && !normalized.startsWith("/shared/") && !normalized.startsWith("/public/")) {
      return null;
    }
    return normalized;
  }
  if (!basePath) return null;
  const resolved = resolveWorkspaceHref(basePath, raw);
  if (!resolved) return null;
  if (sharedContext && !resolved.startsWith("/shared/") && !resolved.startsWith("/public/")) {
    return null;
  }
  return resolved;
}

export function scopedRawFileUrl(path: string, scope: WorkspaceImageScope): string {
  const params = new URLSearchParams({ path });
  if (scope.projectId) params.set("project_id", scope.projectId);
  else if (scope.sessionId) params.set("session_id", scope.sessionId);
  return `/api/filesystem/raw?${params.toString()}`;
}

async function blobToDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error ?? new Error("read failed"));
    reader.readAsDataURL(blob);
  });
}

/** Wait until `<img>` elements have painted pixels (needed before print/export). */
export async function waitForImages(root: HTMLElement): Promise<void> {
  const images = Array.from(root.querySelectorAll<HTMLImageElement>("img"));
  await Promise.all(
    images.map(async (img) => {
      if (!img.getAttribute("src")) return;
      if (!img.complete) {
        await new Promise<void>((resolve) => {
          const done = () => resolve();
          img.addEventListener("load", done, { once: true });
          img.addEventListener("error", done, { once: true });
        });
      }
      try {
        await img.decode();
      } catch {
        // decode can fail for broken images; capture can continue
      }
    }),
  );
}

/**
 * Replace workspace/public `<img src>` with authenticated URLs.
 * Default: short-lived signed /raw URLs (no blob, progressive load).
 * PDF export: `asDataUrl` materializes bytes so the isolated print iframe needs no auth fetches.
 */
export async function hydrateWorkspaceImages(
  root: HTMLElement,
  scope: WorkspaceImageScope,
  options?: { signal?: AbortSignal; asDataUrl?: boolean },
): Promise<string[]> {
  const hasResolver = typeof scope.resolveUrl === "function";
  const token = scope.authToken;
  if (!hasResolver && !token) return [];

  const images = Array.from(root.querySelectorAll<HTMLImageElement>("img"));
  const created: string[] = [];
  const cache = new Map<string, string>();
  const asDataUrl = Boolean(options?.asDataUrl);
  const scopeKey = workspaceImageScopeKey(scope);

  const restricted = hasResolver || isUnderShared(scope.basePath || "");
  await Promise.all(
    images.map(async (img) => {
      if (options?.signal?.aborted) return;
      const original =
        img.getAttribute(ATTR_WORKSPACE_SRC) || img.getAttribute("src") || "";
      const workspacePath = resolveMarkdownImageSrc(original, scope.basePath);
      if (!workspacePath) {
        stripBlockedImage(img, original, restricted);
        return;
      }

      // Skip images already hydrated, currently hydrating, or permanently failed for
      // this exact scope so streaming ticks never re-assign `img.src` or storm retries.
      if (
        !asDataUrl &&
        img.dataset.atlasHydratedScope === scopeKey &&
        img.getAttribute("src") &&
        !img.classList.contains("md-img-missing")
      ) {
        return;
      }
      if (
        !asDataUrl &&
        (img.dataset.atlasHydratingScope === scopeKey ||
          img.dataset.atlasFailedScope === scopeKey)
      ) {
        return;
      }

      img.setAttribute(ATTR_WORKSPACE_SRC, workspacePath);
      img.classList.remove("md-img-missing");
      if (!asDataUrl) {
        delete img.dataset.atlasFailedScope;
        img.dataset.atlasHydratingScope = scopeKey;
      }

      try {
        let href = cache.get(workspacePath);
        if (!href) {
          try {
            if (hasResolver) {
              const resolvedUrl = await scope.resolveUrl!(workspacePath);
              if (options?.signal?.aborted) return;
              if (asDataUrl) {
                const res = await fetch(resolvedUrl, { signal: options?.signal });
                if (!res.ok) throw new Error(`status ${res.status}`);
                const blob = await res.blob();
                if (options?.signal?.aborted) return;
                href = await blobToDataUrl(blob);
              } else {
                href = resolvedUrl;
              }
            } else if (asDataUrl) {
              const res = await apiFetch(scopedRawFileUrl(workspacePath, scope), {
                auth: false,
                headers: { Authorization: `Bearer ${token}` },
                signal: options?.signal,
              });
              if (!res.ok) throw new Error(`status ${res.status}`);
              const blob = await res.blob();
              if (options?.signal?.aborted) return;
              href = await blobToDataUrl(blob);
            } else {
              href = await mintRawUrlGet({
                path: workspacePath,
                authToken: token!,
                projectId: scope.projectId,
                sessionId: scope.sessionId,
                signal: options?.signal,
              });
            }
            cache.set(workspacePath, href);
          } catch {
            if (options?.signal?.aborted) return;
            img.classList.add("md-img-missing");
            clearWorkspaceImagePlaceholder(img);
            if (!asDataUrl) {
              img.dataset.atlasFailedScope = scopeKey;
            }
            return;
          }
        }
        if (options?.signal?.aborted) return;
        if (img.getAttribute("src") !== href) {
          img.src = href;
        }
        if (!asDataUrl) {
          img.dataset.atlasHydratedScope = scopeKey;
        }
      } finally {
        if (!asDataUrl && img.dataset.atlasHydratingScope === scopeKey) {
          delete img.dataset.atlasHydratingScope;
        }
      }
    }),
  );

  return created;
}

/** Record natural dimensions on load and clear temporary placeholder sizing. */
export function recordLoadedWorkspaceImage(
  img: HTMLImageElement,
  scope: WorkspaceImageScope,
): void {
  const path = img.getAttribute(ATTR_WORKSPACE_SRC);
  if (!path) return;
  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
    rememberWorkspaceImageSize(scope, path, img.naturalWidth, img.naturalHeight);
  }
  img.style.removeProperty("width");
  img.style.removeProperty("aspect-ratio");
  img.removeAttribute("data-atlas-known-dims");
}

/** Clear temporary placeholder sizing when a workspace image fails to load. */
export function clearWorkspaceImagePlaceholder(img: HTMLImageElement): void {
  if (!img.hasAttribute(ATTR_WORKSPACE_SRC)) return;
  img.style.removeProperty("width");
  img.style.removeProperty("aspect-ratio");
  img.removeAttribute("data-atlas-known-dims");
}

export function revokeObjectUrls(urls: Iterable<string>): void {
  for (const url of urls) {
    try {
      URL.revokeObjectURL(url);
    } catch {
      // ignore
    }
  }
}
