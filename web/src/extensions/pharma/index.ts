import { defineAsyncComponent, type Component } from "vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import {
  activateChemEditor,
  bindChemEditor,
  CHEM_EDITOR_TAB_ID,
  chemEditor,
  closeChemEditorTab,
  deactivateChemEditor,
  markChemPathsCommitted,
  relocateChemEditorPath,
} from "@/composables/useChemEditor";
import { t } from "@/i18n";
import { isChem2dOnlyExtension, isChemEditablePath } from "@/lib/chemEditor";
import { isMolstarExtension } from "@/lib/molstarFormat";
import {
  isExtensionPackRegistered,
  markExtensionPackRegistered,
  registerChatUiBlock,
  // registerComposerToolbarItem,
  registerExtraTextExtensions,
  registerFileTypeIcons,
  registerPreviewBanner,
  registerPreviewContribution,
  registerPreviewTool,
  registerWorkbenchTab,
} from "@/extensions/registry";
import {
  onWorkspaceCardCommit,
  onWorkspaceCardOpen,
  onWorkspaceFileMoved,
  onWorkspaceSessionChanged,
} from "@/extensions/workspaceBus";
import { isChemEditorFeatureEnabled, openChemWorkspaceFile } from "./actions";

function lazyPreview(loader: () => Promise<{ default: Component }>) {
  return defineAsyncComponent({
    loader,
    delay: 0,
    loadingComponent: PreviewLoading,
  });
}

const MolstarPreviewHost = lazyPreview(() => import("./MolstarPreviewHost.vue"));
const SequencePreview = lazyPreview(() => import("@/components/preview/SequencePreview.vue"));
const MolPreviewControls = defineAsyncComponent(
  () => import("@/components/mol/MolPreviewControls.vue"),
);
const Chem2dBanner = defineAsyncComponent(() => import("./Chem2dBanner.vue"));
const ChemEditToolButton = defineAsyncComponent(() => import("./ChemEditToolButton.vue"));
const ChemEditorTabHost = defineAsyncComponent(() => import("./ChemEditorTabHost.vue"));
// const ChemToolbarAction = defineAsyncComponent(() => import("./ChemToolbarAction.vue"));
const MoleculeUiBlock = defineAsyncComponent(() => import("./MoleculeUiBlock.vue"));

export const PHARMA_EXTENSION_PACK_ID = "atlas.pharma";

const SEQUENCE_EXTENSIONS = new Set(["fasta", "fa", "fna", "ffn", "faa", "frn"]);
const CHEM_2D_TEXT_EXTENSIONS = ["ket", "rxn", "cdxml", "smi", "smiles", "helm"] as const;

/**
 * Registers the life-science / pharmaceutical vertical UI pack:
 * - Mol* 3D structure/volume preview + overlay/sequence/left-panel controls
 * - SeqViz biological sequence preview (FASTA)
 * - Ketcher 2D/macromolecule workbench tab + composer toolbar + preview edit actions
 * - `molecule` inline 2D structure surface (`smiles_draw`)
 * - Scientific file-type icons and workspace lifecycle hooks
 */
export function registerPharmaExtension(): void {
  if (isExtensionPackRegistered(PHARMA_EXTENSION_PACK_ID)) return;
  markExtensionPackRegistered(PHARMA_EXTENSION_PACK_ID);

  // 1. File preview renderers
  registerPreviewContribution({
    id: "protein",
    label: "Structure",
    match: (ext) => isMolstarExtension(ext),
    fetchMode: "signed-url",
    fillView: true,
    component: MolstarPreviewHost,
  });

  registerPreviewContribution({
    id: "sequence",
    label: "Sequence",
    match: (ext) => SEQUENCE_EXTENSIONS.has(ext),
    fetchMode: "text-head",
    fillView: true,
    component: SequencePreview,
  });

  registerExtraTextExtensions(CHEM_2D_TEXT_EXTENSIONS);

  // 2. Scientific file-type icons
  registerFileTypeIcons({
    pdb: { name: "i-mol", tone: "science", badge: "PDB" },
    ent: { name: "i-mol", tone: "science", badge: "PDB" },
    pdbqt: { name: "i-mol", tone: "science", badge: "QT" },
    pqr: { name: "i-mol", tone: "science", badge: "PQR" },
    cif: { name: "i-mol", tone: "science", badge: "CIF" },
    mmcif: { name: "i-mol", tone: "science", badge: "CIF" },
    mcif: { name: "i-mol", tone: "science", badge: "CIF" },
    mol: { name: "i-mol", tone: "science", badge: "MOL" },
    mol2: { name: "i-mol", tone: "science", badge: "MOL2" },
    sdf: { name: "i-mol", tone: "science", badge: "SDF" },
    sd: { name: "i-mol", tone: "science", badge: "SDF" },
    gro: { name: "i-mol", tone: "science", badge: "GRO" },
    xyz: { name: "i-mol", tone: "science", badge: "XYZ" },
    mrc: { name: "i-layers", tone: "science", badge: "MRC" },
    map: { name: "i-layers", tone: "science", badge: "MAP" },
    ccp4: { name: "i-layers", tone: "science", badge: "CCP4" },
    dx: { name: "i-layers", tone: "science", badge: "DX" },
    dxbin: { name: "i-layers", tone: "science", badge: "DX" },
    cube: { name: "i-layers", tone: "science", badge: "CUBE" },
    cub: { name: "i-layers", tone: "science", badge: "CUBE" },
    fasta: { name: "i-flask", tone: "science", badge: "FA" },
    fa: { name: "i-flask", tone: "science", badge: "FA" },
    fna: { name: "i-flask", tone: "science", badge: "FNA" },
    ffn: { name: "i-flask", tone: "science", badge: "FFN" },
    faa: { name: "i-flask", tone: "science", badge: "FAA" },
    frn: { name: "i-flask", tone: "science", badge: "FRN" },
  });

  // 3. Preview toolbar actions & banners
  registerPreviewTool({
    id: "pharma.edit-in-chem-editor",
    order: 10,
    requiresSession: true,
    component: ChemEditToolButton,
  });

  registerPreviewTool({
    id: "pharma.mol-preview-controls",
    order: 30,
    component: MolPreviewControls,
  });

  registerPreviewBanner({
    id: "pharma.chem-2d-banner",
    requiresSession: true,
    match: (_path, ext) => isChem2dOnlyExtension(ext),
    component: Chem2dBanner,
  });

  // 4. Workbench keep-alive special tab (Ketcher)
  registerWorkbenchTab({
    id: CHEM_EDITOR_TAB_ID,
    order: 10,
    isEnabled: isChemEditorFeatureEnabled,
    isOpen: () => chemEditor.tabOpen,
    isActive: () => chemEditor.active,
    title: () => t("preview.chemEditor.title"),
    activate: () => activateChemEditor(),
    deactivate: () => deactivateChemEditor(),
    close: () => closeChemEditorTab(),
    focusSignal: () => chemEditor.focusNonce,
    hasStripActions: true,
    hostClass: "chem-host",
    component: ChemEditorTabHost,
  });

  // 5. Composer left-toolbar action (默认注释掉输入框快捷图标；仍可通过化学文件预览/编辑按钮打开 Ketcher 编辑器，需要时取消下方注释即可恢复)
  // registerComposerToolbarItem({
  //   id: "pharma.chem-editor-btn",
  //   order: 10,
  //   isEnabled: isChemEditorFeatureEnabled,
  //   component: ChemToolbarAction,
  // });

  // 6. Inline UI domain surfaces
  registerChatUiBlock({
    kind: "molecule",
    hideTitle: true,
    frameless: true,
    blockClass: "kind-molecule",
    component: MoleculeUiBlock,
  });

  // 7. Workspace lifecycle subscriptions (decouples useAgentSession from chemEditor)
  onWorkspaceSessionChanged((sessionId) => {
    bindChemEditor(sessionId);
  });

  onWorkspaceFileMoved((from, to) => {
    relocateChemEditorPath(from, to);
  });

  onWorkspaceCardCommit((paths) => {
    markChemPathsCommitted(paths);
  });

  onWorkspaceCardOpen((path) => {
    if (!isChemEditorFeatureEnabled() || !isChemEditablePath(path)) return false;
    openChemWorkspaceFile(path);
    return true;
  });
}
