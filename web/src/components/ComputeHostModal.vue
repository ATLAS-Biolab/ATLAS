<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import BaseDialog from "@/components/BaseDialog.vue";
import AtlasIcon from "@/components/common/AtlasIcon.vue";
import AtlasPillSwitch from "@/components/common/AtlasPillSwitch.vue";
import StatusMorphIcon from "@/components/common/StatusMorphIcon.vue";
import {
  generateComputeHostKey,
  probeComputeHost,
  useResourceCatalog,
  type ResourceBinding,
  type ResourceCreatePayload,
  type ResourcePatchPayload,
} from "@/composables/useResourceCatalog";
import { useToast } from "@/composables/useToast";
import { t } from "@/i18n";
import {
  buildInstallCommand,
  generateHostSlug,
  hostAuthType,
  hostConfig,
  hostHardwareChips,
  type ComputeAuthType,
} from "@/lib/computeHostFormat";

const props = defineProps<{
  open: boolean;
  editing?: ResourceBinding | null;
  currentUserId: string;
}>();

const emit = defineEmits<{
  close: [];
  saved: [resource: ResourceBinding];
}>();

const toast = useToast();
const modalCatalog = useResourceCatalog();
const AUTH_MODES: ComputeAuthType[] = ["generated_key", "private_key", "password"];

const step = ref<"form" | "verify">("form");
const name = ref("");
const host = ref("");
const port = ref<number>(22);
const username = ref("root");
const authType = ref<ComputeAuthType>("generated_key");
const privateKey = ref("");
const showPassphrase = ref(false);
const passphrase = ref("");
const password = ref("");

const saving = ref(false);

const activeHost = ref<ResourceBinding | null>(null);
const publicKey = ref("");
const keyFingerprint = ref("");
const installCommand = ref("");
const copyState = ref<"idle" | "success">("idle");
const probeState = ref<"idle" | "loading" | "success" | "error">("idle");
const pendingFingerprint = ref<string | null>(null);

const fileInputRef = ref<HTMLInputElement | null>(null);
const passphraseInputRef = ref<HTMLInputElement | null>(null);

const isEdit = computed(() => Boolean(props.editing));
const authIndex = computed(() => Math.max(0, AUTH_MODES.indexOf(authType.value)));

const hardwareChips = computed(() =>
  activeHost.value ? hostHardwareChips(activeHost.value) : [],
);

const dialogTitle = computed(() => {
  if (step.value === "verify") return activeHost.value?.name || t("portal.computeHosts.verifyTitle");
  return isEdit.value ? t("portal.computeHosts.editTitle") : t("portal.computeHosts.create");
});

watch(
  () => props.open,
  (open) => {
    if (!open) return;
    step.value = "form";
    pendingFingerprint.value = null;
    probeState.value = "idle";
    copyState.value = "idle";
    showPassphrase.value = false;

    if (props.editing) {
      const cfg = hostConfig(props.editing);
      name.value = props.editing.name;
      host.value = String(cfg.host || "");
      port.value = Number(cfg.port || 22);
      username.value = String(cfg.username || "root");
      authType.value = hostAuthType(props.editing);
      privateKey.value = "";
      passphrase.value = "";
      password.value = "";
      activeHost.value = props.editing;
      publicKey.value = String(cfg.public_key || "");
      keyFingerprint.value = String(cfg.key_fingerprint || "");
      installCommand.value = publicKey.value ? buildInstallCommand(publicKey.value) : "";
    } else {
      name.value = "";
      host.value = "";
      port.value = 22;
      username.value = "root";
      authType.value = "generated_key";
      privateKey.value = "";
      passphrase.value = "";
      password.value = "";
      activeHost.value = null;
      publicKey.value = "";
      keyFingerprint.value = "";
      installCommand.value = "";
    }
  },
  { immediate: true },
);

async function revealPassphrase() {
  showPassphrase.value = true;
  await nextTick();
  passphraseInputRef.value?.focus();
  passphraseInputRef.value?.scrollIntoView({ block: "nearest" });
}

function triggerKeyFile() {
  fileInputRef.value?.click();
}

async function onKeyFileSelected(event: Event) {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  if (!file) return;
  privateKey.value = await file.text();
  input.value = "";
}

function backToForm() {
  pendingFingerprint.value = null;
  probeState.value = "idle";
  step.value = "form";
}

async function onSubmit() {
  const trimmedName = name.value.trim();
  const trimmedHost = host.value.trim();
  const trimmedUser = username.value.trim();
  const cleanPort = Math.min(65535, Math.max(1, Number(port.value) || 22));
  if (!trimmedName || !trimmedHost || !trimmedUser) {
    toast.warning(t("portal.computeHosts.requiredMissing"));
    return;
  }
  const hasExisting = Boolean(props.editing || activeHost.value);
  if (!hasExisting && authType.value === "private_key" && !privateKey.value.trim()) {
    toast.warning(t("portal.computeHosts.privateKeyRequired"));
    return;
  }
  if (!hasExisting && authType.value === "password" && !password.value) {
    toast.warning(t("portal.computeHosts.passwordRequired"));
    return;
  }

  const baseHost = props.editing || activeHost.value;
  const prevCfg = baseHost ? hostConfig(baseHost) : {};
  const config: Record<string, unknown> = {
    ...prevCfg,
    host: trimmedHost,
    port: cleanPort,
    username: trimmedUser,
    auth_type: authType.value,
    workdir: String(prevCfg.workdir || "~"),
    scheduler: "none",
  };

  const credentials: Record<string, string> = {};
  if (authType.value === "private_key" && privateKey.value.trim()) {
    credentials.private_key = privateKey.value.trim();
    if (showPassphrase.value && passphrase.value) {
      credentials.passphrase = passphrase.value;
    }
  } else if (authType.value === "password" && password.value) {
    credentials.password = password.value;
  }

  saving.value = true;
  try {
    let saved: ResourceBinding | null = null;
    if (baseHost) {
      const patch: ResourcePatchPayload = {
        name: trimmedName,
        config,
      };
      if (Object.keys(credentials).length) patch.credentials = credentials;
      saved = await modalCatalog.updateResource(baseHost.id, patch);
    } else {
      const payload: ResourceCreatePayload = {
        kind: "compute_host",
        name: trimmedName,
        slug: generateHostSlug(trimmedName, trimmedHost),
        scope: { type: "user", user_id: props.currentUserId },
        enabled: true,
        config,
      };
      if (Object.keys(credentials).length) payload.credentials = credentials;
      saved = await modalCatalog.createResource(payload);
    }

    if (!saved) {
      const msg = modalCatalog.error.value || t("portal.computeHosts.saveFailed");
      if (authType.value === "private_key" && /passphrase|decrypt|encrypted/i.test(msg)) {
        toast.warning(t("portal.computeHosts.passphraseRequired"));
        await revealPassphrase();
      } else {
        toast.danger(msg);
      }
      return;
    }

    activeHost.value = saved;
    emit("saved", saved);

    if (isEdit.value) {
      emit("close");
      return;
    }

    if (authType.value === "generated_key") {
      if (!publicKey.value) {
        const keyRes = await generateComputeHostKey(saved.id);
        activeHost.value = keyRes.resource;
        publicKey.value = keyRes.public_key;
        keyFingerprint.value = keyRes.key_fingerprint;
        installCommand.value = keyRes.install_command;
        emit("saved", keyRes.resource);
      }
      step.value = "verify";
      return;
    }

    step.value = "verify";
    void runProbe(false);
  } catch (exc) {
    toast.danger(exc instanceof Error ? exc.message : String(exc));
  } finally {
    saving.value = false;
  }
}

async function copyInstallCmd() {
  const cmd = installCommand.value || (publicKey.value ? buildInstallCommand(publicKey.value) : "");
  if (!cmd) return;
  try {
    await navigator.clipboard.writeText(cmd);
    copyState.value = "success";
    toast.success(t("resources.computeHost.copied"));
    setTimeout(() => {
      copyState.value = "idle";
    }, 1800);
  } catch {
    toast.danger(t("resources.computeHost.copyFailed"));
  }
}

async function runProbe(trustOnFirstUse: boolean) {
  if (!activeHost.value) return;
  probeState.value = "loading";
  try {
    const res = await probeComputeHost(activeHost.value.id, { trustOnFirstUse });
    activeHost.value = res.resource;
    pendingFingerprint.value = null;
    probeState.value = "success";
    emit("saved", res.resource);
    toast.success(t("resources.computeHost.probeOk"));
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
</script>

<template>
  <Teleport to="body">
    <BaseDialog
      class="compute-host-dialog atlas-controls"
      :open="open"
      :title="dialogTitle"
      @close="$emit('close')"
    >
      <!-- Step 1: Minimal 4-field form -->
      <form
        v-if="step === 'form'"
        id="compute-host-form"
        class="ch-form"
        autocomplete="off"
        @submit.prevent="onSubmit"
      >
        <label class="ch-field">
          <span>{{ t("resources.dialog.nameLabel") }}</span>
          <input
            v-model="name"
            class="atlas-search ch-input"
            autocomplete="off"
            required
          />
        </label>

        <div class="ch-grid-host">
          <label class="ch-field">
            <span>{{ t("portal.computeHosts.fieldHost") }}</span>
            <input
              v-model="host"
              class="atlas-search ch-input ch-mono"
              autocomplete="off"
              required
            />
          </label>
          <label class="ch-field">
            <span>{{ t("portal.computeHosts.fieldPort") }}</span>
            <input
              v-model.number="port"
              type="number"
              min="1"
              max="65535"
              class="atlas-search ch-input ch-mono"
            />
          </label>
        </div>

        <label class="ch-field">
          <span>{{ t("portal.computeHosts.fieldUser") }}</span>
          <input
            v-model="username"
            class="atlas-search ch-input ch-mono"
            autocomplete="off"
            required
          />
        </label>

        <div class="ch-field">
          <span>{{ t("portal.computeHosts.fieldAuth") }}</span>
          <AtlasPillSwitch class="atlas-pill-switch--fill ch-auth-switch" :count="3" :index="authIndex">
            <button
              type="button"
              role="tab"
              :class="{ active: authType === 'generated_key' }"
              @click="authType = 'generated_key'"
            >
              {{ t("portal.computeHosts.authGenerated") }}
            </button>
            <button
              type="button"
              role="tab"
              :class="{ active: authType === 'private_key' }"
              @click="authType = 'private_key'"
            >
              {{ t("portal.computeHosts.authPrivateKey") }}
            </button>
            <button
              type="button"
              role="tab"
              :class="{ active: authType === 'password' }"
              @click="authType = 'password'"
            >
              {{ t("portal.computeHosts.authPassword") }}
            </button>
          </AtlasPillSwitch>
        </div>

        <div v-if="authType === 'private_key'" class="ch-auth-box">
          <div class="ch-field-head">
            <span>{{ t("portal.computeHosts.privateKeyLabel") }}</span>
            <button type="button" class="ch-link-btn" @click="triggerKeyFile">
              <AtlasIcon name="i-upload" size="sm" />
              {{ t("portal.computeHosts.importFile") }}
            </button>
            <input ref="fileInputRef" type="file" hidden @change="onKeyFileSelected" />
          </div>
          <textarea
            v-model="privateKey"
            class="ch-textarea ch-mono"
            placeholder="-----BEGIN OPENSSH PRIVATE KEY-----"
            spellcheck="false"
          />
          <button
            v-if="!showPassphrase"
            type="button"
            class="ch-subtle-toggle"
            @click="revealPassphrase"
          >
            + {{ t("portal.computeHosts.addPassphrase") }}
          </button>
          <input
            v-else
            ref="passphraseInputRef"
            v-model="passphrase"
            type="password"
            class="atlas-search ch-input"
            autocomplete="new-password"
            :placeholder="t('portal.computeHosts.passphrasePlaceholder')"
          />
        </div>

        <div v-else-if="authType === 'password'" class="ch-auth-box">
          <input
            v-model="password"
            type="password"
            class="atlas-search ch-input"
            autocomplete="new-password"
            :placeholder="t('portal.computeHosts.passwordPlaceholder')"
          />
        </div>
      </form>

      <!-- Step 2: Minimal vertical timeline -->
      <div v-else class="ch-timeline">
        <div v-if="authType === 'generated_key'" class="tl-item is-done">
          <div class="tl-rail">
            <span class="tl-dot"><AtlasIcon name="i-check" size="sm" /></span>
            <span class="tl-line" />
          </div>
          <div class="tl-content">
            <div class="tl-row">
              <strong>Ed25519</strong>
              <code class="ch-chip ch-mono">{{ keyFingerprint }}</code>
            </div>
          </div>
        </div>

        <div
          v-if="authType === 'generated_key'"
          class="tl-item"
          :class="{ 'is-done': copyState === 'success' || probeState === 'success' }"
        >
          <div class="tl-rail">
            <span class="tl-dot">2</span>
            <span class="tl-line" />
          </div>
          <div class="tl-content">
            <div class="tl-row">
              <strong>~/.ssh/authorized_keys</strong>
              <button type="button" class="btn sm pill" @click="copyInstallCmd">
                <StatusMorphIcon v-if="copyState === 'success'" state="success" :size="14" />
                <AtlasIcon v-else name="i-copy" size="sm" />
                {{ copyState === "success" ? t("resources.computeHost.copied") : t("portal.computeHosts.copyCmd") }}
              </button>
            </div>
            <pre class="ch-cmd ch-mono">{{ installCommand }}</pre>
          </div>
        </div>

        <div class="tl-item" :class="{ 'is-done': probeState === 'success' }">
          <div class="tl-rail">
            <span class="tl-dot">
              <StatusMorphIcon v-if="probeState !== 'idle'" :state="probeState" :size="13" />
              <span v-else>{{ authType === "generated_key" ? "3" : "1" }}</span>
            </span>
          </div>
          <div class="tl-content">
            <div class="tl-row">
              <strong>{{ t("portal.computeHosts.verifyStep") }}</strong>
              <button
                type="button"
                class="btn sm pill"
                :disabled="probeState === 'loading'"
                @click="runProbe(false)"
              >
                <StatusMorphIcon v-if="probeState !== 'idle'" :state="probeState" :size="14" />
                <AtlasIcon v-else name="i-refresh" size="sm" />
                {{ t("portal.computeHosts.testConn") }}
              </button>
            </div>

            <div v-if="pendingFingerprint" class="ch-tofu">
              <div class="ch-tofu-fp">
                <AtlasIcon name="i-shield" size="sm" />
                <code class="ch-mono">{{ pendingFingerprint }}</code>
              </div>
              <button
                type="button"
                class="btn sm primary pill"
                :disabled="probeState === 'loading'"
                @click="runProbe(true)"
              >
                {{ t("portal.computeHosts.trustFinger") }}
              </button>
            </div>

            <div v-if="probeState === 'success' && hardwareChips.length" class="ch-chips">
              <span v-for="chip in hardwareChips" :key="chip" class="ch-chip">{{ chip }}</span>
            </div>
          </div>
        </div>
      </div>

      <template #footer>
        <template v-if="step === 'form'">
          <button type="button" class="btn pill" @click="$emit('close')">
            {{ t("common.cancel") }}
          </button>
          <button type="submit" form="compute-host-form" class="btn primary pill" :disabled="saving">
            <StatusMorphIcon v-if="saving" state="loading" :size="14" />
            {{ isEdit ? t("common.save") : t("portal.computeHosts.continue") }}
          </button>
        </template>
        <template v-else>
          <button type="button" class="btn pill" @click="backToForm">
            {{ t("portal.computeHosts.prev") }}
          </button>
          <button type="button" class="btn primary pill" @click="$emit('close')">
            {{ t("portal.computeHosts.done") }}
          </button>
        </template>
      </template>
    </BaseDialog>
  </Teleport>
</template>

<style scoped>
.compute-host-dialog :deep(.dialog) {
  width: min(100%, 40rem);
  max-height: min(92vh, 56rem);
  padding: 24px 28px;
  border-radius: var(--r-xl);
}
.compute-host-dialog :deep(.dialog-header) {
  margin-bottom: 18px;
  flex: none;
}
.compute-host-dialog :deep(.title-row h3) {
  font-size: 18px;
  font-weight: 650;
  line-height: 26px;
}
.compute-host-dialog :deep(.dialog-body) {
  display: block;
  flex: 1 1 auto;
  min-height: 0;
  overflow-x: hidden;
  overflow-y: auto;
  padding: 2px 4px 12px;
}
.compute-host-dialog :deep(footer) {
  margin-top: 18px;
  gap: 8px;
  flex: none;
}

.ch-form {
  display: grid;
  gap: 14px;
  min-width: 0;
}

.ch-grid-host {
  display: grid;
  grid-template-columns: 3.2fr 1fr;
  gap: 12px;
  min-width: 0;
}

.ch-field {
  display: grid;
  gap: 7px;
  min-width: 0;
  font-size: 13px;
  font-weight: 550;
  line-height: 20px;
  color: var(--ink);
}

.ch-field-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  font-size: 13px;
  font-weight: 550;
  line-height: 20px;
  color: var(--ink);
}

.ch-input {
  display: block;
  width: 100%;
  height: 40px;
  padding: 0 16px;
  font-size: 14px;
  border-radius: var(--r-pill);
  outline: none;
  box-shadow: none;
  transition: border-color var(--dur-1) var(--ease);
}
.ch-input:focus,
.ch-input:focus-visible {
  outline: none;
  box-shadow: none;
  border-color: var(--line-strong);
}
.ch-input:-webkit-autofill {
  -webkit-box-shadow: 0 0 0 1000px var(--bg) inset;
  -webkit-text-fill-color: var(--ink);
  caret-color: var(--ink);
}

.ch-textarea {
  display: block;
  width: 100%;
  height: 84px;
  border: 1px solid var(--line);
  border-radius: var(--r-xl);
  background: var(--bg);
  color: var(--ink);
  font-size: 12.5px;
  padding: 10px 16px;
  box-sizing: border-box;
  outline: none;
  box-shadow: none;
  resize: none;
  line-height: 1.45;
  transition: border-color var(--dur-1) var(--ease);
}
.ch-textarea:focus,
.ch-textarea:focus-visible {
  outline: none;
  box-shadow: none;
  border-color: var(--line-strong);
}

.ch-mono {
  font-family: var(--mono);
  font-size: 13px;
}

.ch-auth-switch :deep(button) {
  height: 38px;
}

.ch-auth-box {
  display: grid;
  gap: 10px;
  min-width: 0;
}

.ch-link-btn {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  border: 0;
  background: transparent;
  color: var(--blue);
  font-size: 12.5px;
  font-weight: 550;
  cursor: pointer;
  padding: 0;
}

.ch-subtle-toggle {
  justify-self: start;
  border: 0;
  background: transparent;
  color: var(--muted);
  font-size: 12.5px;
  line-height: 20px;
  cursor: pointer;
  padding: 0;
}
.ch-subtle-toggle:hover {
  color: var(--ink);
}

/* Minimal vertical timeline */
.ch-timeline {
  display: flex;
  flex-direction: column;
}
.tl-item {
  display: grid;
  grid-template-columns: 24px minmax(0, 1fr);
  gap: 14px;
}
.tl-rail {
  display: flex;
  flex-direction: column;
  align-items: center;
}
.tl-dot {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  border: 1px solid var(--line-2);
  background: var(--bg);
  color: var(--muted);
  display: grid;
  place-items: center;
  font-size: 11.5px;
  font-weight: 600;
  flex: none;
}
.tl-item.is-done .tl-dot {
  border-color: var(--ok);
  background: var(--ok-soft);
  color: var(--ok);
}
.tl-line {
  width: 1px;
  flex: 1;
  min-height: 18px;
  background: var(--line);
  margin: 4px 0;
}
.tl-content {
  padding-bottom: 18px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.tl-item:last-child .tl-content {
  padding-bottom: 4px;
}
.tl-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  min-height: 26px;
  font-size: 13.5px;
}

.ch-cmd {
  margin: 0;
  padding: 12px 14px;
  border-radius: var(--r-lg);
  background: var(--surface-2);
  border: 1px solid var(--line);
  color: var(--ink-2);
  white-space: pre-wrap;
  word-break: break-all;
  line-height: 1.5;
  max-height: 112px;
  overflow: auto;
}

.ch-tofu {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 14px;
  border-radius: var(--r-lg);
  background: var(--warn-soft);
  border: 1px solid color-mix(in srgb, var(--warn) 25%, transparent);
}
.ch-tofu-fp {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--warn);
  min-width: 0;
}
.ch-tofu-fp code {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.ch-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.ch-chip {
  font-size: 12px;
  padding: 3px 10px;
  border-radius: var(--r-pill);
  background: var(--surface-2);
  color: var(--ink-2);
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
</style>
