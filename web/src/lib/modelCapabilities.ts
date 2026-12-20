/** Mirrors ``LlmModel.accepts_images``. */

export const AUTO_SELECTION = "auto";
export const IMAGE_MODALITY = "image";

export type ModelModalityItem = {
  id: string;
  input_modalities?: readonly string[] | null;
};

export function selectionAcceptsImages(
  selection: string,
  models: readonly ModelModalityItem[],
): boolean {
  if (!selection || selection === AUTO_SELECTION) return true;
  const model = models.find((item) => item.id === selection);
  if (!model) return true;
  const modalities = model.input_modalities ?? [];
  if (modalities.length === 0) return true;
  return modalities.includes(IMAGE_MODALITY);
}
