import { computed, ref, type Ref } from "vue";
import { molstarFormatFromExt } from "@/lib/molstarFormat";
import { extensionFromPath, previewKindFromPath } from "@/lib/previewKind";
import { t } from "@/i18n";

/** Shared Mol* left-panel visibility for the active structure preview. */
const showLeftPanel = ref(false);

/** Residue sequence strip (Mol* top region). Default on for structure files. */
const showSequence = ref(true);

/** Extra workspace structure paths overlaid with the primary preview. */
const overlayPaths = ref<string[]>([]);

export function isMolStructurePath(path: string | null | undefined): boolean {
  if (!path) return false;
  if (previewKindFromPath(path) !== "protein") return false;
  const spec = molstarFormatFromExt(extensionFromPath(path));
  return Boolean(spec && spec.kind === "structure");
}

export function useMolPreviewPanel(previewPath?: Ref<string | null | undefined>) {
  const isMolPreview = computed(() => previewKindFromPath(previewPath?.value) === "protein");
  const isMolStructure = computed(() => isMolStructurePath(previewPath?.value));

  function toggleLeftPanel() {
    showLeftPanel.value = !showLeftPanel.value;
  }

  function setLeftPanel(open: boolean) {
    showLeftPanel.value = open;
  }

  function setSequence(open: boolean) {
    showSequence.value = open;
  }

  function addOverlayPath(path: string): string | null {
    const normalized = path.trim();
    if (!isMolStructurePath(normalized)) {
      return t("mol.errNotStructure");
    }
    if (previewPath?.value && normalized === previewPath.value) {
      return t("mol.errAlreadyPrimary");
    }
    if (overlayPaths.value.includes(normalized)) {
      return t("mol.errAlreadyAdded");
    }
    overlayPaths.value = [...overlayPaths.value, normalized];
    return null;
  }

  function removeOverlayPath(path: string) {
    overlayPaths.value = overlayPaths.value.filter((p) => p !== path);
  }

  function clearOverlayPaths() {
    if (overlayPaths.value.length) overlayPaths.value = [];
  }

  return {
    showLeftPanel,
    showSequence,
    isMolPreview,
    isMolStructure,
    overlayPaths,
    toggleLeftPanel,
    setLeftPanel,
    setSequence,
    addOverlayPath,
    removeOverlayPath,
    clearOverlayPaths,
  };
}
