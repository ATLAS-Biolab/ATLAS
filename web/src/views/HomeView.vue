<template>
  <div
    ref="rootRef"
    class="atlas-landing"
    :class="{ 'is-dark': isDark, 'is-scrolled': scrolled, 'is-ready': ready }"
  >
    <header class="top">
      <a class="top-brand" href="#top" @click.prevent="scrollTop">
        <img class="top-logo" :src="logoSrc" alt="ATLAS" decoding="async" />
      </a>
      <div class="top-actions">
        <button
          type="button"
          class="ghost-btn theme-btn"
          :aria-label="t(isDark ? 'portal.home.themeToLight' : 'portal.home.themeToDark')"
          :title="t(isDark ? 'portal.home.themeToLight' : 'portal.home.themeToDark')"
          @click="toggleTheme"
        >
          <Transition name="theme-swap" mode="out-in">
            <AtlasIcon :key="isDark ? 'sun' : 'moon'" :name="isDark ? 'i-sun' : 'i-moon'" size="sm" />
          </Transition>
        </button>
        <div class="lang-wrap" ref="langWrapRef">
          <button
            type="button"
            class="ghost-btn"
            :aria-label="t('common.language')"
            :aria-expanded="langOpen"
            @click="langOpen = !langOpen"
          >
            <AtlasIcon name="i-locale" size="sm" />
            {{ LOCALE_NAMES[locale] }}
          </button>
          <ul v-if="langOpen" class="lang-menu" role="menu">
            <li v-for="opt in localePreferenceOptions()" :key="opt.value">
              <button
                type="button"
                role="menuitem"
                :class="{ active: opt.value === preference }"
                @click="pickLocale(opt.value)"
              >
                {{ opt.label }}
              </button>
            </li>
          </ul>
        </div>
        <button v-if="signedIn" type="button" class="ghost-btn" @click="enterWorkspace">
          {{ t("portal.home.enterWorkspace") }}
        </button>
        <button type="button" class="solid-btn" @click="goAuth">
          {{ signedIn ? t("portal.home.openChat") : t("portal.home.signIn") }}
        </button>
      </div>
    </header>

    <main>
      <section id="top" class="hero">
        <div class="hero-bg" aria-hidden="true" />
        <HomeDotField :dark="isDark" />
        <HomeSplitText tag="h1" class="headline" :text="t('portal.home.headline')" hover />
        <p class="lead">{{ t("portal.home.lead") }}</p>

        <form class="home-composer" @submit.prevent="submitPrompt()">
          <label class="sr-only" for="home-prompt">{{ t("portal.home.composerLabel") }}</label>
          <div class="composer-box">
            <textarea
              id="home-prompt"
              ref="promptRef"
              v-model="prompt"
              class="composer-textarea"
              rows="3"
              @keydown="onPromptKey"
              @input="autosize"
            />
            <div class="composer-bar">
              <span class="composer-spacer" />
              <button
                type="submit"
                class="send"
                :disabled="!canSubmit"
                :aria-label="t('portal.home.send')"
              >
                <AtlasIcon name="i-paper-plane" class="send-ic" />
              </button>
            </div>
          </div>
        </form>

        <div class="chips" role="list">
          <button
            v-for="chip in chips"
            :key="chip"
            type="button"
            role="listitem"
            class="chip"
            @click="submitPrompt(t(chip))"
          >
            {{ t(chip) }}
          </button>
        </div>
      </section>

      <section id="toolbox" class="section toolbox">
        <header class="section-head" data-reveal>
          <h2>{{ t("portal.home.toolboxTitle") }}</h2>
        </header>
        <div class="tool-grid">
          <article
            v-for="(item, index) in toolbox"
            :key="item.title"
            v-tilt="6"
            class="tool-card"
            :style="{ '--k': index }"
            data-reveal
          >
            <span class="tool-n">{{ String(index + 1).padStart(2, "0") }}</span>
            <h3>{{ t(item.title) }}</h3>
            <p>{{ t(item.body) }}</p>
          </article>
        </div>
      </section>

      <section class="cta">
        <HomeSplitText data-reveal tag="h2" class="cta-title" :text="t('portal.home.ctaTitle')" hover />
        <button
          v-magnetic
          type="button"
          class="solid-btn large"
          data-reveal
          style="--k: 1"
          @click="openNewChat()"
        >
          {{ t("portal.home.openChat") }}
          <AtlasIcon name="i-arrow-ur" size="sm" />
        </button>
      </section>
    </main>

    <footer class="foot">
      <div class="foot-brand">
        <p>{{ t("portal.home.footer", { year: new Date().getFullYear() }) }}</p>
      </div>
    </footer>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onMounted, onUnmounted, ref } from "vue";
import { useRouter } from "vue-router";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import HomeDotField from "@/components/home/HomeDotField.vue";
import HomeSplitText from "@/components/home/HomeSplitText.vue";
import { vMagnetic, vTilt } from "@/components/home/homeMotion";
import { useScrollReveal } from "@/composables/useScrollReveal";
import { resolvedTheme, useThemePreferences } from "@/composables/useThemePreferences";
import { stashHomeHandoff } from "@/lib/homeDraft";
import { useAuthStore } from "@/stores/auth";
import {
  LOCALE_NAMES,
  localePreferenceOptions,
  t,
  useLocalePreference,
  type LocalePreference,
} from "@/i18n";

const chips = [
  "portal.home.chipResearch",
  "portal.home.chipData",
  "portal.home.chipReview",
] as const;

const toolbox = [
  { title: "portal.home.projectTitle", body: "portal.home.projectBody" },
  { title: "portal.home.filesTitle", body: "portal.home.filesBody" },
  { title: "portal.home.skillsTitle", body: "portal.home.skillsBody" },
] as const;

const router = useRouter();
const auth = useAuthStore();
const { locale, preference, setPreference } = useLocalePreference();
const { setMode: setThemeMode } = useThemePreferences();
const { rootRef } = useScrollReveal();

const isDark = computed(() => resolvedTheme.value === "dark");
const signedIn = computed(() => Boolean(auth.authSessionId));
const logoSrc = computed(() => (isDark.value ? "/logo-dark.png" : "/logo.png"));

const prompt = ref("");
const promptRef = ref<HTMLTextAreaElement | null>(null);
const langOpen = ref(false);
const langWrapRef = ref<HTMLElement | null>(null);
const scrolled = ref(false);
const ready = ref(false);
const canSubmit = computed(() => Boolean(prompt.value.trim()));

/** 首页输入一律进个人助手线程，面板模式也不例外。 */
function chatPath(): string {
  return "/assistant";
}

function pickLocale(next: LocalePreference) {
  setPreference(next);
  langOpen.value = false;
}

function onDocPointer(event: Event) {
  const target = event.target as Node | null;
  if (!langOpen.value || !target) return;
  if (langWrapRef.value?.contains(target)) return;
  langOpen.value = false;
}

function onScroll() {
  scrolled.value = window.scrollY > 12;
}

function scrollTop() {
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function autosize() {
  const el = promptRef.value;
  if (!el) return;
  el.style.height = "auto";
  el.style.height = `${Math.min(Math.max(el.scrollHeight, 84), 220)}px`;
}

function onPromptKey(event: KeyboardEvent) {
  if (event.key !== "Enter" || event.shiftKey || event.isComposing) return;
  event.preventDefault();
  void submitPrompt();
}

async function openNewChat(draft = "") {
  stashHomeHandoff(draft);
  if (signedIn.value) {
    await router.push(chatPath());
    return;
  }
  await router.push({ path: "/login", query: { next: chatPath() } });
}

async function submitPrompt(text?: string) {
  const value = (text ?? prompt.value).trim();
  if (!value) return;
  await openNewChat(value);
}

function toggleTheme() {
  setThemeMode(isDark.value ? "light" : "dark");
}

function enterWorkspace() {
  void router.push("/projects");
}

function goAuth() {
  if (signedIn.value) {
    void openNewChat();
    return;
  }
  void router.push("/login");
}

onMounted(() => {
  window.addEventListener("pointerdown", onDocPointer, true);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();
  ready.value = true;
  void nextTick(autosize);
});

onUnmounted(() => {
  window.removeEventListener("pointerdown", onDocPointer, true);
  window.removeEventListener("scroll", onScroll);
});
</script>

<style src="../styles/design/home-landing.css"></style>
