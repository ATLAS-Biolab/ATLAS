import { createHighlighter, type Highlighter, type BundledLanguage } from "shiki";

const LIGHT_THEME = "github-light";
const DARK_THEME = "github-dark";

/** Common preview langs preloaded; others load on demand. */
const PRELOAD_LANGS: BundledLanguage[] = [
  "javascript",
  "typescript",
  "tsx",
  "jsx",
  "vue",
  "python",
  "json",
  "jsonc",
  "yaml",
  "toml",
  "markdown",
  "html",
  "css",
  "scss",
  "bash",
  "shellscript",
  "shell",
  "sql",
  "rust",
  "go",
  "java",
  "c",
  "cpp",
  "csharp",
  "xml",
  "diff",
  "dockerfile",
  "ini",
  "log",
];

let highlighter: Highlighter | null = null;
let loading: Promise<Highlighter> | null = null;

function escapeHtml(text: string): string {
  return text
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function plainCodeHtml(code: string): string {
  return `<pre class="shiki"><code>${escapeHtml(code)}</code></pre>`;
}

async function getHighlighter(): Promise<Highlighter> {
  if (highlighter) return highlighter;
  if (!loading) {
    loading = createHighlighter({
      themes: [LIGHT_THEME, DARK_THEME],
      langs: PRELOAD_LANGS,
    }).then((instance) => {
      highlighter = instance;
      return instance;
    });
  }
  return loading;
}

async function resolveLanguage(h: Highlighter, lang: string): Promise<string | null> {
  if (!lang || lang === "plaintext" || lang === "text") return null;
  const loaded = h.getLoadedLanguages();
  if (loaded.includes(lang)) return lang;
  try {
    await h.loadLanguage(lang as BundledLanguage);
    return lang;
  } catch {
    return null;
  }
}

/** Highlight code to HTML with dual light/dark CSS variables for [data-theme]. */
export async function highlightCodeToHtml(code: string, lang: string): Promise<string> {
  const h = await getHighlighter();
  const language = await resolveLanguage(h, lang || "");
  if (!language) return plainCodeHtml(code);
  return h.codeToHtml(code, {
    lang: language,
    themes: {
      light: LIGHT_THEME,
      dark: DARK_THEME,
    },
    defaultColor: false,
  });
}
