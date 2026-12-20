import { defineAsyncComponent } from "vue";
import {
  activateImageCanvas,
  closeImageCanvasTab,
  deactivateImageCanvas,
  imageCanvas,
} from "@/composables/useImageCanvas";
import { t } from "@/i18n";
import { IMAGE_CANVAS_TAB_ID } from "@/lib/imageCanvas";
import {
  isExtensionPackRegistered,
  markExtensionPackRegistered,
  registerPreviewTool,
  registerWorkbenchTab,
} from "@/extensions/registry";

const ImageCanvasTabHost = defineAsyncComponent(() => import("./ImageCanvasTabHost.vue"));
const PutOnCanvasButton = defineAsyncComponent(
  () => import("@/components/preview/PutOnCanvasButton.vue"),
);

export const CORE_EXTENSION_PACK_ID = "atlas.core";

/**
 * Registers generic platform-level workbench extensions (non-domain-specific).
 */
export function registerCoreExtensions(): void {
  if (isExtensionPackRegistered(CORE_EXTENSION_PACK_ID)) return;
  markExtensionPackRegistered(CORE_EXTENSION_PACK_ID);

  registerWorkbenchTab({
    id: IMAGE_CANVAS_TAB_ID,
    order: 20,
    isEnabled: () => true,
    isOpen: () => imageCanvas.tabOpen,
    isActive: () => imageCanvas.active,
    title: () => t("preview.canvas.title"),
    activate: () => activateImageCanvas(),
    deactivate: () => deactivateImageCanvas(),
    close: () => closeImageCanvasTab(),
    focusSignal: () => imageCanvas.focus,
    hostClass: "canvas-host",
    component: ImageCanvasTabHost,
  });

  registerPreviewTool({
    id: "core.put-on-canvas",
    order: 20,
    requiresSession: true,
    component: PutOnCanvasButton,
  });
}
