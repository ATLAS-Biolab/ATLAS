/** Pure helpers for community review presentation (decoupled from Vue views). */

export interface SkillActorIdentity {
  nickname?: string | null;
  username?: string | null;
  publisher_nickname?: string | null;
  publisher_username?: string | null;
  user_id?: string | null;
}

/**
 * Resolve human-facing submitter/publisher name: prefer nickname, fall back to
 * username, then user_id.
 */
export function formatSkillActor(
  actor?: SkillActorIdentity | null,
  fallback = "—",
): string {
  const candidates = [
    actor?.nickname,
    actor?.publisher_nickname,
    actor?.username,
    actor?.publisher_username,
    actor?.user_id,
  ];
  for (const value of candidates) {
    const trimmed = (value ?? "").trim();
    if (trimmed) return trimmed;
  }
  return fallback;
}

/** Shorten a 64-char SHA-256 package digest for compact metadata display. */
export function shortDigest(digest?: string | null, length = 10): string {
  const trimmed = (digest ?? "").trim();
  if (!trimmed) return "—";
  return trimmed.length <= length ? trimmed : trimmed.slice(0, length);
}

const REVIEWER_HEADING_RE = /^##\s+community-reviewer\s*$/im;
const POLICY_VERDICT_LINE_RE = /^-\s+policy verdict\b/im;
const FINDINGS_TABLE_RE = /^\|\s*level\s*\|\s*rule\s*\|/im;

function isStaticScanMetaBlock(block: string): boolean {
  const trimmed = block.trim();
  if (!trimmed) return true;
  if (POLICY_VERDICT_LINE_RE.test(trimmed)) return true;
  if (FINDINGS_TABLE_RE.test(trimmed)) return true;
  // Unanalyzed file list emitted by security_report_markdown: header + `- \`path\`` bullets.
  const lines = trimmed.split("\n").map((line) => line.trim()).filter(Boolean);
  if (lines.length > 1 && lines.slice(1).every((line) => line.startsWith("- `") || line.startsWith("- …"))) {
    return true;
  }
  return false;
}

/**
 * Extract the semantic AI review markdown when structured `security_report`
 * cards already display the deterministic scan summary above.
 *
 * Keeps full fallback compatibility when `security_report` is absent or when
 * the reviewer failed with an explanatory trailing note.
 */
export function extractSemanticReviewMarkdown(
  reportMd?: string | null,
  hasStructuredSecurity = false,
): string {
  const raw = (reportMd ?? "").trim();
  if (!raw) return "";
  if (!hasStructuredSecurity) return raw;

  const reviewerMatch = REVIEWER_HEADING_RE.exec(raw);
  if (reviewerMatch) {
    return raw.slice(reviewerMatch.index + reviewerMatch[0].length).trim();
  }

  // No AI section yet (e.g., LLM unavailable / failed): drop the duplicated
  // deterministic security-scan blocks while preserving any failure/status note.
  if (!POLICY_VERDICT_LINE_RE.test(raw)) return raw;

  const blocks = raw.split(/\n{2,}/);
  const verdictIdx = blocks.findIndex((block) => POLICY_VERDICT_LINE_RE.test(block));
  const kept: string[] = [];
  for (let idx = 0; idx < blocks.length; idx++) {
    const block = blocks[idx].trim();
    if (!block) continue;
    // Drop structural pass line + static scan heading immediately preceding policy verdict.
    if (idx < verdictIdx) {
      if (block.startsWith("## ") || !block.includes("\n")) continue;
    }
    if (isStaticScanMetaBlock(block)) continue;
    // Drop single-line "no findings" boilerplate immediately following the verdict block.
    if (idx === verdictIdx + 1 && !block.includes("\n") && !block.includes("community-reviewer")) {
      continue;
    }
    kept.push(block);
  }
  return kept.join("\n\n").trim();
}
