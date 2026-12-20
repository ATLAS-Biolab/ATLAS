<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from "vue";
import { apiFetch } from "@/api/client";
import {
  DEFAULT_VOLUME_ISOVALUES,
  loadMolstar,
  molstarLayoutRegionState,
  molstarViewerCreateOptions,
  type MolstarExtraStructure,
  type MolstarViewerInstance,
} from "@/lib/loadMolstar";
import type { MolstarAssetKind } from "@/lib/molstarFormat";
import { convertV3000ToV2000, isV3000Molfile } from "@/lib/molfileCompat";
import SkeletonLoader from "@/components/common/SkeletonLoader.vue";
import { t } from "@/i18n";

const props = withDefaults(
  defineProps<{
    url: string;
    format?: string;
    assetKind?: MolstarAssetKind;
    isBinary?: boolean;
    label?: string;
    active?: boolean;
    /** Show Mol* Components / representation side panel. */
    showLeftPanel?: boolean;
    /** Show residue sequence strip (structures only; ignored for volume). */
    showSequence?: boolean;
    /** Additional structures loaded into the same viewer (not cleared between). */
    extraStructures?: MolstarExtraStructure[];
  }>(),
  {
    format: "pdb",
    assetKind: "structure",
    isBinary: false,
    label: "",
    active: true,
    showLeftPanel: false,
    showSequence: true,
    extraStructures: () => [],
  },
);

const hostRef = ref<HTMLElement | null>(null);
const loading = ref(true);
const error = ref("");

let viewer: MolstarViewerInstance | null = null;
let resizeObserver: ResizeObserver | null = null;

const MAX_V3000_COMPAT_BYTES = 10 * 1024 * 1024;
const V3000_SNIFF_BYTES = 4096;

function parseContentRangeTotal(header: string | null): number | null {
  const match = /\/(\d+)\s*$/.exec(header || "");
  return match ? Number(match[1]) : null;
}

async function resolveMolstarLoadUrl(asset: {
  url: string;
  format: string;
  isBinary: boolean;
}): Promise<{ loadUrl: string; tempBlobUrl: string | null }> {
  if (asset.isBinary || (asset.format !== "mol" && asset.format !== "sdf")) {
    return { loadUrl: asset.url, tempBlobUrl: null };
  }
  try {
    // Sniff the first 4 KB with Range to avoid double-fetching small .mol files and
    // to avoid buffering multi-dozen-MB V2000 SDF libraries into JS memory.
    const headRes = await apiFetch(asset.url, {
      auth: false,
      headers: { Range: `bytes=0-${V3000_SNIFF_BYTES - 1}` },
    });
    if (!headRes.ok) return { loadUrl: asset.url, tempBlobUrl: null };

    if (headRes.status === 200) {
      const cl = Number(headRes.headers.get("content-length") || 0);
      if (cl > MAX_V3000_COMPAT_BYTES) {
        void headRes.body?.cancel?.().catch(() => {});
        return { loadUrl: asset.url, tempBlobUrl: null };
      }
      const raw = await headRes.text();
      const body = convertV3000ToV2000(raw) ?? raw;
      const tempBlobUrl = URL.createObjectURL(new Blob([body], { type: "text/plain" }));
      return { loadUrl: tempBlobUrl, tempBlobUrl };
    }

    if (headRes.status === 206) {
      const headText = await headRes.text();
      const total = parseContentRangeTotal(headRes.headers.get("content-range"));
      const headBytes = new TextEncoder().encode(headText).byteLength;
      if (total !== null && headBytes >= total) {
        // Entire file already fetched in the sniff request; reuse via Blob URL (1 HTTP request total).
        const body = convertV3000ToV2000(headText) ?? headText;
        const tempBlobUrl = URL.createObjectURL(new Blob([body], { type: "text/plain" }));
        return { loadUrl: tempBlobUrl, tempBlobUrl };
      }
      const looksV3000 = isV3000Molfile(headText) || headText.includes("V3000");
      if (looksV3000 && (total === null || total <= MAX_V3000_COMPAT_BYTES)) {
        const fullRes = await apiFetch(asset.url, { auth: false });
        if (fullRes.ok) {
          const raw = await fullRes.text();
          const v2000 = convertV3000ToV2000(raw);
          if (v2000) {
            const tempBlobUrl = URL.createObjectURL(new Blob([v2000], { type: "text/plain" }));
            return { loadUrl: tempBlobUrl, tempBlobUrl };
          }
        }
      }
    }
  } catch {
    /* Fall back to letting Mol* load the original URL directly. */
  }
  return { loadUrl: asset.url, tempBlobUrl: null };
}

async function loadOneStructure(asset: {
  url: string;
  format: string;
  isBinary: boolean;
  label?: string;
}) {
  if (!viewer) return;
  const { loadUrl, tempBlobUrl } = await resolveMolstarLoadUrl(asset);
  try {
    await viewer.loadStructureFromUrl(loadUrl, asset.format, asset.isBinary, {
      label: asset.label || undefined,
    });
  } finally {
    if (tempBlobUrl) URL.revokeObjectURL(tempBlobUrl);
  }
}

async function loadAsset() {
  if (!viewer || !props.url) return;
  await viewer.plugin.clear();
  if (props.assetKind === "volume") {
    await viewer.loadVolumeFromUrl(
      {
        url: props.url,
        format: props.format,
        isBinary: props.isBinary,
      },
      DEFAULT_VOLUME_ISOVALUES,
      { entryId: props.label || undefined },
    );
    // Volumes + structure overlays: still allow extra structures after the map.
    for (const extra of props.extraStructures) {
      await loadOneStructure(extra);
    }
    return;
  }
  await loadOneStructure({
    url: props.url,
    format: props.format,
    isBinary: props.isBinary,
    label: props.label,
  });
  for (const extra of props.extraStructures) {
    await loadOneStructure(extra);
  }
}

/**
 * Mol* layout.setProps() only mutates state — it does NOT emit layout.events.updated.
 * Without that event, React Layout never re-renders (showControls / regionState stay invisible).
 * Viewer.handleResize() is the public way to emit the event; plugin.handleResize() only resizes canvas.
 */
function sequenceVisible(): boolean {
  return props.showSequence && props.assetKind !== "volume";
}

function applyLayout() {
  if (!viewer) return;
  viewer.plugin.layout.setProps({
    showControls: true,
    regionState: molstarLayoutRegionState({
      showLeftPanel: props.showLeftPanel,
      showSequence: sequenceVisible(),
    }),
  });
  viewer.handleResize();
}

async function initViewer() {
  if (!hostRef.value || viewer) return;

  loading.value = true;
  error.value = "";

  try {
    const molstar = await loadMolstar();
    viewer = await molstar.Viewer.create(hostRef.value, molstarViewerCreateOptions());

    applyLayout();
    await loadAsset();
    applyLayout();

    if (hostRef.value && typeof ResizeObserver !== "undefined") {
      resizeObserver = new ResizeObserver(() => {
        viewer?.plugin.handleResize();
      });
      resizeObserver.observe(hostRef.value);
    }
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : t("preview.loadFailed");
    if (/mol\*|molstar/i.test(error.value)) {
      error.value = t("preview.loadFailed");
    }
  } finally {
    loading.value = false;
  }
}

function disposeViewer() {
  resizeObserver?.disconnect();
  resizeObserver = null;
  viewer?.dispose();
  viewer = null;
}

function extrasKey(list: MolstarExtraStructure[]): string {
  return list.map((item) => `${item.url}|${item.format}|${item.label || ""}`).join(";");
}

onMounted(async () => {
  if (props.active) {
    await initViewer();
  }
});

watch(
  () => props.active,
  async (active) => {
    if (active && !viewer) {
      await initViewer();
    } else if (active && viewer) {
      viewer.handleResize();
    }
  },
);

watch(
  () =>
    [
      props.url,
      props.format,
      props.assetKind,
      props.isBinary,
      props.label,
      extrasKey(props.extraStructures),
    ] as const,
  async () => {
    if (!viewer) return;
    loading.value = true;
    error.value = "";
    try {
      await loadAsset();
      // Reloading structures must not force-open the Components panel.
      applyLayout();
    } catch (exc) {
      error.value = exc instanceof Error ? exc.message : t("preview.loadFailed");
      if (/mol\*|molstar/i.test(error.value)) {
        error.value = t("preview.loadFailed");
      }
    } finally {
      loading.value = false;
    }
  },
);

watch(
  () => [props.showLeftPanel, props.showSequence, props.assetKind] as const,
  () => {
    applyLayout();
  },
);

onUnmounted(() => {
  disposeViewer();
});
</script>

<template>
  <div class="structure-viewer">
    <SkeletonLoader
      v-if="loading"
      class="viewer-skeleton"
      layout="fill"
      :count="6"
      :label="t('common.loading')"
    />
    <div v-else-if="error" class="viewer-error">{{ error }}</div>
    <div ref="hostRef" class="viewer-host" :class="{ 'viewer-host-hidden': loading || error }" />
  </div>
</template>

<style scoped>
.structure-viewer {
  position: relative;
  width: 100%;
  min-height: 0;
  height: 100%;
  flex: 1;
}

.viewer-host {
  position: absolute;
  inset: 0;
  background: var(--bg, #fff);
}

.viewer-host-hidden {
  visibility: hidden;
}

.viewer-skeleton {
  position: absolute;
  inset: 0;
  z-index: 1;
}

.viewer-error {
  position: absolute;
  inset: 0;
  display: grid;
  place-items: center;
  padding: 16px;
  font-size: 13px;
  color: var(--err, #dc2626);
  text-align: center;
  background: var(--bg, #fff);
}

.viewer-host :deep(.msp-plugin),
.viewer-host :deep(.msp-layout-standard),
.viewer-host :deep(.msp-layout-expanded),
.viewer-host :deep(.msp-layout-region) {
  border: none !important;
  box-shadow: none !important;
}
/* 序列条可折行，限制高度以免挤掉 3D */
.viewer-host :deep(.msp-layout-top) {
  max-height: min(240px, 42%);
}
.viewer-host :deep(.msp-layout-top .msp-plugin-content) {
  overflow: auto;
}
</style>
