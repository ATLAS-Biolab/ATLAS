<script setup lang="ts">
import { computed, ref, watch } from "vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import StatusMorphIcon from "@/components/common/StatusMorphIcon.vue";
import {
  generateComputeHostKey,
  probeComputeHost,
  upgradeComputeHostToKey,
  type ResourceBinding,
} from "@/composables/useResourceCatalog";
import { useToast } from "@/composables/useToast";
import { t, tEnum } from "@/i18n";
import {
  buildInstallCommand,
  hostAuthType,
  hostConfig,
  hostEndpoint,
  hostHardwareChips,
  hostProbe,
} from "@/lib/computeHostFormat";

const props = defineProps<{
  resource: ResourceBinding | null;
  readonly?: boolean;
}>();

const emit = defineEmits<{
  close: [];
  updated: [resource: ResourceBinding];
  edit: [resource: ResourceBinding];
  delete: [resource: ResourceBinding];
}>();

const toast = useToast();
const probeState = ref<"idle" | "loading" | "success" | "error">("idle");
const keyState = ref<"idle" | "loading" | "success" | "error">("idle");
const copyCmdState = ref<"idle" | "success">("idle");
const pendingFingerprint = ref<string | null>(null);

watch(
  () => props.resource?.id,
  () => {
    probeState.value = "idle";
    keyState.value = "idle";
    pendingFingerprint.value = null;
  },
);

const cfg = computed(() => (props.resource ? hostConfig(props.resource) : {}));
const authType = computed(() => (props.resource ? hostAuthType(props.resource) : "generated_key"));
const probe = computed(() => (props.resource ? hostProbe(props.resource) : null));
const hardware = computed(() => (props.resource ? hostHardwareChips(props.resource) : []));
const publicKey = computed(() => String(cfg.value.public_key || ""));
const hostKeyFp = computed(() => String(cfg.value.host_key_fingerprint || ""));
const installCmd = computed(() => (publicKey.value ? buildInstallCommand(publicKey.value) : ""));

const authLabel = computed(() => {
  if (authType.value === "password") return t("portal.computeHosts.authPassword");
  if (authType.value === "private_key") return t("portal.computeHosts.authPrivateKey");
  return t("portal.computeHosts.authGenerated");
});

async function copyCmd() {
  if (!installCmd.value) return;
  try {
    await navigator.clipboard.writeText(installCmd.value);
    copyCmdState.value = "success";
    toast.success(t("resources.computeHost.copied"));
    setTimeout(() => {
      copyCmdState.value = "idle";
    }, 1500);
  } catch {
    toast.danger(t("resources.computeHost.copyFailed"));
  }
}

async function onProbe(trustOnFirstUse: boolean) {
  if (!props.resource) return;
  probeState.value = "loading";
  try {
    const res = await probeComputeHost(props.resource.id, { trustOnFirstUse });
    pendingFingerprint.value = null;
    probeState.value = "success";
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.probeOk"));
    setTimeout(() => {
      if (probeState.value === "success") probeState.value = "idle";
    }, 2000);
  } catch (exc) {
    const typed = exc as Error & { code?: string; observedFingerprint?: string };
    if (typed.code === "host_key_untrusted" && typed.observedFingerprint) {
      pendingFingerprint.value = typed.observedFingerprint;
      probeState.value = "idle";
    } else {
      probeState.value = "error";
      toast.danger(typed.message || String(exc));
    }
  }
}

async function onRotateOrGenerateKey() {
  if (!props.resource) return;
  keyState.value = "loading";
  try {
    const res = await generateComputeHostKey(props.resource.id);
    keyState.value = "success";
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.keyGenerated"));
    setTimeout(() => {
      if (keyState.value === "success") keyState.value = "idle";
    }, 1800);
  } catch (exc) {
    keyState.value = "error";
    toast.danger(exc instanceof Error ? exc.message : String(exc));
  }
}

async function onUpgradeToKey() {
  if (!props.resource) return;
  keyState.value = "loading";
  try {
    const res = await upgradeComputeHostToKey(props.resource.id);
    keyState.value = "success";
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.upgradedToKey"));
    setTimeout(() => {
      if (keyState.value === "success") keyState.value = "idle";
    }, 1800);
  } catch (exc) {
    keyState.value = "error";
    toast.danger(exc instanceof Error ? exc.message : String(exc));
  }
}
</script>

<template>
  <Teleport to="body">
    <Transition name="drawer">
      <div v-if="resource" class="drawer-backdrop atlas-controls" @mousedown.self="$emit('close')">
        <aside class="drawer-panel" role="dialog" aria-modal="true">
          <header class="drawer-head">
            <div class="drawer-title-group">
              <span
                class="dot"
                :class="{
                  ok: resource.health_status === 'ok',
                  warn: resource.health_status === 'degraded',
                  err: resource.health_status === 'error',
                }"
              />
              <h2>{{ resource.name }}</h2>
            </div>
            <button type="button" class="icon-close" :aria-label="t('common.close')" @click="$emit('close')">
              <AtlasIcon name="i-x" size="sm" />
            </button>
          </header>

          <div class="drawer-body">
            <section class="kv-section">
              <div class="kv-row">
                <span class="kv-label">{{ t("portal.computeHosts.colConn") }}</span>
                <code class="kv-val mono">{{ hostEndpoint(resource) }}</code>
              </div>

              <div class="kv-row">
                <span class="kv-label">{{ t("portal.computeHosts.colStatus") }}</span>
                <div class="kv-val kv-inline">
                  <span class="status-text" :class="`is-${resource.health_status}`">
                    {{ tEnum("enums.health", resource.health_status) }}
                  </span>
                  <button
                    v-if="!readonly"
                    type="button"
                    class="btn sm pill"
                    :disabled="probeState === 'loading'"
                    @click="onProbe(false)"
                  >
                    <StatusMorphIcon v-if="probeState !== 'idle'" :state="probeState" :size="13" />
                    <AtlasIcon v-else name="i-refresh" size="sm" />
                    {{ t("portal.computeHosts.testConn") }}
                  </button>
                </div>
              </div>

              <div class="kv-row">
                <span class="kv-label">{{ t("portal.computeHosts.colSpecs") }}</span>
                <div v-if="hardware.length" class="kv-val kv-chips">
                  <span v-for="chip in hardware" :key="chip" class="spec-chip">{{ chip }}</span>
                  <span v-if="probe?.disk_free_gb" class="spec-chip">
                    {{ Math.round(probe.disk_free_gb) }}G free
                  </span>
                </div>
                <span v-else class="kv-val muted">—</span>
              </div>
            </section>

            <div v-if="!readonly && pendingFingerprint" class="tofu-bar">
              <div class="tofu-fp">
                <AtlasIcon name="i-shield" size="sm" />
                <code class="mono">{{ pendingFingerprint }}</code>
              </div>
              <button
                type="button"
                class="btn sm primary pill"
                :disabled="probeState === 'loading'"
                @click="onProbe(true)"
              >
                {{ t("portal.computeHosts.trustFinger") }}
              </button>
            </div>

            <section class="kv-section">
              <div class="kv-row">
                <span class="kv-label">{{ t("portal.computeHosts.fieldAuth") }}</span>
                <div class="kv-val kv-inline">
                  <span>{{ authLabel }}</span>
                  <template v-if="!readonly">
                    <button
                      v-if="authType === 'password'"
                      type="button"
                      class="btn sm pill"
                      :disabled="keyState === 'loading'"
                      @click="onUpgradeToKey"
                    >
                      <StatusMorphIcon v-if="keyState !== 'idle'" :state="keyState" :size="13" />
                      {{ t("resources.computeHost.upgradeToKey") }}
                    </button>
                    <button
                      v-else
                      type="button"
                      class="btn sm ghost pill"
                      :disabled="keyState === 'loading'"
                      @click="onRotateOrGenerateKey"
                    >
                      <StatusMorphIcon v-if="keyState !== 'idle'" :state="keyState" :size="13" />
                      {{ publicKey ? t("portal.computeHosts.rotateKey") : t("resources.computeHost.generateKey") }}
                    </button>
                  </template>
                </div>
              </div>

              <div class="kv-row">
                <span class="kv-label">{{ t("portal.computeHosts.hostKey") }}</span>
                <code v-if="hostKeyFp" class="kv-val mono truncate" :title="hostKeyFp">{{ hostKeyFp }}</code>
                <span v-else class="kv-val muted">{{ t("resources.computeHost.hostKeyUnpinned") }}</span>
              </div>

              <div v-if="!readonly && installCmd" class="cmd-block">
                <div class="cmd-head">
                  <span class="kv-label">~/.ssh/authorized_keys</span>
                  <button type="button" class="btn sm pill" @click="copyCmd">
                    <StatusMorphIcon v-if="copyCmdState === 'success'" state="success" :size="13" />
                    <AtlasIcon v-else name="i-copy" size="sm" />
                    {{ copyCmdState === "success" ? t("resources.computeHost.copied") : t("portal.computeHosts.copyCmd") }}
                  </button>
                </div>
                <pre class="cmd-pre mono">{{ installCmd }}</pre>
              </div>
            </section>
          </div>

          <footer v-if="!readonly" class="drawer-foot">
            <button type="button" class="btn danger ghost pill" @click="$emit('delete', resource)">
              <AtlasIcon name="i-trash" size="sm" />
              {{ t("common.delete") }}
            </button>
            <button type="button" class="btn pill" @click="$emit('edit', resource)">
              <AtlasIcon name="i-pencil" size="sm" />
              {{ t("common.edit") }}
            </button>
          </footer>
        </aside>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.drawer-backdrop {
  position: fixed;
  inset: 0;
  z-index: 90;
  background: rgba(11, 12, 14, 0.24);
  backdrop-filter: blur(2px);
  display: flex;
  justify-content: flex-end;
}

.drawer-panel {
  width: min(100vw, 440px);
  height: 100%;
  background: var(--bg);
  border-left: 1px solid var(--line);
  box-shadow: var(--shadow-lg);
  display: flex;
  flex-direction: column;
}

.drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 20px;
  border-bottom: 1px solid var(--line);
}

.drawer-title-group {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}

.drawer-title-group h2 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  letter-spacing: var(--track-tight);
  color: var(--ink);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
  background: var(--muted-2);
}
.dot.ok {
  background: var(--ok);
}
.dot.warn {
  background: var(--warn);
}
.dot.err {
  background: var(--err);
}

.icon-close {
  width: 30px;
  height: 30px;
  border-radius: var(--r-pill);
  border: 0;
  background: transparent;
  color: var(--muted);
  display: grid;
  place-items: center;
  cursor: pointer;
}
.icon-close:hover {
  background: var(--surface-2);
  color: var(--ink);
}

.drawer-body {
  flex: 1;
  overflow-y: auto;
  padding: 16px 20px;
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.kv-section {
  border: 1px solid var(--line);
  border-radius: var(--r-xl);
  background: var(--bg);
  overflow: hidden;
}

.kv-row {
  display: grid;
  grid-template-columns: 88px minmax(0, 1fr);
  align-items: center;
  gap: 12px;
  padding: 12px 16px;
  border-bottom: 1px solid var(--line);
  font-size: 13px;
}
.kv-row:last-child {
  border-bottom: 0;
}

.kv-label {
  font-size: 12.5px;
  color: var(--muted);
}

.kv-val {
  color: var(--ink);
  min-width: 0;
  justify-self: end;
  text-align: right;
}

.kv-inline {
  display: inline-flex;
  align-items: center;
  gap: 8px;
}

.kv-chips {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 5px;
}

.spec-chip {
  font-size: 11.5px;
  padding: 2px 8px;
  border-radius: var(--r-pill);
  background: var(--surface-2);
  color: var(--ink-2);
}

.mono {
  font-family: var(--mono);
  font-size: 12px;
}
.truncate {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}
.muted {
  color: var(--muted-2);
}

.status-text.is-ok {
  color: var(--ok);
}
.status-text.is-degraded {
  color: var(--warn);
}
.status-text.is-error {
  color: var(--err);
}

.tofu-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 10px 14px;
  border-radius: var(--r-lg);
  background: var(--warn-soft);
  border: 1px solid color-mix(in srgb, var(--warn) 24%, transparent);
}
.tofu-fp {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--warn);
  min-width: 0;
}
.tofu-fp code {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.cmd-block {
  padding: 12px 16px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.cmd-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}
.cmd-pre {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--r-lg);
  background: var(--surface-2);
  color: var(--ink-2);
  white-space: pre-wrap;
  word-break: break-all;
  line-height: 1.5;
  max-height: 96px;
  overflow: auto;
}

.drawer-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 20px;
  border-top: 1px solid var(--line);
}

.drawer-enter-active,
.drawer-leave-active {
  transition: opacity 180ms ease;
}
.drawer-enter-active .drawer-panel,
.drawer-leave-active .drawer-panel {
  transition: transform 220ms cubic-bezier(0.22, 1, 0.36, 1);
}
.drawer-enter-from,
.drawer-leave-to {
  opacity: 0;
}
.drawer-enter-from .drawer-panel,
.drawer-leave-to .drawer-panel {
  transform: translateX(100%);
}
</style>
