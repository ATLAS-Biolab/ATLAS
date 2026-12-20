import { createApp, h, nextTick } from "vue";
import { afterEach, describe, expect, it } from "vitest";
import AgentTodoList from "./AgentTodoList.vue";
import type { TodoItem, TodoStatus } from "@/composables/useTodos";
import { t } from "@/i18n";

let app: ReturnType<typeof createApp> | null = null;
let root: HTMLElement | null = null;

afterEach(() => {
  app?.unmount();
  root?.remove();
  app = null;
  root = null;
});

function item(id: string, title: string, status: TodoStatus): TodoItem {
  return { id, title, status, created_at: "", updated_at: "" };
}

function mount(items: TodoItem[]) {
  root = document.createElement("div");
  document.body.appendChild(root);
  app = createApp({
    render: () => h(AgentTodoList, { class: "composer-todo", items }),
  });
  app.mount(root);
}

describe("AgentTodoList", () => {
  it("stays hidden without open tasks", () => {
    mount([]);
    expect(document.querySelector(".agent-todo")).toBeNull();

    mount([item("a", "Done", "completed"), item("b", "Dropped", "cancelled")]);
    expect(document.querySelector(".agent-todo")).toBeNull();
  });

  it("opens collapsed above the count and hides cancelled tasks", async () => {
    mount([
      item("1", "Inspect the current data flow", "completed"),
      item("2", "Update the response schema", "in_progress"),
      item("3", "Skip this", "cancelled"),
      item("4", "Run checks", "pending"),
    ]);

    const bar = document.querySelector<HTMLElement>(".agent-todo");
    const trigger = document.querySelector<HTMLButtonElement>(".agent-todo__head");
    expect(bar?.classList.contains("composer-todo")).toBe(true);
    expect(trigger?.getAttribute("aria-expanded")).toBe("false");
    expect(trigger?.textContent).toContain(t("chat.composer.todoTitle"));
    expect(document.querySelector(".agent-todo__count-value")?.textContent).toBe("1/3");
    expect(document.querySelector(".agent-todo__panel")?.classList.contains("is-open")).toBe(false);
    expect(document.body.textContent).not.toContain("Skip this");

    trigger?.click();
    await nextTick();
    expect(trigger?.getAttribute("aria-expanded")).toBe("true");
    expect(document.querySelector(".agent-todo__panel")?.classList.contains("is-open")).toBe(true);
    expect(document.querySelector(".agent-todo__item.is-completed .agent-todo__glyph--done")).toBeTruthy();
    expect(document.body.textContent).toContain("Update the response schema");
    expect(document.body.textContent).toContain("Run checks");

    trigger?.click();
    await nextTick();
    expect(trigger?.getAttribute("aria-expanded")).toBe("false");
  });
});
