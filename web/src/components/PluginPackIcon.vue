<template>
  <img
    v-if="blobUrl && !failed"
    class="pack-icon"
    :src="blobUrl"
    alt=""
    @error="failed = true"
  />
  <AtlasIcon v-else :name="fallback" :size="size" />
</template>

<script setup lang="ts">
import { onBeforeUnmount, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { apiFetch } from "@/api/client";

const props = withDefaults(
  defineProps<{
    src?: string | null;
    fallback?: string;
    size?: "sm" | "lg";
  }>(),
  { fallback: "i-mcp", size: "sm" },
);

const blobUrl = ref<string | null>(null);
const failed = ref(false);

function revoke(): void {
  if (blobUrl.value) {
    URL.revokeObjectURL(blobUrl.value);
    blobUrl.value = null;
  }
}

watch(
  () => props.src,
  async (url) => {
    revoke();
    failed.value = false;
    if (!url) return;
    try {
      const res = await apiFetch(url);
      const type = res.headers.get("content-type") || "";
      if (!res.ok || !type.startsWith("image/")) {
        failed.value = true;
        return;
      }
      const blob = await res.blob();
      blobUrl.value = URL.createObjectURL(blob);
    } catch {
      failed.value = true;
    }
  },
  { immediate: true },
);

onBeforeUnmount(revoke);
</script>

<style scoped>
.pack-icon {
  display: block;
  width: 1.25rem;
  height: 1.25rem;
  object-fit: contain;
}
</style>
