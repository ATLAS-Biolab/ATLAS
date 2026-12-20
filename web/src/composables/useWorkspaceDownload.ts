import { ref } from "vue";
import { useAuthStore } from "@/stores/auth";
import { mintRawUrlGet, mintZipUrlGet, triggerBrowserDownload } from "@/lib/workspaceRawUrl";

export function useWorkspaceDownload() {
  const auth = useAuthStore();
  const downloading = ref(false);

  async function downloadWorkspaceFile(
    path: string | null | undefined,
    scope: { projectId?: string | null; sessionId?: string | null },
    filename?: string,
  ) {
    if (!path || !auth.authSessionId || downloading.value) return;
    downloading.value = true;
    try {
      const parts = path.split("/").filter(Boolean);
      const name = filename || parts[parts.length - 1] || "download";
      // Signed URL + Content-Disposition: attachment — browser streams to disk.
      const url = await mintRawUrlGet({
        path,
        authToken: auth.authSessionId,
        projectId: scope.projectId,
        sessionId: scope.sessionId,
        download: true,
      });
      triggerBrowserDownload(url, name);
    } catch {
      // keep silent
    } finally {
      downloading.value = false;
    }
  }

  async function downloadWorkspaceFolder(
    path: string | null | undefined,
    scope: { projectId?: string | null; sessionId?: string | null },
  ) {
    if (!path || !auth.authSessionId || downloading.value) return;
    downloading.value = true;
    try {
      const parts = path.split("/").filter(Boolean);
      const name = `${parts[parts.length - 1] || "workspace"}.zip`;
      // Server streams a zip built on the fly (no temp archive).
      const url = await mintZipUrlGet({
        path,
        authToken: auth.authSessionId,
        projectId: scope.projectId,
        sessionId: scope.sessionId,
      });
      triggerBrowserDownload(url, name);
    } catch {
      // keep silent
    } finally {
      downloading.value = false;
    }
  }

  return { downloading, downloadWorkspaceFile, downloadWorkspaceFolder };
}
