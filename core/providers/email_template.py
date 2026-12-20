"""品牌邮件模板 — 验证码 / 系统通知共用的 logo 内嵌与卡片布局。

邮件客户端普遍禁用外部 CSS/字体/JS，样式全部内联 + table 布局；
logo 走 CID 内嵌附件（外链图常被拦截，data URI 被 Gmail/QQ 屏蔽）。
"""

from __future__ import annotations

import html
import logging
from pathlib import Path

from core.providers.email import EmailMessage, InlineImage

logger = logging.getLogger(__name__)

BRAND_LOGO_CID = "atlas-logo"
_CODE_FOOTER = "若非本人操作，请忽略本邮件。<br/>本邮件由系统自动发送，请勿直接回复。"
_LOGO_PATH = Path(__file__).parent / "assets" / "atlas_logo.png"

_FONT_STACK = (
    "'Avenir Next','Segoe UI','PingFang SC','Hiragino Sans GB','Microsoft YaHei',sans-serif"
)


def load_brand_logo() -> InlineImage | None:
    try:
        return InlineImage(cid=BRAND_LOGO_CID, data=_LOGO_PATH.read_bytes())
    except OSError:
        logger.warning("atlas logo missing: %s", _LOGO_PATH)
        return None


def brand_header_html(*, has_logo: bool) -> str:
    if has_logo:
        return (
            f'<img src="cid:{BRAND_LOGO_CID}" alt="ATLAS" width="110" '
            'style="display:block;width:110px;height:auto;border:0;"/>'
        )
    return '<div style="font-size:20px;font-weight:700;color:#111827;">ATLAS</div>'


def build_verification_email(
    *,
    to: str,
    subject: str,
    intro: str,
    code: str,
    ttl_seconds: int,
    plain: str,
    footer: str = _CODE_FOOTER,
) -> EmailMessage:
    """验证码邮件：纯文本兜底 + 与登录码相同的品牌卡片。"""
    minutes = max(1, ttl_seconds // 60)
    logo = load_brand_logo()
    return EmailMessage(
        to=to,
        subject=subject,
        body=plain,
        html=render_verification_code_html(
            intro=intro,
            code=code,
            minutes=minutes,
            has_logo=logo is not None,
            footer=footer,
        ),
        inline_images=(logo,) if logo else (),
    )


def render_notice_html(*, text: str, has_logo: bool) -> str:
    """非验证码通知，沿用同一张卡片，只换正文。"""
    safe = html.escape(text).replace("\n", "<br/>")
    body = f"""\
        <tr>
          <td style="padding:28px 36px 32px 36px;font-size:15px;line-height:1.8;color:#374151;">
            {safe}
          </td>
        </tr>"""
    return render_brand_card(
        header=brand_header_html(has_logo=has_logo),
        body=body,
        footer="本邮件由系统自动发送，请勿直接回复。",
    )


def render_verification_code_html(
    *,
    intro: str,
    code: str,
    minutes: int,
    has_logo: bool,
    footer: str,
) -> str:
    """验证码卡片。``intro`` / ``footer`` 为已写好的可信 HTML（可含 ``<br/>``）。"""
    safe_code = html.escape(code)
    body = f"""\
        <tr>
          <td style="padding:28px 36px 0 36px;font-size:15px;line-height:1.8;color:#374151;">
            {intro}
          </td>
        </tr>
        <tr>
          <td align="center" style="padding:28px 36px 8px 36px;">
            <div style="font-size:38px;font-weight:700;letter-spacing:14px;color:#111827;
                        font-family:'Arial Rounded MT Bold','Century Gothic','Trebuchet MS',
                        'PingFang SC','Microsoft YaHei',sans-serif;">
              {safe_code}
            </div>
          </td>
        </tr>
        <tr>
          <td align="center" style="padding:0 36px 28px 36px;">
            <div style="width:48px;height:3px;background-color:#e5e7eb;border-radius:2px;
                        font-size:0;line-height:0;">&nbsp;</div>
          </td>
        </tr>
        <tr>
          <td style="padding:0 36px 28px 36px;font-size:13px;line-height:1.7;color:#9ca3af;
                     text-align:center;">
            验证码 {int(minutes)} 分钟内有效，请勿泄露给他人
          </td>
        </tr>"""
    return render_brand_card(
        header=brand_header_html(has_logo=has_logo),
        body=body,
        footer=footer,
    )


def render_brand_card(*, header: str, body: str, footer: str) -> str:
    """统一卡片骨架：header（品牌区）/ body / footer 均为已转义 HTML 片段。"""
    return f"""\
<!DOCTYPE html>
<html lang="zh-CN">
<body style="margin:0;padding:0;background-color:#f7f8fa;">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"
         style="background-color:#f7f8fa;padding:40px 16px;">
    <tr><td align="center">
      <table role="presentation" width="480" cellpadding="0" cellspacing="0"
             style="max-width:480px;width:100%;background-color:#ffffff;border-radius:16px;
                    border:1px solid #eceef1;font-family:{_FONT_STACK};">
        <tr>
          <td style="padding:32px 36px 0 36px;">
            {header}
          </td>
        </tr>
        {body}
        <tr>
          <td style="padding:20px 36px 26px 36px;border-top:1px solid #f3f4f6;
                     font-size:12px;line-height:1.7;color:#b0b6bf;">
            {footer}
          </td>
        </tr>
      </table>
    </td></tr>
  </table>
</body>
</html>"""
