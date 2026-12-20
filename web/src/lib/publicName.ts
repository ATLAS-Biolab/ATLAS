import { t } from "@/i18n";

/** 前台展示名只使用昵称。登录用户名不出现在页面上。 */
export function publicName(nickname?: string | null): string {
  const name = (nickname ?? "").trim();
  return name || t("common.user");
}
