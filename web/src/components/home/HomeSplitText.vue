<script setup lang="ts">
import { computed, onBeforeUnmount, ref } from "vue";

type Glyph = { text: string; index: number };
type Word = { glyphs: Glyph[]; space: boolean };

const props = withDefaults(defineProps<{ text: string; tag?: string; hover?: boolean }>(), {
  tag: "span",
  hover: false,
});

const CJK = /[\u4e00-\u9fff]/;
const CJK_PUNCT = /[\u3000-\u303f\uff00-\uffef]/;

function split(text: string): { words: Word[]; count: number } {
  const words: Word[] = [];
  let index = 0;
  for (const token of text.split(/(\s+)/)) {
    if (!token) continue;
    if (/^\s+$/.test(token)) {
      words.push({ glyphs: [], space: true });
      continue;
    }
    // 中文按分句成组（到标点为止），避免标题在词中间折行
    let group: Glyph[] = [];
    let cjkRun = false;
    const flush = () => {
      if (group.length) words.push({ glyphs: group, space: false });
      group = [];
    };
    for (const ch of Array.from(token)) {
      const glyph = { text: ch, index: index++ };
      if (CJK_PUNCT.test(ch)) {
        if (group.length) group.push(glyph);
        else if (words.length) words[words.length - 1].glyphs.push(glyph);
        else group.push(glyph);
        flush();
        cjkRun = false;
      } else {
        const isCjk = CJK.test(ch);
        if (group.length && isCjk !== cjkRun) flush();
        cjkRun = isCjk;
        group.push(glyph);
      }
    }
    flush();
  }
  return { words, count: index };
}

const parts = computed(() => split(props.text));

// 光标处的蓝色光斑：每个字按光标相对自身的位置取渐变圆心，光斑可同时覆盖相邻字的局部
const rootRef = ref<HTMLElement | null>(null);
const lit = ref(false);
let frame = 0;

function onMove(event: PointerEvent) {
  lit.value = true;
  const { clientX, clientY } = event;
  cancelAnimationFrame(frame);
  frame = requestAnimationFrame(() => {
    for (const el of rootRef.value?.querySelectorAll<HTMLElement>(".glyph") ?? []) {
      const r = el.getBoundingClientRect();
      el.style.setProperty("--gx", `${clientX - r.left}px`);
      el.style.setProperty("--gy", `${clientY - r.top}px`);
    }
  });
}

function onLeave() {
  lit.value = false;
}

onBeforeUnmount(() => cancelAnimationFrame(frame));
</script>

<template>
  <component
    :is="tag"
    ref="rootRef"
    class="split"
    :class="{ 'split--hover': hover, 'is-lit': hover && lit }"
    :style="{ '--n': parts.count }"
    :aria-label="text"
    @pointermove="hover && onMove($event)"
    @pointerleave="onLeave"
  >
    <template v-for="(word, w) in parts.words" :key="w">
      <span v-if="!word.space" class="word" aria-hidden="true">
        <span
          v-for="glyph in word.glyphs"
          :key="glyph.index"
          class="glyph"
          :data-ch="glyph.text"
          :style="{ '--i': glyph.index }"
        >{{ glyph.text }}</span>
      </span>
      <template v-else>{{ " " }}</template>
    </template>
  </component>
</template>
