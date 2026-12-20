import { defineStore } from "pinia";
import { computed, ref } from "vue";
import { t } from "@/i18n";

export type AuthRevokeNotice = {
  reason: string;
  message: string;
};

const sessionChangeHooks = new Set<() => void>();

/** Register a cache-reset callback invoked whenever the active auth session changes or clears. */
export function onAuthSessionChanged(hook: () => void): () => void {
  sessionChangeHooks.add(hook);
  return () => sessionChangeHooks.delete(hook);
}

function notifySessionChanged() {
  for (const hook of sessionChangeHooks) hook();
}

export const useAuthStore = defineStore("auth", () => {
  localStorage.removeItem("auth_session_id");
  localStorage.removeItem("csrf_token");
  const authSessionId = ref<string | null>(null);
  const sessionRevision = ref(0);
  const userId = ref<string | null>(localStorage.getItem("user_id"));
  const username = ref<string | null>(localStorage.getItem("username"));
  const nickname = ref<string | null>(localStorage.getItem("nickname"));
  const avatarUrl = ref<string | null>(localStorage.getItem("avatar_url"));
  const csrfToken = ref<string | null>(null);
  const role = ref<string | null>(localStorage.getItem("user_role"));
  const revokeNotice = ref<AuthRevokeNotice | null>(null);

  const isAdmin = computed(() => role.value === "admin");
  const displayName = computed(() => nickname.value?.trim() || t("common.user"));

  function setSession(
    id: string,
    name: string,
    csrf: string | null = null,
    userRole: string | null = null,
    nick: string | null = null,
    avatar: string | null = null,
    uid: string | null = null,
  ) {
    const changed =
      authSessionId.value !== id ||
      userId.value !== uid ||
      username.value !== name ||
      role.value !== userRole;
    if (changed) sessionRevision.value += 1;
    authSessionId.value = id;
    userId.value = uid;
    username.value = name;
    nickname.value = nick;
    avatarUrl.value = avatar;
    csrfToken.value = csrf;
    role.value = userRole;
    revokeNotice.value = null;
    localStorage.removeItem("auth_session_id");
    if (uid) localStorage.setItem("user_id", uid);
    else localStorage.removeItem("user_id");
    localStorage.setItem("username", name);
    if (nick) localStorage.setItem("nickname", nick);
    else localStorage.removeItem("nickname");
    if (avatar) localStorage.setItem("avatar_url", avatar);
    else localStorage.removeItem("avatar_url");
    localStorage.removeItem("csrf_token");
    if (userRole) localStorage.setItem("user_role", userRole);
    else localStorage.removeItem("user_role");
    if (changed) notifySessionChanged();
  }

  function clear() {
    sessionRevision.value += 1;
    authSessionId.value = null;
    userId.value = null;
    username.value = null;
    nickname.value = null;
    avatarUrl.value = null;
    csrfToken.value = null;
    role.value = null;
    localStorage.removeItem("auth_session_id");
    localStorage.removeItem("user_id");
    localStorage.removeItem("username");
    localStorage.removeItem("nickname");
    localStorage.removeItem("avatar_url");
    localStorage.removeItem("csrf_token");
    localStorage.removeItem("user_role");
    notifySessionChanged();
  }

  function setRevokeNotice(notice: AuthRevokeNotice) {
    revokeNotice.value = notice;
  }

  function setAvatar(url: string | null) {
    avatarUrl.value = url;
    if (url) localStorage.setItem("avatar_url", url);
    else localStorage.removeItem("avatar_url");
  }

  function clearRevokeNotice() {
    revokeNotice.value = null;
  }

  return {
    authSessionId,
    sessionRevision,
    userId,
    username,
    nickname,
    avatarUrl,
    displayName,
    csrfToken,
    role,
    isAdmin,
    revokeNotice,
    setSession,
    clear,
    setAvatar,
    setRevokeNotice,
    clearRevokeNotice,
  };
});
