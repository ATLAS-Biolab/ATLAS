/** 头像上传的前端预校验；错误 code 与后端 `AvatarError.code` 对齐，共用同一组 i18n 键。 */

export const AVATAR_MAX_BYTES = 5 * 1024 * 1024;
export const AVATAR_ACCEPT = "image/png,image/jpeg,image/webp,image/gif";

const AVATAR_MIME_TYPES = new Set(["image/png", "image/jpeg", "image/webp", "image/gif"]);

export type AvatarFileErrorCode = "too_large" | "invalid_image";
export type AvatarFileCheck = { ok: true } | { ok: false; code: AvatarFileErrorCode };

export function checkAvatarFile(file: { size: number; type: string }): AvatarFileCheck {
  if (file.size > AVATAR_MAX_BYTES) return { ok: false, code: "too_large" };
  if (!AVATAR_MIME_TYPES.has(file.type)) return { ok: false, code: "invalid_image" };
  return { ok: true };
}
