import { computed, ref } from "vue";
import {
  buildProjectsListUrl,
  DEFAULT_PROJECTS_PAGE_SIZE,
  deleteProjectRequest,
  fetchProjectDetail,
  fetchProjectsList,
  fetchProjectTasks,
  postCreateProject,
  putUpdateProject,
} from "@/api/projects";
import type { ProjectItem, ProjectListScope, ProjectTaskItem } from "@/types/project";
import { t, tEnum } from "@/i18n";

const PAGE_SIZE = DEFAULT_PROJECTS_PAGE_SIZE;

export function projectCanWrite(project: ProjectItem | null | undefined): boolean {
  return Boolean(project);
}

export function projectsListUrl(
  query = "",
  offset = 0,
  limit = PAGE_SIZE,
  scope: ProjectListScope = "all",
): string {
  return buildProjectsListUrl(query, offset, limit, scope);
}

export async function listProjectsPage(
  page: number,
  size: number,
  query = "",
): Promise<{ items: ProjectItem[]; total: number }> {
  const safePage = Math.max(1, Math.trunc(page) || 1);
  const safeSize = Math.max(1, Math.trunc(size) || PAGE_SIZE);
  const res = await fetchProjectsList(query, (safePage - 1) * safeSize, safeSize);
  if (!res.ok) {
    throw new Error(
      t("common.error.withStatus", { message: t("common.error.loadProjects"), status: res.status }),
    );
  }
  const data = await res.json();
  return {
    items: (data.items || []) as ProjectItem[],
    total: Number(data.total ?? 0),
  };
}

export function useProjects() {
  const projects = ref<ProjectItem[]>([]);
  const selectedProject = ref<ProjectItem | null>(null);
  const tasks = ref<ProjectTaskItem[]>([]);
  const selectedProjectId = ref<string | null>(null);
  const total = ref(0);
  const loading = ref(false);
  const loadingMore = ref(false);
  const hasMore = ref(true);
  const tasksLoading = ref(false);
  const error = ref("");
  let listRequestId = 0;

  const accessibleProjects = computed(() => projects.value);

  function applyListResponse(data: { items?: ProjectItem[]; total?: number }, append: boolean) {
    const items = (data.items || []) as ProjectItem[];
    projects.value = append ? [...projects.value, ...items] : items;
    total.value = Number(data.total ?? projects.value.length);
    hasMore.value = projects.value.length < total.value;
  }

  async function loadProjectList(
    query: string,
    offset: number,
    limit: number,
    append: boolean,
    scope: ProjectListScope = "all",
  ): Promise<boolean> {
    const requestId = ++listRequestId;
    const res = await fetchProjectsList(query, offset, limit, scope);
    if (requestId !== listRequestId) return false;
    if (!res.ok) {
      error.value = t("common.error.withStatus", { message: t("common.error.loadProjects"), status: res.status });
      return false;
    }
    const data = await res.json();
    if (requestId !== listRequestId) return false;
    applyListResponse(data, append);
    return true;
  }

  let selectedProjectSeq = 0;
  let tasksSeq = 0;

  function isLatestListRequest(started: number): boolean {
    return listRequestId === started;
  }

  async function loadSelectedProject(projectId: string | null) {
    const seq = ++selectedProjectSeq;
    if (!projectId) {
      selectedProject.value = null;
      return null;
    }
    const known = projects.value.find((item) => item.id === projectId) ?? null;
    if (selectedProject.value?.id !== projectId) {
      selectedProject.value = known;
    }
    try {
      const res = await fetchProjectDetail(projectId);
      if (seq !== selectedProjectSeq || selectedProjectId.value !== projectId) return null;
      if (!res.ok) {
        selectedProject.value = null;
        return null;
      }
      const data = await res.json();
      if (seq !== selectedProjectSeq || selectedProjectId.value !== projectId) return null;
      const project = (data.project ?? data) as ProjectItem;
      if (project && typeof project === "object" && project.id) {
        selectedProject.value = project;
        return project;
      }
      return selectedProject.value;
    } catch {
      if (seq === selectedProjectSeq && selectedProjectId.value === projectId && !known) {
        selectedProject.value = null;
      }
      return null;
    }
  }

  async function refreshProjects(query = "") {
    loading.value = true;
    error.value = "";
    const started = listRequestId + 1;
    try {
      const ok = await loadProjectList(query, 0, PAGE_SIZE, false);
      if (!ok || !isLatestListRequest(started)) return;
      if (selectedProjectId.value) {
        await refreshTasks();
      } else {
        tasks.value = [];
      }
    } catch (exc) {
      if (isLatestListRequest(started)) {
        error.value = exc instanceof Error ? exc.message : t("common.error.loadProjects");
      }
    } finally {
      if (isLatestListRequest(started)) loading.value = false;
    }
  }

  /** 项目管理页：按页替换列表（1-based page）。 */
  async function fetchProjectsPage(
    page: number,
    size: number,
    query = "",
    scope: ProjectListScope = "all",
  ) {
    const safePage = Math.max(1, Math.trunc(page) || 1);
    const safeSize = Math.max(1, Math.trunc(size) || PAGE_SIZE);
    loading.value = true;
    error.value = "";
    const started = listRequestId + 1;
    try {
      await loadProjectList(query, (safePage - 1) * safeSize, safeSize, false, scope);
    } catch (exc) {
      if (isLatestListRequest(started)) {
        error.value = exc instanceof Error ? exc.message : t("common.error.loadProjects");
      }
    } finally {
      if (isLatestListRequest(started)) loading.value = false;
    }
  }

  async function loadMoreProjects(query = "") {
    if (loadingMore.value || !hasMore.value) return;
    loadingMore.value = true;
    error.value = "";
    const started = listRequestId + 1;
    try {
      await loadProjectList(query, projects.value.length, PAGE_SIZE, true);
    } catch (exc) {
      if (isLatestListRequest(started)) {
        error.value = exc instanceof Error ? exc.message : t("common.error.loadProjects");
      }
    } finally {
      if (isLatestListRequest(started)) loadingMore.value = false;
    }
  }

  async function createProject(name: string, description = ""): Promise<ProjectItem | null> {
    const res = await postCreateProject(name, description);
    if (!res.ok) return null;
    const data = await res.json();
    const project = data.project as ProjectItem;
    const existed = projects.value.some((item) => item.id === project.id);
    projects.value = [project, ...projects.value.filter((item) => item.id !== project.id)];
    if (!existed) total.value += 1;
    selectedProjectId.value = project.id;
    return project;
  }

  async function updateProject(
    id: string,
    payload: { name?: string; description?: string },
  ): Promise<ProjectItem | null> {
    const res = await putUpdateProject(id, payload);
    if (!res.ok) return null;
    const data = await res.json();
    const project = data.project as ProjectItem;
    projects.value = projects.value.map((item) =>
      item.id === id ? { ...item, ...project } : item,
    );
    return project;
  }

  /** 服务端复验 ``confirmName`` 与项目名一致。 */
  async function deleteProject(id: string, confirmName: string): Promise<boolean> {
    const res = await deleteProjectRequest(id, confirmName);
    if (!res.ok) return false;
    const existed = projects.value.some((item) => item.id === id);
    projects.value = projects.value.filter((item) => item.id !== id);
    if (existed) total.value = Math.max(0, total.value - 1);
    hasMore.value = projects.value.length < total.value;
    return true;
  }

  async function refreshTasks() {
    const seq = ++tasksSeq;
    const projectId = selectedProjectId.value;
    if (!projectId) {
      tasks.value = [];
      return;
    }
    tasksLoading.value = true;
    try {
      const res = await fetchProjectTasks(projectId);
      if (seq !== tasksSeq || selectedProjectId.value !== projectId) return;
      if (!res.ok) {
        error.value = t("common.error.withStatus", { message: t("common.error.loadTasks"), status: res.status });
        return;
      }
      const data = await res.json();
      if (seq !== tasksSeq || selectedProjectId.value !== projectId) return;
      tasks.value = (data.items || []) as ProjectTaskItem[];
    } catch {
      // Task panel errors must not abort project/session bootstrap.
    } finally {
      if (seq === tasksSeq) tasksLoading.value = false;
    }
  }

  async function selectProject(projectId: string | null) {
    selectedProjectId.value = projectId;
    void refreshTasks();
    return await loadSelectedProject(projectId);
  }

  function stateLabel(state: ProjectTaskItem["state"]): string {
    return tEnum("enums.projectTaskState", state);
  }

  return {
    projects,
    accessibleProjects,
    selectedProject,
    tasks,
    selectedProjectId,
    total,
    loading,
    loadingMore,
    hasMore,
    tasksLoading,
    error,
    refreshProjects,
    fetchProjectsPage,
    loadSelectedProject,
    loadMoreProjects,
    createProject,
    updateProject,
    deleteProject,
    refreshTasks,
    selectProject,
    stateLabel,
  };
}
