<script setup lang="ts">
import { computed, defineAsyncComponent, onBeforeUnmount, ref, watch } from "vue";
import PreviewLoading from "@/components/preview/PreviewLoading.vue";
import { useMolPreviewPanel } from "@/composables/useMolPreviewPanel";
import type { MolstarExtraStructure } from "@/lib/loadMolstar";
import { molstarFormatFromExt } from "@/lib/molstarFormat";
import { extensionFromPath } from "@/lib/previewKind";
import { useAuthStore } from "@/stores/auth";

defineOptions({ inheritAttrs: false });

const MolstarViewer = defineAsyncComponent({
  loader: () => import("@/components/mol/MolstarViewer.vue"),
  delay: 0,
  loadingComponent: PreviewLoading,
});

const props = withDefaults(
  defineProps<{
    path: string | null;
    binaryUrl: string;
    binaryLoading: boolean;
    binaryError: string;
    projectId?: string | null;
    sessionId?: string | null;
    active?: boolean;
    headerTitle?: string;
    mintRawUrl: (path: string) => Promise<string>;
  }>(),
  {
    projectId: null,
    sessionId: null,
    active: true,
    headerTitle: "",
  },
);

const auth = useAuthStore();
const pathRef = computed(() => props.path);
const { showLeftPanel, showSequence, overlayPaths } = useMolPreviewPanel(pathRef);
const molstarSpec = computed(() => molstarFormatFromExt(extensionFromPath(props.path)));

const overlayAssets = ref<MolstarExtraStructure[]>([]);
let overlayRequestSeq = 0;

function clearOverlayAssets() {
  overlayAssets.value = [];
}

async function loadOverlayAssets() {
  const seq = ++overlayRequestSeq;
  clearOverlayAssets();
  if (!overlayPaths.value.length) return;

  const nextAssets: MolstarExtraStructure[] = [];
  try {
    for (const overlayPath of overlayPaths.value) {
      const ext = extensionFromPath(overlayPath);
      const spec = molstarFormatFromExt(ext);
      if (!spec || spec.kind !== "structure") continue;
      let url: string;
      try {
        url = await props.mintRawUrl(overlayPath);
      } catch {
        continue;
      }
      if (seq !== overlayRequestSeq) return;
      const parts = overlayPath.split("/").filter(Boolean);
      nextAssets.push({
        url,
        format: spec.format,
        isBinary: spec.isBinary,
        label: parts[parts.length - 1] || overlayPath,
      });
    }
    if (seq !== overlayRequestSeq) return;
    overlayAssets.value = nextAssets;
  } catch {
    if (seq === overlayRequestSeq) clearOverlayAssets();
  }
}

watch(
  () => [overlayPaths.value.join("\0"), props.projectId, props.sessionId, auth.authSessionId] as const,
  () => {
    void loadOverlayAssets();
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  clearOverlayAssets();
});
</script>

<template>
  <div class="protein-preview">
    <PreviewLoading v-if="binaryLoading" />
    <p v-else-if="binaryError" class="error protein-status">{{ binaryError }}</p>
    <MolstarViewer
      v-else-if="binaryUrl && molstarSpec"
      :url="binaryUrl"
      :format="molstarSpec.format"
      :asset-kind="molstarSpec.kind"
      :is-binary="molstarSpec.isBinary"
      :label="headerTitle"
      :active="active"
      :show-left-panel="showLeftPanel"
      :show-sequence="showSequence"
      :extra-structures="overlayAssets"
    />
  </div>
</template>

<style scoped>
.protein-preview {
  position: relative;
  flex: 1;
  min-width: 0;
  min-height: 0;
  width: 100%;
  height: 100%;
  display: flex;
  flex-direction: column;
}

.protein-status {
  padding: 22px;
  margin: 0;
}

.error {
  color: var(--atlas-danger);
}
</style>
