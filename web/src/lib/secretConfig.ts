/**
 * 管理台 secret 配置键的三态提交值。
 * 契约（PATCH /api/auth/admin/config/{key}）：
 * 留空 = 不修改（前端直接不发请求）；「清除」= value null；输入非空 = 覆盖。
 */
export type SecretPatch = { send: false } | { send: true; value: string | null };

export function secretPatchValue(input: string, opts: { clear?: boolean } = {}): SecretPatch {
  if (opts.clear) return { send: true, value: null };
  if (input === "") return { send: false };
  return { send: true, value: input };
}

/** snapshot 里 secret 键非空即掩码回显（"********"），空串 = 未配置。 */
export function secretConfigured(effectiveValue: unknown): boolean {
  return typeof effectiveValue === "string" && effectiveValue !== "";
}
