<template>
  <span class="draft-control">
    <button
      type="button"
      class="draft-button"
      :class="{ 'is-restorable': canRestore, 'is-loading': loading }"
      :disabled="disabled"
      :aria-label="label"
      :aria-busy="loading"
      :data-tooltip="label"
      @mousedown.prevent
      @click="activate"
    >
      <svg v-if="loading" class="draft-spinner" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="8" />
      </svg>
      <svg v-else-if="canRestore" class="draft-icon draft-icon--restore" viewBox="-109 -107 1238 1238" aria-hidden="true">
        <path d="M64 347.552L320 128v448z" />
        <path d="M265.472 896V784h377.824a200 200 0 1 0 0-400H240V272h403.296c172.32 0 312 139.68 312 312s-139.68 312-312 312H265.472z" />
      </svg>
      <svg v-else class="draft-icon" viewBox="-149 -149 1324 1324" aria-hidden="true">
        <defs>
          <linearGradient :id="gradientId" x1="0%" y1="100%" x2="100%" y2="0%">
            <stop offset="0%" class="draft-stop-blue" />
            <stop offset="50%" class="draft-stop-indigo" />
            <stop offset="100%" class="draft-stop-purple" />
          </linearGradient>
        </defs>
        <path :fill="`url(#${gradientId})`" d="M872.704 389.632a31.744 31.744 0 0 0 5.632-8.704l94.464-93.184a141.312 141.312 0 0 0 0-198.912L935.168 52.48a141.312 141.312 0 0 0-198.912 0l-93.184 93.184a31.744 31.744 0 0 0-8.704 5.632 31.744 31.744 0 0 0-5.632 8.704L52.48 736.256a140.8 140.8 0 0 0 0 198.912L88.832 972.8a141.312 141.312 0 0 0 198.912 0L864 395.264a31.744 31.744 0 0 0 8.704-5.632z m-82.176-281.6a64 64 0 0 1 90.368 0l36.352 36.352a64 64 0 0 1 0 90.368L844.8 307.2l-128-128zM233.472 917.248a64 64 0 0 1-90.368 0l-36.352-36.352a64 64 0 0 1 0-90.368L663.04 234.24l128 126.72z m39.168-768.512l49.664 17.92a28.928 28.928 0 0 1 17.664 17.408l18.432 49.664a18.944 18.944 0 0 0 17.92 12.8 19.456 19.456 0 0 0 18.176-12.8l17.92-49.664a27.904 27.904 0 0 1 17.408-17.408l49.664-17.92a19.456 19.456 0 0 0 12.8-18.176 18.944 18.944 0 0 0-12.8-17.92l-49.664-17.92a28.928 28.928 0 0 1-17.92-17.92l-17.92-49.664a19.456 19.456 0 0 0-18.176-12.544 19.2 19.2 0 0 0-17.92 12.544L339.968 76.8a30.208 30.208 0 0 1-17.664 17.664l-49.664 17.92a19.2 19.2 0 0 0-12.544 17.92 19.456 19.456 0 0 0 12.544 18.432z m102.4-58.112A67.328 67.328 0 0 0 416 130.56a67.84 67.84 0 0 0-40.192 40.192 68.096 68.096 0 0 0-39.936-40.192 67.072 67.072 0 0 0 39.936-39.936zM68.864 368.896l29.44 10.496a15.872 15.872 0 0 1 9.472 9.472l10.496 29.44a12.8 12.8 0 0 0 24.064 0l11.264-29.44a15.104 15.104 0 0 1 9.472-9.472l29.44-10.496a12.8 12.8 0 0 0 0-24.064l-29.44-10.752a14.592 14.592 0 0 1-9.472-9.472l-10.752-29.44a13.312 13.312 0 0 0-24.064 0l-10.496 29.44a15.872 15.872 0 0 1-9.472 9.472l-29.44 10.752a12.8 12.8 0 0 0 0 24.064z m61.44-32a41.984 41.984 0 0 0 19.968 19.968 40.96 40.96 0 0 0-19.968 19.968 39.936 39.936 0 0 0-19.968-19.968 40.96 40.96 0 0 0 19.968-19.968zM993.536 834.56l-73.728-25.6a52.736 52.736 0 0 1-31.744-31.744l-25.6-73.728a19.2 19.2 0 0 0-36.096 0l-25.6 73.728A52.736 52.736 0 0 1 768 807.936l-73.728 25.6a19.456 19.456 0 0 0-12.8 18.176 18.944 18.944 0 0 0 12.8 17.92l73.728 25.6a52.736 52.736 0 0 1 31.744 31.744l25.6 73.984a19.2 19.2 0 0 0 36.096 0l25.6-73.984a52.736 52.736 0 0 1 31.744-31.744l73.728-25.6a18.944 18.944 0 0 0 12.8-17.92 19.456 19.456 0 0 0-11.776-17.152z m-86.784 25.6a90.624 90.624 0 0 0-54.784 54.784l-8.704 23.808-8.448-23.808a90.624 90.624 0 0 0-54.784-54.784l-23.808-8.448 23.808-8.704a90.624 90.624 0 0 0 54.784-54.784l8.448-23.808 8.704 23.808a90.624 90.624 0 0 0 54.784 56.576l23.808 8.704z" />
      </svg>
    </button>
    <span class="draft-announcement" role="status">{{ loading ? t('chat.composer.enhance.loading') : '' }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed, useId } from "vue";
import { t } from "@/i18n";

const gradientId = `draft-polish-${useId()}`;
const props = defineProps<{ loading: boolean; canRestore: boolean; disabled: boolean }>();
const emit = defineEmits<{ enhance: []; restore: []; cancel: [] }>();
const label = computed(() => t(`chat.composer.enhance.${props.loading ? 'cancel' : props.canRestore ? 'undo' : 'button'}`));
function activate() {
  if (props.loading) emit('cancel');
  else if (props.canRestore) emit('restore');
  else emit('enhance');
}
</script>

<style scoped>
.draft-control { position: relative; display: inline-flex; flex: none; }
.draft-button {
  position: relative; display: inline-flex; align-items: center; justify-content: center;
  width: 32px; height: 32px; padding: 8px; border: 0; border-radius: 50%;
  color: var(--muted); background: transparent; cursor: pointer;
  transition: color 160ms ease, background-color 160ms ease;
}
.draft-button:not(:disabled):hover { color: var(--ink); background: var(--blue-soft); }
.draft-button.is-restorable { color: var(--ink-2, var(--ink)); background: var(--bg); }
.draft-button.is-restorable:hover { background: var(--line); }
.draft-stop-blue { stop-color: var(--ai-polish-blue); }
.draft-stop-indigo { stop-color: var(--ai-polish-indigo); }
.draft-stop-purple { stop-color: var(--ai-polish-purple); }
.draft-button:focus-visible { outline: 2px solid var(--blue); outline-offset: 3px; }
.draft-button:disabled { opacity: .35; cursor: default; }
.draft-icon { width: 16px; height: 16px; fill: currentColor; flex: none; }
.draft-icon--restore { width: 16px; height: 16px; }
.draft-button::after {
  content: attr(data-tooltip); position: absolute; left: 50%; bottom: calc(100% + 10px);
  transform: translateX(-50%); padding: 7px 10px; border-radius: 8px;
  background: var(--ink); color: var(--bg); font-size: 12px; line-height: 1.4;
  white-space: nowrap; pointer-events: none; opacity: 0; z-index: 30;
  transition: opacity 120ms ease;
}
.draft-button:not(:disabled):hover::after, .draft-button:focus-visible::after { opacity: 1; transition-delay: 200ms; }
.draft-spinner { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.75; stroke-linecap: round; stroke-dasharray: 36 16; animation: draft-spin .8s linear infinite; }
.draft-announcement { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
@keyframes draft-spin { to { transform: rotate(360deg); } }
@media (max-width: 640px) { .draft-button { width: 44px; height: 44px; } }
@media (prefers-reduced-motion: reduce) { .draft-button, .draft-button::after { transition: none; } .draft-spinner { animation: none; } }
</style>
