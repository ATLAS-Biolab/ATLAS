<template>
  <div class="feedback workflow-editor">
    <p class="feedback-prompt">{{ block.payload.prompt }}</p>
    <svg
      class="wf-svg"
      :viewBox="`0 0 ${wfWidth} ${wfHeight}`"
      :width="wfWidth"
      :height="wfHeight"
    >
      <defs>
        <marker id="wf-arrow" markerWidth="8" markerHeight="8" refX="6" refY="4" orient="auto">
          <path d="M0,0 L8,4 L0,8 z" fill="#94a3b8" />
        </marker>
      </defs>
      <path v-for="(e, i) in wfEdges" :key="`e${i}`" :d="edgePath(e)" class="wf-edge" />
      <g
        v-for="n in wfNodes"
        :key="n.id"
        :transform="`translate(${nodePos(n.id).x}, ${nodePos(n.id).y})`"
      >
        <rect width="160" height="40" rx="8" class="wf-node" :class="nodeStatusClass(n)" />
        <text x="80" y="25" text-anchor="middle" class="wf-label">{{ n.label }}</text>
      </g>
    </svg>
    <div v-if="!!block.payload.editable" class="wf-edit">
      <div class="wf-options">
        <label
          v-for="n in wfNodes"
          :key="n.id"
          class="wf-option"
          :class="{ checked: wfChosen.includes(n.id) }"
        >
          <input v-model="wfChosen" type="checkbox" :value="n.id" />
          <span>{{ n.label }}</span>
        </label>
      </div>
      <div class="fb-footer">
        <button
          type="button"
          class="fb-btn fb-btn-primary wf-submit"
          :disabled="wfChosen.length === 0"
          @click="submitWorkflow"
        >
          {{ block.payload.submit_label || t("chat.ui.submit") }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import { t } from "@/i18n";
import type { UiBlock } from "@/types/message";

export interface WfNode {
  id: string;
  label: string;
  kind?: string;
  status?: string;
}

export interface WfEdge {
  from: string;
  to: string;
  label?: string;
}

const props = defineProps<{
  block: UiBlock;
}>();

const emit = defineEmits<{
  feedback: [value: string];
}>();

const wfWidth = 240;
const wfNodeW = 160;
const wfNodeH = 40;
const wfRowH = 64;
const wfPad = 16;

const wfNodes = computed<WfNode[]>(() => {
  const ns = props.block.payload.nodes;
  return Array.isArray(ns) ? (ns as WfNode[]) : [];
});
const wfEdges = computed<WfEdge[]>(() => {
  const es = props.block.payload.edges;
  return Array.isArray(es) ? (es as WfEdge[]) : [];
});
const wfHeight = computed(() => wfPad * 2 + wfNodes.value.length * wfRowH);

function nodePos(id: string): { x: number; y: number; cx: number; cy: number } {
  const idx = wfNodes.value.findIndex((n) => n.id === id);
  const y = wfPad + Math.max(idx, 0) * wfRowH;
  return {
    x: (wfWidth - wfNodeW) / 2,
    y,
    cx: wfWidth / 2,
    cy: y + wfNodeH / 2,
  };
}

function edgePath(e: WfEdge): string {
  const a = nodePos(e.from);
  const b = nodePos(e.to);
  const sx = a.cx;
  const sy = a.y + wfNodeH;
  const tx = b.cx;
  const ty = b.y;
  const dy = ty - sy;
  // 反向边（指向更靠上的节点）走右侧绕行，避免与正向边重叠
  const bow = dy < 0 ? 70 : 0;
  const c1x = sx + bow;
  const c1y = sy + dy / 2;
  const c2x = tx + bow;
  const c2y = ty - dy / 2;
  return `M ${sx} ${sy} C ${c1x} ${c1y}, ${c2x} ${c2y}, ${tx} ${ty}`;
}

function nodeStatusClass(n: WfNode): string {
  return n.status ? `st-${n.status}` : "";
}

const wfChosen = ref<string[]>([]);
function submitWorkflow() {
  if (wfChosen.value.length === 0) return;
  const value = wfChosen.value.slice().sort().join(", ");
  emit("feedback", value);
  wfChosen.value = [];
}

defineExpose({
  wfNodes,
  wfEdges,
  wfChosen,
  submitWorkflow,
});
</script>

<style scoped>
.feedback.workflow-editor .wf-svg {
  width: 100%;
  max-width: 100%;
  background: var(--surface-2);
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
}
.feedback.workflow-editor .wf-edge {
  fill: none;
  stroke: var(--line-strong, #c9ccd3);
  stroke-width: 1.5;
  marker-end: url(#wf-arrow);
}
.feedback.workflow-editor .wf-node {
  fill: var(--bg, #fff);
  stroke: var(--line-strong, #c9ccd3);
  stroke-width: 1.5;
}
.feedback.workflow-editor .wf-node.st-done {
  fill: var(--surface-2);
  stroke: var(--ink-2, #3a3d44);
}
.feedback.workflow-editor .wf-node.st-running {
  fill: var(--surface-2);
  stroke: var(--ink, #0b0c0e);
}
.feedback.workflow-editor .wf-node.st-error {
  fill: var(--surface-2);
  stroke: var(--err, #dc2626);
}
.feedback.workflow-editor .wf-label {
  font-size: 12px;
  fill: var(--ink, #0b0c0e);
}
.feedback.workflow-editor .wf-edit {
  margin-top: 12px;
}
.feedback.workflow-editor .wf-options {
  display: grid;
  gap: 6px;
}
.feedback.workflow-editor .wf-option {
  display: flex;
  align-items: center;
  gap: 10px;
  margin: 0;
  padding: 9px 11px;
  border: 1px solid var(--line, #ebecf0);
  border-radius: 8px;
  background: transparent;
  cursor: pointer;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.feedback.workflow-editor .wf-option:hover {
  background: var(--surface-2);
  border-color: var(--line-2, #dfe1e6);
}
.feedback.workflow-editor .wf-option.checked {
  border-color: var(--line-2, #dfe1e6);
  background: var(--surface-2);
}
.feedback.workflow-editor .wf-option input {
  width: 15px;
  height: 15px;
  margin: 0;
  flex: none;
  accent-color: var(--ink, #0b0c0e);
  cursor: pointer;
}
.feedback.workflow-editor .wf-option span {
  font-size: 13.5px;
  font-weight: 450;
  color: var(--ink-2, #3a3d44);
  line-height: 1.4;
}
.feedback.workflow-editor .wf-option.checked span {
  color: var(--ink, #0b0c0e);
  font-weight: 500;
}
.feedback.workflow-editor .wf-submit:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}
</style>
