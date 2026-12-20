import {
  prepareWorkspaceImages,
  type WorkspaceImageScope,
} from "@/composables/hydrateWorkspaceImages";

/**
 * Raw pre-hydration HTML signature captured for every node placed into a
 * MarkdownMessage root. Because signatures are recorded BEFORE workspace image
 * hydration or Mermaid SVG rendering mutates the live DOM, subsequent streaming
 * ticks can keep unchanged prefix blocks (live `<img>`, rendered Mermaid SVGs,
 * code blocks, and user text selections) completely untouched — eliminating
 * streaming image flicker and redundant 404 fetches.
 */
const nodeSourceSig = new WeakMap<Node, string>();

const RECURSIVE_CONTAINERS = new Set([
  "P",
  "DIV",
  "UL",
  "OL",
  "LI",
  "BLOCKQUOTE",
  "TABLE",
  "THEAD",
  "TBODY",
  "TR",
  "TD",
  "TH",
  "SECTION",
  "DETAILS",
  "FIGURE",
  "SPAN",
]);

function computeNodeSignature(node: Node): string {
  if (node.nodeType === Node.ELEMENT_NODE) {
    return (node as Element).outerHTML;
  }
  return `${node.nodeType}:${node.nodeValue ?? ""}`;
}

function recordSignaturesTree(root: ParentNode): void {
  for (let child = root.firstChild; child; child = child.nextSibling) {
    nodeSourceSig.set(child, computeNodeSignature(child));
    if (child.nodeType === Node.ELEMENT_NODE) {
      recordSignaturesTree(child as Element);
    }
  }
}

function isMermaidNode(node: Node): boolean {
  if (node.nodeType !== Node.ELEMENT_NODE) return false;
  const el = node as Element;
  return (
    el.classList.contains("mermaid") ||
    el.classList.contains("mermaid-frame") ||
    Boolean(el.querySelector(".mermaid, .mermaid-frame"))
  );
}

function hasWorkspaceImage(node: Node): boolean {
  if (node.nodeType !== Node.ELEMENT_NODE) return false;
  const el = node as Element;
  if (el.tagName === "IMG" && el.hasAttribute("data-atlas-workspace-src")) return true;
  return Boolean(el.querySelector("img[data-atlas-workspace-src]"));
}

function sameElementAttributes(oldEl: Element, newEl: Element): boolean {
  let oldCount = 0;
  for (let i = 0; i < oldEl.attributes.length; i += 1) {
    if (!oldEl.attributes[i].name.startsWith("data-atlas-")) oldCount += 1;
  }
  let newCount = 0;
  for (let i = 0; i < newEl.attributes.length; i += 1) {
    const attr = newEl.attributes[i];
    if (attr.name.startsWith("data-atlas-")) continue;
    newCount += 1;
    if (oldEl.getAttribute(attr.name) !== attr.value) return false;
  }
  return oldCount === newCount;
}

function canRecurseContainer(oldEl: Element, newEl: Element): boolean {
  if (oldEl.tagName !== newEl.tagName) return false;
  if (!RECURSIVE_CONTAINERS.has(oldEl.tagName)) return false;
  if (
    oldEl.classList.contains("code-scroll") ||
    newEl.classList.contains("code-scroll") ||
    oldEl.classList.contains("mermaid-frame") ||
    newEl.classList.contains("mermaid-frame") ||
    oldEl.classList.contains("katex") ||
    newEl.classList.contains("katex")
  ) {
    return false;
  }
  return sameElementAttributes(oldEl, newEl);
}

function effectiveOldSignature(node: Node): string | undefined {
  const direct = nodeSourceSig.get(node);
  if (direct !== undefined) return direct;
  // enhanceMermaidFrames wraps rendered <pre class="mermaid"> inside <div class="mermaid-frame">.
  if (node.nodeType === Node.ELEMENT_NODE && (node as Element).classList.contains("mermaid-frame")) {
    const inner = (node as Element).querySelector("pre.mermaid");
    if (inner) return nodeSourceSig.get(inner);
  }
  return undefined;
}

function reconcileChildren(
  parent: ParentNode,
  nextParent: ParentNode,
  opts: { resetMermaid: boolean; resetImages: boolean },
): void {
  const newChildren = Array.from(nextParent.childNodes);
  for (let i = 0; i < newChildren.length; i += 1) {
    const newChild = newChildren[i];
    const oldChild = parent.childNodes[i] ?? null;
    const newSig = nodeSourceSig.get(newChild) ?? "";

    if (!oldChild) {
      parent.appendChild(newChild);
      continue;
    }

    const oldSig = effectiveOldSignature(oldChild);
    const sameRawSource =
      oldChild.nodeType === newChild.nodeType && oldSig !== undefined && oldSig === newSig;
    if (sameRawSource) {
      const mustReset =
        (opts.resetMermaid && isMermaidNode(oldChild)) ||
        (opts.resetImages && (hasWorkspaceImage(oldChild) || hasWorkspaceImage(newChild)));
      if (!mustReset) {
        continue;
      }
    }

    if (
      oldChild.nodeType === Node.TEXT_NODE &&
      newChild.nodeType === Node.TEXT_NODE
    ) {
      oldChild.nodeValue = newChild.nodeValue;
      nodeSourceSig.set(oldChild, newSig);
      continue;
    }

    if (
      oldChild.nodeType === Node.ELEMENT_NODE &&
      newChild.nodeType === Node.ELEMENT_NODE &&
      canRecurseContainer(oldChild as Element, newChild as Element)
    ) {
      reconcileChildren(oldChild as Element, newChild as Element, opts);
      nodeSourceSig.set(oldChild, newSig);
      continue;
    }

    parent.replaceChild(newChild, oldChild);
  }

  while (parent.childNodes.length > newChildren.length) {
    parent.lastChild?.remove();
  }
}

export interface PatchMarkdownDomOptions {
  scope?: WorkspaceImageScope;
  canHydrateImages?: boolean;
  resetMermaid?: boolean;
  resetImages?: boolean;
}

/**
 * Incrementally reconcile sanitized Markdown HTML into `root` while preserving
 * unchanged blocks, hydrated `<img>` nodes, and already-rendered Mermaid SVGs.
 */
export function patchMarkdownDom(
  root: HTMLElement,
  sanitizedHtml: string,
  options?: PatchMarkdownDomOptions,
): void {
  if (!sanitizedHtml) {
    if (root.childNodes.length > 0) root.textContent = "";
    return;
  }
  const tpl = document.createElement("template");
  tpl.innerHTML = sanitizedHtml;
  // Record raw Markdown signatures BEFORE pre-hydrating workspace image srcs.
  recordSignaturesTree(tpl.content);
  if (options?.scope) {
    prepareWorkspaceImages(tpl.content, options.scope, {
      canHydrate: options.canHydrateImages,
    });
  }
  reconcileChildren(root, tpl.content, {
    resetMermaid: Boolean(options?.resetMermaid),
    resetImages: Boolean(options?.resetImages),
  });
}
