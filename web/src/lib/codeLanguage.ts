/** Map file extension → Shiki language id. */

const EXT_TO_LANG: Record<string, string> = {
  js: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  jsx: "jsx",
  ts: "typescript",
  mts: "typescript",
  cts: "typescript",
  tsx: "tsx",
  vue: "vue",
  py: "python",
  pyi: "python",
  rb: "ruby",
  go: "go",
  rs: "rust",
  java: "java",
  kt: "kotlin",
  kts: "kotlin",
  c: "c",
  h: "c",
  cpp: "cpp",
  cc: "cpp",
  cxx: "cpp",
  hpp: "cpp",
  cs: "csharp",
  php: "php",
  swift: "swift",
  scala: "scala",
  r: "r",
  sql: "sql",
  sh: "bash",
  bash: "bash",
  zsh: "bash",
  fish: "bash",
  ps1: "powershell",
  json: "json",
  jsonc: "jsonc",
  jsonl: "json",
  yaml: "yaml",
  yml: "yaml",
  toml: "toml",
  ini: "ini",
  conf: "ini",
  env: "dotenv",
  xml: "xml",
  html: "html",
  htm: "html",
  css: "css",
  scss: "scss",
  less: "less",
  md: "markdown",
  markdown: "markdown",
  mdx: "mdx",
  graphql: "graphql",
  gql: "graphql",
  proto: "protobuf",
  dockerfile: "dockerfile",
  docker: "dockerfile",
  makefile: "makefile",
  mk: "makefile",
  cmake: "cmake",
  tex: "latex",
  bib: "bibtex",
  diff: "diff",
  patch: "diff",
  log: "log",
  txt: "plaintext",
  text: "plaintext",
};

/** Returns a Shiki language id, or "plaintext" for unstyled fallback. */
export function shikiLangFromExt(ext: string): string {
  const key = ext.toLowerCase();
  return EXT_TO_LANG[key] || "plaintext";
}

export function shikiLangFromPath(path: string | null | undefined): string {
  if (!path) return "plaintext";
  const base = path.split("/").filter(Boolean).at(-1) || "";
  const lower = base.toLowerCase();
  if (lower === "dockerfile" || lower.startsWith("dockerfile.")) return "dockerfile";
  if (lower === "makefile" || lower === "gnumakefile") return "makefile";
  if (lower === "cmakelists.txt") return "cmake";
  if (!lower.includes(".")) return "plaintext";
  return shikiLangFromExt(lower.slice(lower.lastIndexOf(".") + 1));
}
