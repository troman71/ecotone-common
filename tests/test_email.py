"""Tests for ecotone_common.email."""

import logging
import smtplib
from unittest.mock import MagicMock, patch

import pytest

from ecotone_common.email import LogBackend, SendGridBackend, SmtpBackend, create_email_backend


def test_log_backend(caplog):
    backend = LogBackend()
    with caplog.at_level(logging.INFO):
        result = backend.send("test@example.com", "Hello", "<b>Hi</b>")
    assert result is True
    assert "test@example.com" in caplog.text
    assert "Hello" in caplog.text


def test_smtp_backend_sends():
    backend = SmtpBackend(
        host="smtp.test.com",
        port=587,
        username="user",
        password="pass",
        from_name="Test App",
    )
    with patch("ecotone_common.email.smtplib.SMTP") as mock_smtp:
        ctx = MagicMock()
        mock_smtp.return_value.__enter__ = MagicMock(return_value=ctx)
        mock_smtp.return_value.__exit__ = MagicMock(return_value=False)

        result = backend.send("to@example.com", "Subject", "<p>Body</p>")

    assert result is True
    ctx.starttls.assert_called_once()
    ctx.login.assert_called_once_with("user", "pass")
    ctx.sendmail.assert_called_once()
    args = ctx.sendmail.call_args[0]
    assert args[0] == "user"  # from
    assert args[1] == "to@example.com"  # to


def test_smtp_backend_custom_from():
    backend = SmtpBackend(
        host="smtp.test.com",
        port=587,
        username="user",
        password="pass",
        from_email="custom@example.com",
        from_name="Custom Name",
    )
    with patch("ecotone_common.email.smtplib.SMTP") as mock_smtp:
        ctx = MagicMock()
        mock_smtp.return_value.__enter__ = MagicMock(return_value=ctx)
        mock_smtp.return_value.__exit__ = MagicMock(return_value=False)

        backend.send("to@example.com", "Test", "<p>Test</p>")

    args = ctx.sendmail.call_args[0]
    assert args[0] == "custom@example.com"


def test_create_email_backend_sendgrid():
    backend = create_email_backend({"SENDGRID_API_KEY": "sg-key", "FROM_EMAIL": "a@b.com"})
    assert isinstance(backend, SendGridBackend)
    assert backend.api_key == "sg-key"


def test_create_email_backend_smtp():
    backend = create_email_backend(
        {
            "SMTP_HOST": "smtp.gmail.com",
            "SMTP_PORT": "587",
            "SMTP_USERNAME": "user",
            "SMTP_PASSWORD": "pass",
        }
    )
    assert isinstance(backend, SmtpBackend)
    assert backend.host == "smtp.gmail.com"


def test_create_email_backend_log_fallback():
    backend = create_email_backend({})
    assert isinstance(backend, LogBackend)


class _FakeGmailRejectingLogin:
    """Stands in for smtplib.SMTP: the server answers AUTH with 454 and then hangs up.

    This is the production failure shape: smtplib.login() swallows the first reply,
    tries the next AUTH method on a closed connection, and raises only
    "Connection unexpectedly closed".
    """

    def __init__(self, host, port):
        self._queue = [(454, b"4.7.0 Too many login attempts, please try again later.")]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def getreply(self):
        if not self._queue:
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")
        return self._queue.pop(0)

    def starttls(self):
        return (220, b"2.0.0 Ready to start TLS")

    def login(self, username, password):
        self.getreply()  # AUTH PLAIN: the real reply, which smtplib discards
        self.getreply()  # AUTH LOGIN: connection already closed

    def sendmail(self, *args):
        raise AssertionError("sendmail must not be reached")


def test_smtp_backend_failure_logs_step_and_server_reply(caplog):
    backend = SmtpBackend(host="smtp.test.com", port=587, username="user", password="s3cretpw")
    with patch("ecotone_common.email.smtplib.SMTP", _FakeGmailRejectingLogin):
        with caplog.at_level(logging.ERROR, logger="ecotone_common.email"):
            with pytest.raises(smtplib.SMTPServerDisconnected):
                backend.send("to@example.com", "Subject", "<p>Body</p>")

    assert "step=login" in caplog.text
    assert "454" in caplog.text
    assert "Too many login attempts" in caplog.text
    assert "s3cretpw" not in caplog.text


def test_smtp_backend_connect_failure_logs_connect_step(caplog):
    backend = SmtpBackend(host="smtp.test.com", port=587, username="user", password="s3cretpw")
    with patch(
        "ecotone_common.email.smtplib.SMTP",
        side_effect=smtplib.SMTPConnectError(421, b"4.7.0 Try again later, closing connection."),
    ):
        with caplog.at_level(logging.ERROR, logger="ecotone_common.email"):
            with pytest.raises(smtplib.SMTPConnectError):
                backend.send("to@example.com", "Subject", "<p>Body</p>")

    assert "step=connect" in caplog.text
    assert "421" in caplog.text
    assert "s3cretpw" not in caplog.text


def test_smtp_backend_failure_log_never_contains_password(caplog):
    """Even if a server echoed the credential back, it must not reach the log."""

    class _EchoingServer(_FakeGmailRejectingLogin):
        def __init__(self, host, port):
            self._queue = [(535, b"5.7.8 rejected s3cretpw czNjcmV0cHc=")]

    backend = SmtpBackend(host="smtp.test.com", port=587, username="user", password="s3cretpw")
    with patch("ecotone_common.email.smtplib.SMTP", _EchoingServer):
        with caplog.at_level(logging.ERROR, logger="ecotone_common.email"):
            with pytest.raises(smtplib.SMTPServerDisconnected):
                backend.send("to@example.com", "Subject", "<p>Body</p>")

    assert "535" in caplog.text
    assert "s3cretpw" not in caplog.text
    assert "czNjcmV0cHc=" not in caplog.text
