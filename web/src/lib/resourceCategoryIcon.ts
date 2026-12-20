/** Portal `/resource` 按主要用途分类；官方目录不使用 other。 */

export const RESOURCE_CATEGORY_ORDER = [
  "literature",
  "chemistry",
  "protein",
  "structure",
  "genomics",
  "targets",
  "interactions",
  "pathways",
  "clinical",
  "regulatory",
  "pharmacogenomics",
  "folding",
  "structure_search",
  "design",
  "peptide_design",
  "pocket",
  "docking",
  "md",
  "admet",
  "retrosynthesis",
  "molecule_generation",
  "sequence",
  "rnaseq",
  "rna_structure",
  "nucleic_design",
  // 兼容自定义目录中的旧分类。
  "cheminformatics",
  "mrna",
  "other",
] as const;

export type ResourceCategory = (typeof RESOURCE_CATEGORY_ORDER)[number];

export function isKnownResourceCategory(value: string): value is ResourceCategory {
  return (RESOURCE_CATEGORY_ORDER as readonly string[]).includes(value);
}
