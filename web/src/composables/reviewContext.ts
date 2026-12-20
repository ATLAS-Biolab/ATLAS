import type { InjectionKey } from "vue";
import type { useReviewSession } from "@/composables/useReviewSession";

export const reviewSessionKey: InjectionKey<ReturnType<typeof useReviewSession>> =
  Symbol("atlas.review");
