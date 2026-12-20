<template>
  <div class="compute-panel">
    <div class="compute-head">
      <code class="compute-endpoint">{{ endpointText }}</code>
      <span class="compute-chip">{{ authType }}</span>
      <span v-if="hostKeyFingerprint" class="compute-chip compute-chip--ok" :title="hostKeyFingerprint">
        {{ t("resources.computeHost.hostKeyPinned") }}
      </span>
      <span v-else class="compute-chip compute-chip--warn">
        {{ t("resources.computeHost.hostKeyUnpinned") }}
      </span>
      <span class="compute-spacer" />
      <template v-if="!readonly">
        <button
          type="button"
          class="atlas-btn atlas-btn-sm atlas-btn-ghost"
          :disabled="busy"
          @click="onGenerateKey"
        >
          {{ t("resources.computeHost.generateKey") }}
        </button>
        <button
          v-if="authType === 'password'"
          type="button"
          class="atlas-btn atlas-btn-sm atlas-btn-ghost"
          :disabled="busy"
          @click="onUpgradeToKey"
        >
          {{ t("resources.computeHost.upgradeToKey") }}
        </button>
        <button
          type="button"
          class="atlas-btn atlas-btn-sm atlas-btn-primary"
          :disabled="busy"
          @click="onProbe(false)"
        >
          {{ busy ? t("resources.computeHost.probing") : t("resources.computeHost.probe") }}
        </button>
      </template>
    </div>

    <div v-if="!readonly && pendingFingerprint" class="compute-tofu">
      <p>
        {{ t("resources.computeHost.tofuPrompt", { fingerprint: pendingFingerprint }) }}
      </p>
      <button
        type="button"
        class="atlas-btn atlas-btn-sm atlas-btn-primary"
        :disabled="busy"
        @click="onProbe(true)"
      >
        {{ t("resources.computeHost.trustAndProbe") }}
      </button>
    </div>

    <p v-if="error" class="compute-error">{{ error }}</p>

    <div v-if="!readonly && publicKey" class="compute-keybox">
      <div class="compute-key-head">
        <strong>{{ t("resources.computeHost.publicKeyLabel") }}</strong>
        <code v-if="keyFingerprint">{{ keyFingerprint }}</code>
        <button
          type="button"
          class="atlas-btn atlas-btn-sm atlas-btn-ghost"
          @click="copyText(installCommand || publicKey)"
        >
          {{ t("resources.computeHost.copyInstallCmd") }}
        </button>
      </div>
      <pre class="compute-code">{{ publicKey }}</pre>
    </div>

    <div v-if="probe" class="compute-specs">
      <span v-if="probe.hostname">{{ t("resources.computeHost.hostname") }}: {{ probe.hostname }}</span>
      <span v-if="probe.cpus">{{ probe.cpus }} CPU</span>
      <span v-if="probe.memory_gb">{{ probe.memory_gb }} GB RAM</span>
      <span v-if="probe.disk_free_gb">{{ probe.disk_free_gb }} GB free</span>
      <span v-if="Array.isArray(probe.gpus) && probe.gpus.length">
        GPU: {{ (probe.gpus as string[]).join(", ") }}
      </span>
      <span v-if="Array.isArray(probe.schedulers) && probe.schedulers.length">
        Scheduler: {{ (probe.schedulers as string[]).join(", ") }}
      </span>
      <span v-if="Array.isArray(probe.slurm_partitions) && probe.slurm_partitions.length">
        Partitions: {{ (probe.slurm_partitions as string[]).join(", ") }}
      </span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from "vue";
import {
  generateComputeHostKey,
  probeComputeHost,
  upgradeComputeHostToKey,
  type ResourceBinding,
} from "@/composables/useResourceCatalog";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";

const props = defineProps<{ resource: ResourceBinding; readonly?: boolean }>();
const emit = defineEmits<{ updated: [resource: ResourceBinding] }>();

const toast = useToast();
const busy = ref(false);
const error = ref<string | null>(null);
const pendingFingerprint = ref<string | null>(null);
const installCommand = ref<string>("");

const cfg = computed(() => props.resource.config || {});
const authType = computed(() => String(cfg.value.auth_type || "generated_key"));
const publicKey = computed(() => String(cfg.value.public_key || ""));
const keyFingerprint = computed(() => String(cfg.value.key_fingerprint || ""));
const hostKeyFingerprint = computed(() => String(cfg.value.host_key_fingerprint || ""));
const probe = computed(
  () => (cfg.value.probe && typeof cfg.value.probe === "object" ? (cfg.value.probe as Record<string, unknown>) : null),
);
const endpointText = computed(() => {
  const user = String(cfg.value.username || "");
  const host = String(cfg.value.host || "");
  const port = Number(cfg.value.port || 22);
  return `${user ? `${user}@` : ""}${host}:${port}`;
});

async function onGenerateKey(): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const res = await generateComputeHostKey(props.resource.id);
    installCommand.value = res.install_command;
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.keyGenerated"));
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    busy.value = false;
  }
}

async function onProbe(trustOnFirstUse: boolean): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const res = await probeComputeHost(props.resource.id, { trustOnFirstUse });
    pendingFingerprint.value = null;
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.probeOk"));
  } catch (exc) {
    const typed = exc as Error & { code?: string; observedFingerprint?: string };
    if (typed.code === "host_key_untrusted" && typed.observedFingerprint) {
      pendingFingerprint.value = typed.observedFingerprint;
    } else {
      error.value = typed.message || String(exc);
    }
  } finally {
    busy.value = false;
  }
}

async function onUpgradeToKey(): Promise<void> {
  busy.value = true;
  error.value = null;
  try {
    const res = await upgradeComputeHostToKey(props.resource.id);
    emit("updated", res.resource);
    toast.success(t("resources.computeHost.upgradedToKey"));
  } catch (exc) {
    error.value = exc instanceof Error ? exc.message : String(exc);
  } finally {
    busy.value = false;
  }
}

async function copyText(text: string): Promise<void> {
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    toast.success(t("resources.computeHost.copied"));
  } catch {
    error.value = t("resources.computeHost.copyFailed");
  }
}
</script>

<style scoped>
.compute-panel {
  margin-top: 0.5rem;
  padding: 0.65rem 0.75rem;
  border: 1px dashed var(--line, #e5e7eb);
  border-radius: 0.5rem;
  font-size: 0.8rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.compute-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}
.compute-spacer {
  flex: 1;
}
.compute-endpoint {
  font-weight: 600;
}
.compute-chip {
  padding: 0.05rem 0.45rem;
  border-radius: 999px;
  background: var(--surface-2, #f3f4f6);
}
.compute-chip--ok {
  color: var(--ok-fg, #047857);
}
.compute-chip--warn {
  color: var(--warn-fg, #b45309);
}
.compute-tofu {
  padding: 0.5rem;
  border-radius: 0.4rem;
  background: var(--surface-2, #f3f4f6);
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
}
.compute-error {
  margin: 0;
  color: var(--danger-fg, #b91c1c);
}
.compute-keybox {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}
.compute-key-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.compute-code {
  margin: 0;
  padding: 0.45rem;
  border-radius: 0.35rem;
  background: var(--surface-2, #f3f4f6);
  white-space: pre-wrap;
  word-break: break-all;
  font-size: 0.75rem;
}
.compute-specs {
  display: flex;
  flex-wrap: wrap;
  gap: 0.65rem;
  color: var(--muted, #666);
}
</style>
