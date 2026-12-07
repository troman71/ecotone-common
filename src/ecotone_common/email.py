"""Email backends: SMTP, SendGrid, and log-only.

No Flask dependency. Caller provides configuration via constructor or factory.
"""

import base64
import logging
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

logger = logging.getLogger(__name__)


class EmailBackend:
    """Base email backend. Subclass and implement send()."""

    def send(self, to: str, subject: str, html_body: str) -> bool:
        """Send an email. Returns True on success."""
        raise NotImplementedError


class SmtpBackend(EmailBackend):
    """Send email via SMTP (e.g. Gmail)."""

    def __init__(
        self,
        host: str,
        port: int,
        username: str,
        password: str,
        from_email: str = None,
        from_name: str = None,
    ):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.from_email = from_email or username
        self.from_name = from_name

    def send(self, to: str, subject: str, html_body: str) -> bool:
        msg = MIMEMultipart("alternative")
        from_header = f"{self.from_name} <{self.from_email}>" if self.from_name else self.from_email
        msg["From"] = from_header
        msg["To"] = to
        msg["Subject"] = subject
        msg.attach(MIMEText(html_body, "html"))

        # On failure, log which step failed and what the server actually said, then
        # re-raise unchanged. smtplib.login() tries each AUTH method in turn and
        # raises only the last error, so a server that answers the first AUTH with a
        # real reason and then hangs up surfaces as "Connection unexpectedly closed".
        replies = []
        step = "connect"
        try:
            with smtplib.SMTP(self.host, self.port) as server:
                self._record_replies(server, replies, lambda: step)
                step = "starttls"
                server.starttls()
                step = "login"
                server.login(self.username, self.password)
                step = "sendmail"
                server.sendmail(self.from_email, to, msg.as_string())
                step = "quit"
        except Exception as exc:
            logger.error(
                "SMTP send failed: step=%s host=%s port=%s to=%s error=%s: %s; server replies: %s",
                step,
                self.host,
                self.port,
                to,
                type(exc).__name__,
                self._scrub(str(exc)),
                "; ".join(replies) if replies else "(none recorded)",
            )
            raise

        logger.info("SMTP email sent to %s: %s", to, subject)
        return True

    def _scrub(self, text: str) -> str:
        """Remove the password, in plain or base64 form, from text bound for the log."""
        if not self.password:
            return text
        secrets = {self.password, base64.b64encode(self.password.encode()).decode()}
        if self.username:
            plain = f"\0{self.username}\0{self.password}".encode()
            secrets.add(base64.b64encode(plain).decode())
        for secret in secrets:
            text = text.replace(secret, "[redacted]")
        return text

    def _record_replies(self, server, replies: list, current_step) -> None:
        """Wrap server.getreply so every server reply is kept as 'step: code text'."""
        original = server.getreply

        def recording_getreply():
            code, message = original()
            shown = message.decode("utf-8", "replace") if isinstance(message, bytes) else message
            text = self._scrub(" ".join(str(shown).split()))[:300]
            replies.append(f"{current_step()}: {code} {text}")
            return code, message

        server.getreply = recording_getreply


class SendGridBackend(EmailBackend):
    """Send email via SendGrid API."""

    def __init__(self, api_key: str, from_email: str, from_name: str = None):
        self.api_key = api_key
        self.from_email = from_email
        self.from_name = from_name

    def send(self, to: str, subject: str, html_body: str) -> bool:
        import sendgrid
        from sendgrid.helpers.mail import Content, Email, Mail, To

        sg = sendgrid.SendGridAPIClient(api_key=self.api_key)

        from_addr = (
            Email(self.from_email, self.from_name) if self.from_name else Email(self.from_email)
        )
        message = Mail(
            from_email=from_addr,
            to_emails=To(to),
            subject=subject,
            html_content=Content("text/html", html_body),
        )

        response = sg.send(message)
        if response.status_code in (200, 201, 202):
            logger.info("SendGrid email sent to %s: %s", to, subject)
            return True

        logger.error("SendGrid error: %s", response.status_code)
        return False


class LogBackend(EmailBackend):
    """Dev mode: log email to console instead of sending."""

    def send(self, to: str, subject: str, html_body: str) -> bool:
        logger.info(
            "\n========== EMAIL (DEV MODE) ==========\n"
            "To: %s\nSubject: %s\nBody:\n%s\n"
            "======================================",
            to,
            subject,
            html_body,
        )
        return True


def create_email_backend(config: dict) -> EmailBackend:
    """Factory: create the appropriate backend from a config dict.

    Checks keys in order:
        - SENDGRID_API_KEY → SendGridBackend
        - SMTP_HOST → SmtpBackend
        - otherwise → LogBackend
    """
    if config.get("SENDGRID_API_KEY"):
        return SendGridBackend(
            api_key=config["SENDGRID_API_KEY"],
            from_email=config.get("FROM_EMAIL", "noreply@ecotone-partners.com"),
            from_name=config.get("FROM_NAME"),
        )

    if config.get("SMTP_HOST"):
        return SmtpBackend(
            host=config["SMTP_HOST"],
            port=int(config.get("SMTP_PORT", 587)),
            username=config.get("SMTP_USERNAME", ""),
            password=config.get("SMTP_PASSWORD", ""),
            from_email=config.get("FROM_EMAIL"),
            from_name=config.get("FROM_NAME"),
        )

    return LogBackend()
