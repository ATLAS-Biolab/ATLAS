/** Composer `@` / `/` 浮层位置：贴着输入框，按实际高度展开，不预留空洞。 */

export type ComposerMenuPosition = {
  top?: number;
  bottom?: number;
  left: number;
  width: number;
  maxHeight: number;
};

const DEFAULT_GAP = 6;
const DEFAULT_DESIRED_HEIGHT = 420;
const VIEWPORT_MARGIN = 8;

export function computeComposerMenuPosition(
  rect: Pick<DOMRect, "top" | "bottom" | "left" | "width">,
  viewport: { width: number; height: number },
  opts?: { gap?: number; desiredHeight?: number },
): ComposerMenuPosition {
  const gap = opts?.gap ?? DEFAULT_GAP;
  const desiredHeight = opts?.desiredHeight ?? DEFAULT_DESIRED_HEIGHT;
  const maxWidth = Math.max(160, viewport.width - VIEWPORT_MARGIN * 2);
  const width = Math.min(Math.max(rect.width, 0), maxWidth);
  const left = Math.min(
    Math.max(VIEWPORT_MARGIN, rect.left),
    Math.max(VIEWPORT_MARGIN, viewport.width - width - VIEWPORT_MARGIN),
  );
  const spaceAbove = Math.max(0, rect.top - gap - VIEWPORT_MARGIN);
  const spaceBelow = Math.max(0, viewport.height - rect.bottom - gap - VIEWPORT_MARGIN);
  const openAbove = spaceAbove >= spaceBelow;
  const availableHeight = Math.min(desiredHeight, openAbove ? spaceAbove : spaceBelow);

  if (openAbove) {
    return {
      bottom: Math.max(VIEWPORT_MARGIN, viewport.height - rect.top + gap),
      left,
      width,
      maxHeight: availableHeight,
    };
  }
  return {
    top: Math.min(viewport.height - VIEWPORT_MARGIN, rect.bottom + gap),
    left,
    width,
    maxHeight: availableHeight,
  };
}
