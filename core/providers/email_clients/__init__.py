"""Built-in email provider adapters (log / SMTP)."""

from core.providers.email_clients.log_email import LogEmailProvider
from core.providers.email_clients.smtp import SmtpEmailProvider

__all__ = ["LogEmailProvider", "SmtpEmailProvider"]
