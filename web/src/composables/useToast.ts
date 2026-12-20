import { reactive } from "vue";

export type ToastVariant = "default" | "accent" | "success" | "warning" | "danger";

export interface ToastRecord {
  id: number;
  variant: ToastVariant;
  title: string;
  description?: string;
  onClick?: () => void;
}

const state = reactive<{ items: ToastRecord[] }>({ items: [] });
let sequence = 0;

export function useToast() {
  function push(
    variant: ToastVariant,
    title: string,
    description?: string,
    onClick?: () => void,
  ) {
    const id = ++sequence;
    state.items.unshift({ id, variant, title, description, onClick });
    if (state.items.length > 3) state.items.length = 3;
    return id;
  }

  function dismiss(id: number) {
    const index = state.items.findIndex((item) => item.id === id);
    if (index >= 0) state.items.splice(index, 1);
  }

  return {
    items: state.items,
    push,
    dismiss,
    success: (title: string, description?: string, onClick?: () => void) =>
      push("success", title, description, onClick),
    info: (title: string, description?: string, onClick?: () => void) =>
      push("accent", title, description, onClick),
    warning: (title: string, description?: string, onClick?: () => void) =>
      push("warning", title, description, onClick),
    danger: (title: string, description?: string, onClick?: () => void) =>
      push("danger", title, description, onClick),
  };
}

export function toastItems() {
  return state.items;
}
