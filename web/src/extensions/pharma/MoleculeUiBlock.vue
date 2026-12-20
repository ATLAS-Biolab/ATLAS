<script setup lang="ts">
import { computed, ref } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import SvgLightbox from "@/components/SvgLightbox.vue";
import { CHEM_EDITOR_TAB_ID, openChemEditorWithStructure } from "@/composables/useChemEditor";
import { deactivateAllWorkbenchTabs } from "@/extensions/registry";
import { notifyWorkspaceFocusCenter } from "@/extensions/workspaceBus";
import { t } from "@/i18n";
import { downloadSvg } from "@/lib/downloadSvg";
import { sanitizeSvgMarkup } from "@/lib/sanitizeSvg";
import type { UiBlock } from "@/types/message";

defineOptions({ inheritAttrs: false });

const props = withDefaults(
  defineProps<{
    block: UiBlock;
    readonly?: boolean;
  }>(),
  { readonly: false },
);

const moleculeSmiles = computed(() => String(props.block.payload.smiles || ""));
const moleculeSvg = computed(() => sanitizeSvgMarkup(String(props.block.payload.svg || "")));
const moleculeZoomOpen = ref(false);

function editMoleculeInKetcher() {
  if (!moleculeSmiles.value) return;
  deactivateAllWorkbenchTabs(CHEM_EDITOR_TAB_ID);
  openChemEditorWithStructure({
    content: moleculeSmiles.value,
    mode: "micro",
    ext: "smi",
  });
  notifyWorkspaceFocusCenter();
}

function moleculeDownloadName(): string {
  const path = props.block.payload.artifact_path;
  if (typeof path === "string" && path.trim()) {
    const base = path.split("/").pop()?.trim();
    if (base) return base.endsWith(".svg") ? base : `${base}.svg`;
  }
  const smiles = moleculeSmiles.value.replace(/[^\w.-]+/g, "_").slice(0, 40);
  return `${smiles || "molecule"}.svg`;
}

function downloadMoleculeSvg() {
  downloadSvg(moleculeSvg.value, moleculeDownloadName());
}
</script>

<template>
  <div class="molecule">
    <div v-if="moleculeSvg" class="molecule-frame">
      <button
        type="button"
        class="molecule-preview"
        :aria-label="t('chat.ui.moleculeZoomAria')"
        @click="moleculeZoomOpen = true"
      >
        <div class="svg" v-html="moleculeSvg"></div>
      </button>
      <div class="molecule-actions">
        <button
          v-if="!readonly && moleculeSmiles"
          type="button"
          class="mol-btn"
          :title="t('chat.ui.moleculeEdit')"
          :aria-label="t('chat.ui.moleculeEdit')"
          @click="editMoleculeInKetcher"
        >
          <AtlasIcon name="i-chem-draw" size="sm" />
        </button>
        <button
          type="button"
          class="mol-btn"
          :title="t('chat.assistant.enlarge')"
          :aria-label="t('chat.assistant.enlarge')"
          @click="moleculeZoomOpen = true"
        >
          <AtlasIcon name="i-expand" size="sm" />
        </button>
        <button
          type="button"
          class="mol-btn"
          :title="t('common.download')"
          :aria-label="t('common.download')"
          @click="downloadMoleculeSvg"
        >
          <AtlasIcon name="i-download" size="sm" />
        </button>
      </div>
    </div>
    <p v-if="moleculeSmiles" class="smiles">{{ moleculeSmiles }}</p>
    <SvgLightbox
      v-if="moleculeSvg"
      v-model:open="moleculeZoomOpen"
      :title="moleculeSmiles || '2D structure'"
      :svg-html="moleculeSvg"
      :download-name="moleculeDownloadName()"
      :aria-label="t('chat.ui.moleculeLightboxAria')"
      title-mono
    />
  </div>
</template>

<style scoped>
/* Structure SVGs are drawn black-on-transparent, so every surface backing one stays
   white in both themes — a themed fill would erase the molecule in dark mode. */
.molecule-frame {
  position: relative;
  border: 1px solid var(--line-2);
  border-radius: 8px;
  overflow: hidden;
  background: #fff;
}
.molecule-preview {
  display: block;
  width: 100%;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: zoom-in;
  text-align: inherit;
}
.molecule .svg {
  pointer-events: none;
}
.molecule .svg :deep(svg) {
  display: block;
  max-width: 100%;
  height: auto;
  margin: 0 auto;
}
.molecule-actions {
  position: absolute;
  top: 0.45rem;
  right: 0.45rem;
  display: flex;
  gap: 0.3rem;
  opacity: 0;
  transition: opacity 0.15s ease;
}
.molecule-frame:hover .molecule-actions,
.molecule-frame:focus-within .molecule-actions {
  opacity: 1;
}
@media (hover: none), (pointer: coarse) {
  .molecule-actions {
    opacity: 1;
  }
}
.mol-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 1.75rem;
  height: 1.75rem;
  padding: 0;
  border: 1px solid var(--line-strong);
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.96);
  color: #334155;
  cursor: pointer;
  box-shadow: 0 1px 2px rgba(15, 23, 42, 0.08);
}
.mol-btn :deep(.ico) {
  width: 16px;
  height: 16px;
}
.mol-btn:hover {
  background: #f8fafc;
  border-color: var(--muted-2);
}
.molecule .smiles {
  margin: 0.4rem 0 0;
  font-family: ui-monospace, monospace;
  font-size: 0.78rem;
  color: var(--muted);
  word-break: break-all;
}
</style>
