<template>
  <span
    class="ft-glyph"
    :class="[`ft-${info.tone}`, { 'has-badge': showBadge, compact, 'is-lg': size === 'lg' }]"
    :title="titleAttr"
  >
    <img v-if="artwork" class="ft-art" :src="artwork" alt="" aria-hidden="true" />
    <AtlasIcon v-else :name="info.name" :size="size === 'lg' ? 'lg' : 'sm'" />
    <span v-if="showBadge" class="ft-badge">{{ badge }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import { fileTypeArtwork, fileTypeBadge, fileTypeIcon } from "@/lib/fileTypeIcon";

const props = defineProps<{
  filename: string;
  compact?: boolean;
  size?: "md" | "lg";
}>();

const info = computed(() => fileTypeIcon(props.filename));
const artwork = computed(() => fileTypeArtwork(props.filename));
const badge = computed(() => fileTypeBadge(props.filename));
const artworkWithoutLabel = new Set(["i-mol", "i-flask", "i-code", "i-layers", "i-video", "i-audio", "i-archive"]);
const showBadge = computed(
  () =>
    props.size === "lg" &&
    Boolean(badge.value) &&
    !props.compact &&
    (!artwork.value || artworkWithoutLabel.has(info.value.name)),
);
const titleAttr = computed(() => {
  const ext = props.filename.includes(".")
    ? props.filename.slice(props.filename.lastIndexOf(".") + 1).toUpperCase()
    : "";
  return ext || undefined;
});
</script>

<style scoped>
.ft-glyph {
  position: relative;
  width: 20px;
  height: 20px;
  flex: none;
  display: grid;
  place-items: center;
  color: var(--atlas-fg-muted);
}
.ft-glyph :deep(.ico) {
  width: 18px;
  height: 18px;
}
.ft-art {
  width: 20px;
  height: 20px;
  object-fit: contain;
}
.ft-glyph.compact {
  width: 16px;
  height: 16px;
}
.ft-glyph.compact :deep(.ico) {
  width: 14px;
  height: 14px;
}
.ft-glyph.compact .ft-art {
  width: 16px;
  height: 16px;
}
.ft-glyph.is-lg {
  width: 36px;
  height: 36px;
}
.ft-glyph.is-lg :deep(.ico) {
  width: 28px;
  height: 28px;
}
.ft-glyph.is-lg .ft-art {
  width: 36px;
  height: 36px;
}
.ft-glyph.is-lg .ft-badge {
  right: -2px;
  bottom: -2px;
  min-width: 20px;
  padding: 1px 4px;
  border-radius: 4px;
  font-size: 9px;
}
.ft-badge {
  position: absolute;
  right: -0.2rem;
  bottom: -0.15rem;
  min-width: 1.05rem;
  padding: 0 0.16rem;
  border-radius: 3px;
  font-size: 0.52rem;
  font-weight: 800;
  line-height: 1.15;
  letter-spacing: 0.01em;
  color: #fff;
  background: currentColor;
  box-shadow: 0 0 0 1px var(--bg, #fff);
  pointer-events: none;
  /* text stays white on colored badge */
  -webkit-text-fill-color: #fff;
  mix-blend-mode: normal;
}
/* Badge uses tone color as background via currentColor on parent; force badge bg. */
.ft-glyph.has-badge {
  overflow: visible;
}
.ft-doc {
  color: #5b6b8c;
}
.ft-pdf {
  color: #d64545;
}
.ft-word {
  color: #2b6cb0;
}
.ft-excel {
  color: #2f855a;
}
.ft-ppt {
  color: #c05621;
}
.ft-image {
  color: #805ad5;
}
.ft-code {
  color: #3182ce;
}
.ft-data {
  color: #718096;
}
.ft-media {
  color: #d53f8c;
}
.ft-web {
  color: #319795;
}
.ft-science {
  color: #38a169;
}
.ft-archive {
  color: #dd6b20;
}
.ft-neutral {
  color: var(--atlas-fg-muted);
}

/* Paint badge background from tone; keep label white. */
.ft-badge {
  color: #fff !important;
  -webkit-text-fill-color: #fff !important;
}
.ft-doc .ft-badge {
  background: #5b6b8c;
}
.ft-pdf .ft-badge {
  background: #d64545;
}
.ft-word .ft-badge {
  background: #2b6cb0;
}
.ft-excel .ft-badge {
  background: #2f855a;
}
.ft-ppt .ft-badge {
  background: #c05621;
}
.ft-image .ft-badge {
  background: #805ad5;
}
.ft-code .ft-badge {
  background: #3182ce;
}
.ft-data .ft-badge {
  background: #718096;
}
.ft-media .ft-badge {
  background: #d53f8c;
}
.ft-web .ft-badge {
  background: #319795;
}
.ft-science .ft-badge {
  background: #38a169;
}
.ft-archive .ft-badge {
  background: #dd6b20;
}
</style>
