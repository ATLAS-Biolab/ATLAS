"""Auth domain errors."""

from __future__ import annotations

from typing import Any

# 领域错误码 → 中文兜底文案。前端按 code 查 `common.error.auth.*` 字典渲染；
# 这里的 message 仅用于日志与不支持 i18n 的调用方（旧客户端、CLI 排障）。
AUTH_ERROR_MESSAGES: dict[str, str] = {
    "export_unavailable": "导出不存在、未完成、已到期或当前无权访问，请重新生成",
    "export_limit_exceeded": "导出超过大小、文件数或时间限制，请联系管理员调整导出限制",
    "account_retired": "账号已注销或正在清理，不能恢复使用",
    "account_owns_projects": "请先移交或明确删除本人持有的项目，再注销账号",
    "account_work_active": "请先停止尚未结束的任务，再注销账号",
    "deletion_preview_changed": "注销影响范围已变化，请刷新预览后重新验证",
    "deletion_confirmation_required": "请输入本人用户名并确认不可恢复的影响",
    "admin_required": "此操作需要实例管理员权限",
    "admin_reason_required": "请填写操作原因（最多 500 字）",
    "admin_change_invalid": "请选择有效的账号变更",
    "user_changed": "账号信息已变更，请刷新后重新验证身份",
    "self_admin_change": "不能降低自己的管理员角色或停用、封禁自己",
    "operator_unavailable": "部署操作凭证错误、已使用、已过期或入口未开启",
    "bootstrap_closed": "管理员初始化入口已经关闭，请使用现有管理员登录",
    "reauth_required": "请重新验证身份后再操作",
    "email_unchanged": "新邮箱与当前邮箱相同",
    "last_active_admin": "必须保留至少一个启用且未封禁的实例管理员",
    "role_not_assignable": "只能分配普通用户或实例管理员角色",
    "invalid_invitation": "邀请码无效、已过期或名额已用完",
    "email_unavailable": "邮箱登录暂不可用，请使用密码登录或联系管理员",
    "verification_required": "请先验证邮箱",
    "too_many_requests": "操作过于频繁，请稍后重试",
    "invalid_signup_ticket": "注册验证已失效，请重新验证邮箱",
    "organization_too_long": "组织／单位名称最多 {max} 个字符",
    "registration_disabled": "暂未开放注册",
    "username_taken": "用户名已被占用",
    "email_taken": "邮箱已被注册",
    "username_or_email_taken": "用户名或邮箱已被占用",
    "invalid_credentials": "用户名或密码错误",
    "user_not_found": "用户不存在",
    "username_invalid": "用户名须为 3–11 位，以字母开头，仅含字母、数字、_ 或 -",
    "nickname_required": "请填写昵称",
    "nickname_too_long": "昵称最多 {max} 个字符",
    "email_invalid": "邮箱格式不正确",
    "password_too_short": "密码至少 {min} 位",
    "password_too_long": "密码最多 {max} 位",
    "password_needs_letter_and_digit": "密码须同时包含字母和数字",
    "password_confirm_mismatch": "两次输入的密码不一致",
    "password_not_set": "该账号未设置密码，请使用邮箱验证码登录，或通过找回密码设置",
    "invalid_current_password": "当前密码不正确",
    "password_unchanged": "新密码不能与当前密码相同",
    "invalid_or_expired_code": "验证码错误或已过期",
    "email_send_failed": "邮件发送失败，请稍后重试",
    "invalid_session": "登录态无效",
    "session_expired": "登录已过期，请重新登录",
    "session_revoked": "登录态已失效，请重新登录",
    "account_disabled": "账号已被停用或封禁",
}


class AuthError(Exception):
    """携带稳定错误码的认证域异常。

    `code` 是契约的一部分，`params` 供文案插值。
    `str(exc)` 仍返回中文兜底文案，保持旧调用方与日志可读。
    """

    def __init__(self, code: str, params: dict[str, Any] | None = None) -> None:
        self.code = code
        self.params = dict(params or {})
        template = AUTH_ERROR_MESSAGES.get(code)
        message = template.format(**self.params) if template else code
        self.message = message
        super().__init__(message)

    def to_detail(self) -> dict[str, Any]:
        """REST 错误 detail 结构：前端优先按 code 翻译，未知 code 回落 message。"""
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.params:
            detail["params"] = self.params
        return detail
