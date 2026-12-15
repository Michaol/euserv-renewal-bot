# Test suite for Euserv Renewal Bot
import imaplib
import re
import ssl
import sys
from datetime import date
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
import requests
from bs4 import BeautifulSoup

import Euserv_Renewal
from Euserv_Renewal import (
    API_TIMEOUT_SECONDS,
    CAPTCHA_PROMPT,
    EMAIL_CHECK_INTERVAL,
    EMAIL_MAX_RETRIES,
    EUSERV_BASE_URL,
    EUSERV_CAPTCHA_URL,
    EUSERV_ORIGIN,
    EXIT_FAILURE,
    EXIT_SKIPPED,
    EXIT_SUCCESS,
    HTTP_TIMEOUT_SECONDS,
    LOGIN_SUCCESS_INDICATORS,
    RETRY_DELAY_SECONDS,
    TRUECAPTCHA_API_URL,
    TWO_FA_PROMPT,
    TWO_FA_PROMPTS,
    UNKNOWN_DATE,
    BotConfig,
    CaptchaError,
    LoginError,
    LogLevel,
    PinRetrievalError,
    RenewalBot,
    RenewalError,
    _extract_ca_issuers_from_der,
    _fetch_aia_intermediate,
    _format_imap_date,
    _infer_smtp_host,
    _is_safe_aia_url,
    _IMAP_MONTHS,
    _parse_smtp_port,
    _sanitize_debug_html,
    _SSLContextAdapter,
)


class TestRenewalBotInit:
    """Test RenewalBot initialization"""

    def test_init_default_values(self):
        bot = RenewalBot()
        assert bot.log_messages == []
        assert bot.current_login_attempt == 1
        assert bot.session is None
        assert bot.sess_id is None
        assert bot._ocr is None

    def test_log_method(self):
        bot = RenewalBot()
        bot.log("Test message")
        assert len(bot.log_messages) == 1
        assert "Test message" in bot.log_messages[0]

    def test_log_with_level(self):
        bot = RenewalBot()
        bot.log("Success!", LogLevel.SUCCESS)
        assert "✅" in bot.log_messages[0]

        bot.log("Error!", LogLevel.ERROR)
        assert "❌" in bot.log_messages[1]


class TestIsLoginSuccess:
    """Test _is_login_success static method"""

    def test_success_with_hello(self):
        assert RenewalBot._is_login_success("Hello, user!") is True

    def test_success_with_confirm(self):
        assert (
            RenewalBot._is_login_success("Confirm or change your customer data here")
            is True
        )

    def test_failure_no_indicators(self):
        assert RenewalBot._is_login_success("Login failed") is False
        assert RenewalBot._is_login_success("Error occurred") is False

    def test_empty_string(self):
        assert RenewalBot._is_login_success("") is False


class TestExtractEmailBody:
    """Test _extract_email_body static method"""

    def test_simple_text_email(self):
        msg = MIMEText("Hello, this is a test email body.", "plain", "utf-8")
        body = RenewalBot._extract_email_body(msg)
        assert "Hello" in body
        assert "test email body" in body

    def test_empty_body(self):
        msg = MIMEText("", "plain", "utf-8")
        body = RenewalBot._extract_email_body(msg)
        assert body == ""

    def test_skips_attachment_parts(self):
        msg = MIMEMultipart("mixed")
        attachment = MIMEText("PIN:\n999999", "plain", "utf-8")
        attachment.add_header("Content-Disposition", "attachment", filename="pin.txt")
        msg.attach(attachment)
        msg.attach(MIMEText("Real body PIN: 123456", "plain", "utf-8"))

        body = RenewalBot._extract_email_body(msg)

        assert "Real body PIN: 123456" in body
        assert "999999" not in body

    def test_falls_back_to_text_html_part(self):
        msg = MIMEMultipart("mixed")
        attachment = MIMEText("attachment-only marker", "plain", "utf-8")
        attachment.add_header("Content-Disposition", "attachment", filename="a.txt")
        msg.attach(attachment)
        msg.attach(
            MIMEText(
                "<html><body><p>Hello <b>HTML</b> body</p></body></html>",
                "html",
                "utf-8",
            )
        )

        body = RenewalBot._extract_email_body(msg)

        assert "Hello" in body
        assert "HTML" in body
        assert "<" not in body
        assert "attachment-only marker" not in body


class TestValidateConfig:
    """Test validate_config with BotConfig injection"""

    @staticmethod
    def _complete_config() -> BotConfig:
        return BotConfig(
            euserv_username="user@example.com",
            euserv_password="euserv-secret",
            email_host="imap.example.com",
            email_username="sender@example.com",
            email_password="email-secret",
        )

    def test_returns_tuple(self):
        bot = RenewalBot(BotConfig())
        result = bot.validate_config()
        assert isinstance(result, tuple)
        assert len(result) == 2
        assert isinstance(result[0], bool)
        assert isinstance(result[1], list)

    def test_complete_config_passes(self):
        bot = RenewalBot(self._complete_config())
        assert bot.validate_config() == (True, [])

    def test_missing_all_required_fields(self):
        bot = RenewalBot(BotConfig())
        ok, missing = bot.validate_config()
        assert ok is False
        assert missing == [
            "EUSERV_USERNAME",
            "EUSERV_PASSWORD",
            "EMAIL_HOST",
            "EMAIL_USERNAME",
            "EMAIL_PASSWORD",
        ]

    def test_missing_some_required_fields(self):
        config = self._complete_config()
        config.euserv_password = ""
        config.email_username = ""
        bot = RenewalBot(config)
        ok, missing = bot.validate_config()
        assert ok is False
        assert missing == ["EUSERV_PASSWORD", "EMAIL_USERNAME"]


class TestCleanup:
    """Test _cleanup method"""

    def test_cleanup_with_session(self):
        bot = RenewalBot()
        mock_session = Mock()
        bot.session = mock_session
        bot._cleanup()
        mock_session.close.assert_called_once()
        assert bot.session is None

    def test_cleanup_without_session(self):
        bot = RenewalBot()
        bot.session = None
        # Should not raise
        bot._cleanup()
        assert bot.session is None


class TestConstants:
    """Test that constants are properly defined"""

    def test_exit_codes(self):
        assert EXIT_SUCCESS == 0
        assert EXIT_FAILURE == 1
        assert EXIT_SKIPPED == 2

    def test_urls(self):
        assert "euserv.com" in EUSERV_BASE_URL
        assert "euserv.com" in EUSERV_CAPTCHA_URL
        assert "apitruecaptcha.org" in TRUECAPTCHA_API_URL

    def test_prompts(self):
        assert "captcha" in CAPTCHA_PROMPT.lower()
        assert "PIN" in TWO_FA_PROMPT

    def test_login_indicators(self):
        assert "Hello" in LOGIN_SUCCESS_INDICATORS
        assert len(LOGIN_SUCCESS_INDICATORS) >= 2


class TestPrewarmOcr:
    """Test prewarm_ocr success/warning behavior and run() non-invocation"""

    def test_prewarm_ocr_success_logs_success(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        fake_ocr = object()
        get_ocr = Mock(return_value=fake_ocr)
        monkeypatch.setattr(bot, "_get_ocr", get_ocr)

        bot.prewarm_ocr()

        get_ocr.assert_called_once_with()
        assert any("正在预加载 OCR 模型" in msg for msg in bot.log_messages)
        assert any(
            msg.startswith("✅") and "OCR 模型预加载完成" in msg
            for msg in bot.log_messages
        )

    def test_prewarm_ocr_logs_warning_on_exception(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        get_ocr = Mock(side_effect=RuntimeError("ddddocr model missing"))
        monkeypatch.setattr(bot, "_get_ocr", get_ocr)

        bot.prewarm_ocr()

        get_ocr.assert_called_once_with()
        warnings = [msg for msg in bot.log_messages if "OCR 预加载失败" in msg]
        assert len(warnings) == 1
        assert warnings[0].startswith("⚠️")
        assert "ddddocr model missing" in warnings[0]

    def test_captcha_solver_prewarm_uses_default_getter(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        solver_get_ocr = Mock(side_effect=RuntimeError("solver boom"))
        monkeypatch.setattr(bot._captcha_solver, "_get_ocr", solver_get_ocr)

        bot._captcha_solver.prewarm_ocr()

        solver_get_ocr.assert_called_once_with()
        assert any("OCR 预加载失败" in msg for msg in bot.log_messages)

    def test_run_does_not_unconditionally_call_prewarm_ocr(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        prewarm = Mock()
        monkeypatch.setattr(bot, "prewarm_ocr", prewarm)
        monkeypatch.setattr(bot, "validate_config", Mock(return_value=(True, [])))
        monkeypatch.setattr(bot, "_perform_login", Mock())
        monkeypatch.setattr(
            bot,
            "_get_servers",
            Mock(return_value=[{"id": "1", "renewable": True, "date": None}]),
        )
        monkeypatch.setattr(bot, "_process_server_renewals", Mock(return_value=True))
        monkeypatch.setattr(bot, "_safe_refresh_session", Mock())
        monkeypatch.setattr(bot, "_check_post_renewal_status", Mock(return_value=True))
        monkeypatch.setattr(bot, "_cleanup", Mock())
        monkeypatch.setattr(bot, "send_status_email", Mock())

        result = bot.run()

        assert result == EXIT_SUCCESS
        prewarm.assert_not_called()


def _make_smtp_instance() -> MagicMock:
    """Create a mock SMTP client that works as a context manager."""
    instance = MagicMock()
    instance.__enter__.return_value = instance
    instance.__exit__.return_value = False
    return instance


def _make_email_config(
    *,
    port: int = 587,
    notification_email: str = "recipient@example.com",
    email_username: str = "sender@example.com",
    email_password: str = "secret",
    smtp_host: str = "smtp.example.com",
) -> BotConfig:
    """Create a BotConfig suitable for EmailNotifier tests."""
    return BotConfig(
        notification_email=notification_email,
        email_username=email_username,
        email_password=email_password,
        smtp_host=smtp_host,
        smtp_port=port,
    )


def _build_iso8859_pin_email() -> bytes:
    """Build a raw RFC822 email encoded as iso-8859-1 with German umlauts."""
    return (
        b"From: no-reply@euserv.com\r\n"
        b"To: user@example.com\r\n"
        b"Subject: EUserv - PIN for the Confirmation of a Security Check\r\n"
        b"MIME-Version: 1.0\r\n"
        b"Content-Type: text/plain; charset=iso-8859-1\r\n"
        b"Content-Transfer-Encoding: 8bit\r\n"
        b"\r\n"
        b"Gr\xfc\xdfe aus M\xfcnchen, Best\xe4tigung\r\n"
        b"PIN:\r\n123456\r\n"
    )


class TestImapDateFormat:
    """Test locale-independent IMAP date formatting"""

    def test_imap_months_are_english_abbreviations(self):
        assert _IMAP_MONTHS == (
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        )

    def test_format_imap_date_all_months(self):
        expected = [
            "Jan",
            "Feb",
            "Mar",
            "Apr",
            "May",
            "Jun",
            "Jul",
            "Aug",
            "Sep",
            "Oct",
            "Nov",
            "Dec",
        ]
        for month, name in enumerate(expected, start=1):
            assert _format_imap_date(date(2025, month, 5)) == f"05-{name}-2025"
        assert _format_imap_date(date(2025, 12, 31)) == "31-Dec-2025"

    def test_pin_search_criteria_uses_yesterday(self, monkeypatch):
        class _FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2025, 3, 1)

        monkeypatch.setattr(Euserv_Renewal, "date", _FixedDate)
        criteria = RenewalBot._build_pin_search_criteria()
        assert 'SINCE "28-Feb-2025"' in criteria
        assert 'FROM "no-reply@euserv.com"' in criteria


class TestFetchPinFromEmail:
    """Test IMAP UID search, min_uid filtering, and non-UTF-8 decoding"""

    def test_decodes_iso8859_1_email_without_unicode_error(self):
        raw_bytes = _build_iso8859_pin_email()
        mail = MagicMock()
        mail.uid.side_effect = [
            ("OK", [b"101"]),
            ("OK", [(b"1 (RFC822 {123})", raw_bytes)]),
        ]
        bot = RenewalBot()

        pin = bot._fetch_pin_from_email(
            mail, '(SINCE "01-Jan-2025")', min_uid=100
        )

        assert pin == "123456"
        mail.search.assert_not_called()
        mail.fetch.assert_not_called()
        assert mail.uid.call_args_list[0][0] == (
            "search",
            None,
            '(SINCE "01-Jan-2025")',
        )
        assert mail.uid.call_args_list[1][0] == ("fetch", "101", "(RFC822)")

    def test_filters_out_uids_not_greater_than_min_uid(self):
        raw_bytes = _build_iso8859_pin_email()
        mail = MagicMock()
        mail.uid.side_effect = [
            ("OK", [b"5 10 12"]),
            ("OK", [(b"1 (RFC822 {123})", raw_bytes)]),
        ]
        bot = RenewalBot()

        pin = bot._fetch_pin_from_email(mail, "(SINCE ...)", min_uid=10)

        assert pin == "123456"
        assert mail.uid.call_args_list[1][0] == ("fetch", "12", "(RFC822)")

    def test_returns_none_when_no_uid_above_min_uid(self):
        mail = MagicMock()
        mail.uid.return_value = ("OK", [b"5 10 12"])
        bot = RenewalBot()

        assert bot._fetch_pin_from_email(mail, "(SINCE ...)", min_uid=12) is None
        mail.uid.assert_called_once_with("search", None, "(SINCE ...)")

    def test_get_latest_pin_email_uid_returns_max_and_logs_out(self, monkeypatch):
        mail = MagicMock()
        mail.uid.return_value = ("OK", [b"3 7 9"])
        factory = MagicMock(return_value=mail)
        monkeypatch.setattr(Euserv_Renewal.imaplib, "IMAP4_SSL", factory)
        bot = RenewalBot()

        uid = bot._get_latest_pin_email_uid('(SINCE "01-Jan-2025")')

        assert uid == 9
        mail.login.assert_called_once()
        mail.select.assert_called_once_with("inbox")
        mail.uid.assert_called_once_with("search", None, '(SINCE "01-Jan-2025")')
        mail.logout.assert_called_once()

    def test_get_latest_pin_email_uid_returns_zero_when_empty(self, monkeypatch):
        mail = MagicMock()
        mail.uid.return_value = ("OK", [b""])
        monkeypatch.setattr(
            Euserv_Renewal.imaplib, "IMAP4_SSL", MagicMock(return_value=mail)
        )
        bot = RenewalBot()

        assert bot._get_latest_pin_email_uid("(SINCE ...)") == 0
        mail.logout.assert_called_once()


class TestRenewBaselineSnapshot:
    """Test _renew snapshots baseline UID before step2"""

    @staticmethod
    def _make_response(json_payload=None):
        response = Mock()
        response.raise_for_status = Mock()
        response.text = ""
        response.json.return_value = json_payload if json_payload is not None else {}
        return response

    def test_renew_snapshots_baseline_uid_before_step2(self, monkeypatch):
        bot = RenewalBot()
        bot.sess_id = "test-session"
        bot.session = MagicMock()
        order = []

        def fake_get_latest_uid(search_criteria):
            order.append("baseline")
            return 42

        def fake_get_pin(min_uid=0):
            order.append(("get_pin", min_uid))
            return "123456"

        monkeypatch.setattr(bot, "_get_latest_pin_email_uid", fake_get_latest_uid)
        monkeypatch.setattr(bot, "_get_pin_from_gmail", fake_get_pin)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", lambda _: None)

        def fake_post(url, headers=None, data=None, timeout=None):
            subaction = data.get("subaction") if data else None
            order.append(("post", subaction))
            if subaction == "kc2_security_password_get_token":
                return self._make_response(
                    {"rs": "success", "token": {"value": "token-value"}}
                )
            return self._make_response()

        bot.session.post.side_effect = fake_post

        bot._renew("12345")

        step2_index = order.index(("post", "show_kc2_security_password_dialog"))
        baseline_index = order.index("baseline")
        get_pin_index = order.index(("get_pin", 42))
        assert baseline_index < step2_index < get_pin_index
        assert bot.session.post.call_count == 4

    def test_renew_baseline_lookup_failure_falls_back_to_zero(self, monkeypatch):
        bot = RenewalBot()
        bot.sess_id = "test-session"
        bot.session = MagicMock()

        def fail_baseline(search_criteria):
            raise imaplib.IMAP4.error("baseline lookup failed")

        get_pin = Mock(return_value="123456")
        monkeypatch.setattr(bot, "_get_latest_pin_email_uid", fail_baseline)
        monkeypatch.setattr(bot, "_get_pin_from_gmail", get_pin)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", lambda _: None)
        bot.session.post.side_effect = lambda url, headers=None, data=None, timeout=None: (
            self._make_response({"rs": "success", "token": {"value": "token-value"}})
            if data and data.get("subaction") == "kc2_security_password_get_token"
            else self._make_response()
        )

        bot._renew("12345")

        get_pin.assert_called_once_with(min_uid=0)
        assert any("基线" in msg for msg in bot.log_messages)


class TestSendStatusEmail:
    """Test send_status_email SMTP/TLS/SSL, context manager, and error handling"""

    def test_uses_smtp_with_starttls_on_port_587(self, monkeypatch):
        instance = _make_smtp_instance()
        smtp_cls = MagicMock(return_value=instance)
        ssl_cls = MagicMock()
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP", smtp_cls)
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP_SSL", ssl_cls)
        bot = RenewalBot(_make_email_config(port=587))

        bot.send_status_email("成功")

        smtp_cls.assert_called_once_with(
            "smtp.example.com", 587, timeout=HTTP_TIMEOUT_SECONDS
        )
        ssl_cls.assert_not_called()
        instance.__enter__.assert_called_once()
        instance.__exit__.assert_called_once()
        assert instance.ehlo.call_count == 2
        instance.starttls.assert_called_once()
        instance.login.assert_called_once_with("sender@example.com", "secret")
        instance.sendmail.assert_called_once()
        assert instance.sendmail.call_args[0][0] == "sender@example.com"
        assert instance.sendmail.call_args[0][1] == ["recipient@example.com"]

    def test_uses_smtp_ssl_on_port_465(self, monkeypatch):
        instance = _make_smtp_instance()
        smtp_cls = MagicMock()
        ssl_cls = MagicMock(return_value=instance)
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP", smtp_cls)
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP_SSL", ssl_cls)
        bot = RenewalBot(_make_email_config(port=465))

        bot.send_status_email("成功")

        ssl_cls.assert_called_once_with(
            "smtp.example.com", 465, timeout=HTTP_TIMEOUT_SECONDS
        )
        smtp_cls.assert_not_called()
        instance.__enter__.assert_called_once()
        instance.__exit__.assert_called_once()
        instance.starttls.assert_not_called()
        instance.login.assert_called_once_with("sender@example.com", "secret")
        instance.sendmail.assert_called_once()

    @pytest.mark.parametrize(
        "exc",
        [OSError("dns failure"), TimeoutError("connection timed out")],
    )
    def test_catches_os_errors_from_smtp_connection(self, monkeypatch, exc):
        monkeypatch.setattr(
            Euserv_Renewal.smtplib, "SMTP", MagicMock(side_effect=exc)
        )
        bot = RenewalBot(_make_email_config(port=587))

        bot.send_status_email("失败")

        assert any("发送邮件失败" in msg for msg in bot.log_messages)

    @pytest.mark.parametrize(
        "exc",
        [OSError("socket error"), TimeoutError("login timed out")],
    )
    def test_catches_errors_inside_context_manager_and_exits(self, monkeypatch, exc):
        instance = _make_smtp_instance()
        instance.login.side_effect = exc
        monkeypatch.setattr(
            Euserv_Renewal.smtplib, "SMTP", MagicMock(return_value=instance)
        )
        bot = RenewalBot(_make_email_config(port=587))

        bot.send_status_email("失败")

        instance.__enter__.assert_called_once()
        instance.__exit__.assert_called_once()
        assert any("发送邮件失败" in msg for msg in bot.log_messages)

    @pytest.mark.parametrize(
        "field", ["notification_email", "email_username", "email_password"]
    )
    def test_skips_when_required_email_settings_missing(self, monkeypatch, field):
        smtp_cls = MagicMock()
        ssl_cls = MagicMock()
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP", smtp_cls)
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP_SSL", ssl_cls)
        bot = RenewalBot(_make_email_config(**{field: ""}))

        bot.send_status_email("成功")

        smtp_cls.assert_not_called()
        ssl_cls.assert_not_called()
        assert any("Secrets未设置" in msg for msg in bot.log_messages)

    def test_skips_when_smtp_host_missing(self, monkeypatch):
        smtp_cls = MagicMock()
        ssl_cls = MagicMock()
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP", smtp_cls)
        monkeypatch.setattr(Euserv_Renewal.smtplib, "SMTP_SSL", ssl_cls)
        bot = RenewalBot(_make_email_config(smtp_host=""))

        bot.send_status_email("成功")

        smtp_cls.assert_not_called()
        ssl_cls.assert_not_called()
        assert any("无法推断 SMTP 服务器地址" in msg for msg in bot.log_messages)


class TestSmtpConfigHelpers:
    """Test _parse_smtp_port and _infer_smtp_host"""

    @pytest.mark.parametrize(
        ("raw", "default", "expected"),
        [
            ("465", 587, 465),
            (" 2525 ", 587, 2525),
            ("1", 587, 1),
            ("65535", 587, 65535),
            ("abc", 587, 587),
            ("12.5", 587, 587),
            ("0", 587, 587),
            ("65536", 587, 587),
            ("-1", 587, 587),
            ("", 587, 587),
            ("   ", 587, 587),
            (None, 587, 587),
            ("invalid", 2525, 2525),
        ],
    )
    def test_parse_smtp_port(self, raw, default, expected):
        assert _parse_smtp_port(raw, default) == expected

    def test_parse_smtp_port_defaults_to_587(self):
        assert _parse_smtp_port("not-a-port") == 587
        assert _parse_smtp_port("2525") == 2525

    @pytest.mark.parametrize(
        ("host", "expected"),
        [
            ("imap.example.com", "smtp.example.com"),
            ("IMAP.EXAMPLE.COM", "smtp.EXAMPLE.COM"),
            ("Imap.Example.com", "smtp.Example.com"),
            ("myimap.example.com", "myimap.example.com"),
            ("imap.example.com ", "smtp.example.com"),
            ("", ""),
            ("   ", ""),
            (None, ""),
        ],
    )
    def test_infer_smtp_host(self, host, expected):
        assert _infer_smtp_host(host) == expected


class TestBotConfigFromEnv:
    """Test BotConfig.from_env environment variable loading"""

    ENV_KEYS = (
        "EUSERV_USERNAME",
        "EUSERV_PASSWORD",
        "EUSERV_2FA",
        "CAPTCHA_USERID",
        "CAPTCHA_APIKEY",
        "EMAIL_HOST",
        "EMAIL_USERNAME",
        "EMAIL_PASSWORD",
        "NOTIFICATION_EMAIL",
        "SMTP_HOST",
        "SMTP_PORT",
        "GITHUB_OUTPUT",
    )

    @classmethod
    def _clear_env(cls, monkeypatch):
        for key in cls.ENV_KEYS:
            monkeypatch.delenv(key, raising=False)

    def test_from_env_reads_all_environment_values(self, monkeypatch):
        self._clear_env(monkeypatch)
        env_values = {
            "EUSERV_USERNAME": "user@example.com",
            "EUSERV_PASSWORD": "euserv-secret",
            "EUSERV_2FA": "JBSWY3DPEHPK3PXP",
            "CAPTCHA_USERID": "captcha-user",
            "CAPTCHA_APIKEY": "captcha-key",
            "EMAIL_HOST": "imap.example.com",
            "EMAIL_USERNAME": "mail-user",
            "EMAIL_PASSWORD": "mail-secret",
            "NOTIFICATION_EMAIL": "notify@example.com",
            "SMTP_HOST": "smtp.custom.example.com",
            "SMTP_PORT": "2525",
            "GITHUB_OUTPUT": "/tmp/github_output",
        }
        for key, value in env_values.items():
            monkeypatch.setenv(key, value)

        config = BotConfig.from_env()

        assert config == BotConfig(
            euserv_username="user@example.com",
            euserv_password="euserv-secret",
            euserv_2fa="JBSWY3DPEHPK3PXP",
            captcha_userid="captcha-user",
            captcha_apikey="captcha-key",
            email_host="imap.example.com",
            email_username="mail-user",
            email_password="mail-secret",
            notification_email="notify@example.com",
            smtp_host="smtp.custom.example.com",
            smtp_port=2525,
            github_output="/tmp/github_output",
        )

    def test_from_env_infers_smtp_host_from_email_host(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setattr(Euserv_Renewal, "SMTP_HOST", "")
        monkeypatch.setenv("EMAIL_HOST", "imap.gmail.com")

        config = BotConfig.from_env()

        assert config.email_host == "imap.gmail.com"
        assert config.smtp_host == "smtp.gmail.com"

    def test_from_env_parses_smtp_port_and_falls_back_on_invalid_value(
        self, monkeypatch
    ):
        self._clear_env(monkeypatch)
        monkeypatch.setattr(Euserv_Renewal, "SMTP_HOST", "")
        monkeypatch.setattr(Euserv_Renewal, "SMTP_PORT", 587)
        monkeypatch.setenv("EMAIL_HOST", "imap.example.com")
        monkeypatch.setenv("SMTP_PORT", "not-a-port")

        config = BotConfig.from_env()

        assert config.smtp_port == 587
        assert config.smtp_host == "smtp.example.com"

    def test_from_env_uses_module_smtp_port_when_env_is_empty(self, monkeypatch):
        self._clear_env(monkeypatch)
        monkeypatch.setattr(Euserv_Renewal, "SMTP_HOST", "")
        monkeypatch.setattr(Euserv_Renewal, "SMTP_PORT", 465)
        monkeypatch.setenv("EMAIL_HOST", "imap.example.com")
        monkeypatch.setenv("SMTP_PORT", "")

        config = BotConfig.from_env()

        assert config.smtp_port == 465
        assert config.smtp_host == "smtp.example.com"


class TestPerformLogin:
    """Test _perform_login retry strategy and CaptchaError retries"""

    def test_configures_retry_adapter_and_retries_on_captcha_error(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        session_instance = MagicMock()
        session_cls = MagicMock(return_value=session_instance)
        retry_instance = MagicMock()
        retry_cls = MagicMock(return_value=retry_instance)
        adapter_instance = MagicMock()
        adapter_cls = MagicMock(return_value=adapter_instance)
        monkeypatch.setattr(Euserv_Renewal.requests, "Session", session_cls)
        monkeypatch.setattr(Euserv_Renewal, "Retry", retry_cls)
        monkeypatch.setattr(Euserv_Renewal, "HTTPAdapter", adapter_cls)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)
        attempt_login = Mock(
            side_effect=[CaptchaError("captcha failed"), CaptchaError("again"), True]
        )
        monkeypatch.setattr(bot, "_attempt_login", attempt_login)

        bot._perform_login()

        retry_cls.assert_called_once_with(
            total=2,
            backoff_factor=1,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET", "HEAD"],
        )
        adapter_cls.assert_called_once_with(max_retries=retry_instance)
        session_cls.assert_called_once_with()
        session_instance.mount.assert_called_once_with("https://", adapter_instance)
        assert bot.session is session_instance
        assert bot.current_login_attempt == 3
        assert attempt_login.call_count == 3
        assert [c.args for c in sleep_mock.call_args_list] == [
            (RETRY_DELAY_SECONDS,),
            (RETRY_DELAY_SECONDS,),
        ]
        assert sum("登录尝试失败" in msg for msg in bot.log_messages) == 2

    def test_raises_login_error_after_all_captcha_error_attempts(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        monkeypatch.setattr(
            Euserv_Renewal.requests, "Session", MagicMock(return_value=MagicMock())
        )
        monkeypatch.setattr(Euserv_Renewal, "Retry", MagicMock())
        monkeypatch.setattr(Euserv_Renewal, "HTTPAdapter", MagicMock())
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)
        attempt_login = Mock(
            side_effect=[
                CaptchaError("first"),
                CaptchaError("second"),
                CaptchaError("third"),
            ]
        )
        monkeypatch.setattr(bot, "_attempt_login", attempt_login)

        with pytest.raises(LoginError, match="登录失败次数过多"):
            bot._perform_login()

        assert attempt_login.call_count == 3
        assert [c.args for c in sleep_mock.call_args_list] == [
            (RETRY_DELAY_SECONDS,),
            (RETRY_DELAY_SECONDS,),
        ]


class TestCaptchaSolver:
    """Test CaptchaSolver retry, API, and OCR range behavior"""

    def test_solve_attempt_three_api_failure_does_not_call_api_twice(self, monkeypatch):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        bot.current_login_attempt = 3
        local_mock = Mock(return_value=None)
        api_mock = Mock(return_value=None)
        monkeypatch.setattr(bot, "_solve_captcha_local", local_mock)
        monkeypatch.setattr(bot, "_solve_captcha_api", api_mock)

        with pytest.raises(CaptchaError, match="均无法识别验证码"):
            bot._solve_captcha(b"image-bytes")

        api_mock.assert_called_once_with(b"image-bytes")
        local_mock.assert_called_once_with(b"image-bytes")

    def test_solve_attempt_three_api_failure_falls_back_to_local_success(
        self, monkeypatch
    ):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        bot.current_login_attempt = 3
        local_mock = Mock(return_value="42")
        api_mock = Mock(return_value=None)
        monkeypatch.setattr(bot, "_solve_captcha_local", local_mock)
        monkeypatch.setattr(bot, "_solve_captcha_api", api_mock)

        assert bot._solve_captcha(b"image-bytes") == "42"
        api_mock.assert_called_once_with(b"image-bytes")
        local_mock.assert_called_once_with(b"image-bytes")

    def test_solve_uses_api_when_local_fails_before_attempt_three(self, monkeypatch):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        bot.current_login_attempt = 1
        local_mock = Mock(return_value=None)
        api_mock = Mock(return_value="77")
        monkeypatch.setattr(bot, "_solve_captcha_local", local_mock)
        monkeypatch.setattr(bot, "_solve_captcha_api", api_mock)

        assert bot._solve_captcha(b"image-bytes") == "77"
        local_mock.assert_called_once_with(b"image-bytes")
        api_mock.assert_called_once_with(b"image-bytes")

    def test_solve_raises_when_api_not_configured(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        bot.current_login_attempt = 1
        local_mock = Mock(return_value=None)
        api_mock = Mock()
        monkeypatch.setattr(bot, "_solve_captcha_local", local_mock)
        monkeypatch.setattr(bot, "_solve_captcha_api", api_mock)

        with pytest.raises(CaptchaError, match="未配置 API 凭据"):
            bot._solve_captcha(b"image-bytes")

        api_mock.assert_not_called()

    def test_solve_captcha_api_handles_non_dict_json_with_sleep(self, monkeypatch):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = ["unexpected"]
        post_mock = Mock(return_value=response)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.requests, "post", post_mock)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        result = bot._solve_captcha_api(b"image-bytes")

        assert result is None
        assert post_mock.call_count == 3
        assert response.raise_for_status.call_count == 3
        assert post_mock.call_args.kwargs["url"] == TRUECAPTCHA_API_URL
        assert post_mock.call_args.kwargs["timeout"] == API_TIMEOUT_SECONDS
        assert [c.args for c in sleep_mock.call_args_list] == [
            (RETRY_DELAY_SECONDS,),
            (RETRY_DELAY_SECONDS,),
        ]
        assert sum("API返回格式异常" in msg for msg in bot.log_messages) == 3

    def test_solve_captcha_api_handles_empty_result_with_sleep(self, monkeypatch):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {"result": ""}
        post_mock = Mock(return_value=response)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.requests, "post", post_mock)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        result = bot._solve_captcha_api(b"image-bytes")

        assert result is None
        assert post_mock.call_count == 3
        assert [c.args for c in sleep_mock.call_args_list] == [
            (RETRY_DELAY_SECONDS,),
            (RETRY_DELAY_SECONDS,),
        ]
        assert sum("API未返回识别结果" in msg for msg in bot.log_messages) == 3

    def test_solve_captcha_api_solves_math_without_sleep(self, monkeypatch):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {"result": "3+4="}
        post_mock = Mock(return_value=response)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.requests, "post", post_mock)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        assert bot._solve_captcha_api(b"image-bytes") == "7"
        post_mock.assert_called_once()
        sleep_mock.assert_not_called()

    def test_solve_captcha_api_returns_none_immediately_on_status_error(
        self, monkeypatch
    ):
        bot = RenewalBot(BotConfig(captcha_userid="user", captcha_apikey="key"))
        response = Mock()
        response.raise_for_status = Mock()
        response.json.return_value = {"status": "error", "message": "bad key"}
        post_mock = Mock(return_value=response)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.requests, "post", post_mock)
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        assert bot._solve_captcha_api(b"image-bytes") is None
        post_mock.assert_called_once()
        sleep_mock.assert_not_called()
        assert any("API返回错误: bad key" in msg for msg in bot.log_messages)

    def test_get_ocr_sets_ranges_once_across_local_solves(self, monkeypatch):
        fake_ocr = MagicMock()
        fake_ocr.classification.return_value = "1+2="
        ocr_cls = MagicMock(return_value=fake_ocr)
        fake_module = MagicMock()
        fake_module.DdddOcr = ocr_cls
        monkeypatch.setitem(sys.modules, "ddddocr", fake_module)
        bot = RenewalBot(BotConfig())

        first = bot._get_ocr()
        second = bot._get_ocr()

        assert first is fake_ocr
        assert second is fake_ocr
        assert bot._ocr is fake_ocr
        ocr_cls.assert_called_once_with(show_ad=False)
        fake_ocr.set_ranges.assert_called_once_with("0123456789+-xX*/=")

        assert bot._solve_captcha_local(b"img") == "3"
        assert bot._solve_captcha_local(b"img") == "3"
        assert ocr_cls.call_count == 1
        assert fake_ocr.set_ranges.call_count == 1


class TestHandleCaptchaAnd2FA:
    """Test captcha/2FA handlers raise_for_status, hidden inputs, and prompts"""

    @staticmethod
    def _make_bot(config: BotConfig | None = None):
        bot = RenewalBot(config if config is not None else BotConfig())
        session = MagicMock()
        bot.session = session
        return bot, session

    def test_handle_captcha_calls_raise_for_status_and_returns_response(
        self, monkeypatch
    ):
        bot, session = self._make_bot(
            BotConfig(euserv_username="user@example.com", euserv_password="secret")
        )
        bot.sess_id = "sess-123"
        image_res = Mock()
        image_res.content = b"captcha-image"
        image_res.raise_for_status = Mock()
        response = Mock()
        response.text = "Login finished"
        response.raise_for_status = Mock()
        session.get.return_value = image_res
        session.post.return_value = response
        solve_mock = Mock(return_value="42")
        monkeypatch.setattr(bot, "_solve_captcha", solve_mock)

        result = bot._handle_captcha(
            EUSERV_BASE_URL, EUSERV_CAPTCHA_URL, {"user-agent": "test"}
        )

        assert result is response
        image_res.raise_for_status.assert_called_once()
        response.raise_for_status.assert_called_once()
        solve_mock.assert_called_once_with(b"captcha-image")
        session.get.assert_called_once_with(
            EUSERV_CAPTCHA_URL,
            headers={"user-agent": Euserv_Renewal.USER_AGENT},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        assert session.post.call_args.args[0] == EUSERV_BASE_URL
        assert session.post.call_args.kwargs["headers"] == {"user-agent": "test"}
        assert session.post.call_args.kwargs["timeout"] == HTTP_TIMEOUT_SECONDS
        assert session.post.call_args.kwargs["data"] == {
            "email": "user@example.com",
            "password": "secret",
            "subaction": "login",
            "sess_id": "sess-123",
            "captcha_code": "42",
        }

    @pytest.mark.parametrize("failing_stage", ["image", "post"])
    def test_handle_captcha_propagates_raise_for_status_errors(
        self, monkeypatch, failing_stage
    ):
        bot, session = self._make_bot(
            BotConfig(euserv_username="user@example.com", euserv_password="secret")
        )
        image_res = Mock()
        image_res.content = b"captcha-image"
        image_res.raise_for_status = Mock()
        response = Mock()
        response.text = "Login finished"
        response.raise_for_status = Mock()
        session.get.return_value = image_res
        session.post.return_value = response
        monkeypatch.setattr(bot, "_solve_captcha", Mock(return_value="42"))
        if failing_stage == "image":
            image_res.raise_for_status.side_effect = requests.HTTPError(
                "image failure"
            )
        else:
            response.raise_for_status.side_effect = requests.HTTPError("post failure")

        with pytest.raises(requests.HTTPError, match="failure"):
            bot._handle_captcha(EUSERV_BASE_URL, EUSERV_CAPTCHA_URL, {})

        image_res.raise_for_status.assert_called_once()
        if failing_stage == "image":
            session.post.assert_not_called()
        else:
            response.raise_for_status.assert_called_once()

    def test_handle_captcha_failure_prompt_saves_image_and_returns_none(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.chdir(tmp_path)
        bot, session = self._make_bot(
            BotConfig(euserv_username="user@example.com", euserv_password="secret")
        )
        image_res = Mock()
        image_res.content = b"failed-image-bytes"
        image_res.raise_for_status = Mock()
        response = Mock()
        response.text = f"<p>{CAPTCHA_PROMPT}</p>"
        response.raise_for_status = Mock()
        session.get.return_value = image_res
        session.post.return_value = response
        monkeypatch.setattr(bot, "_solve_captcha", Mock(return_value="99"))

        result = bot._handle_captcha(EUSERV_BASE_URL, EUSERV_CAPTCHA_URL, {})

        assert result is None
        assert (tmp_path / "captcha_failed.png").read_bytes() == b"failed-image-bytes"
        assert any("图片验证码验证失败" in msg for msg in bot.log_messages)

    def test_handle_2fa_calls_raise_for_status_and_handles_hidden_inputs_without_name(
        self, monkeypatch
    ):
        bot, session = self._make_bot(BotConfig(euserv_2fa="JBSWY3DPEHPK3PXP"))
        response = Mock()
        response.text = "Hello, user!"
        response.raise_for_status = Mock()
        session.post.return_value = response
        totp_mock = Mock(return_value="654321")
        monkeypatch.setattr(Euserv_Renewal, "_totp", totp_mock)
        response_text = (
            "<form>"
            '<input type="hidden" name="sess_id" value="sid-123">'
            '<input type="hidden" value="orphan-secret">'
            '<input type="hidden" name="prefix" value="kc2_prefix_">'
            '<input type="text" name="pin" value="should-be-ignored">'
            "</form>"
        )

        result = bot._handle_2fa(response_text)

        assert result is response
        response.raise_for_status.assert_called_once()
        totp_mock.assert_called_once_with("JBSWY3DPEHPK3PXP")
        session.post.assert_called_once_with(
            EUSERV_BASE_URL,
            headers={"user-agent": Euserv_Renewal.USER_AGENT, "origin": EUSERV_ORIGIN},
            data={"sess_id": "sid-123", "prefix": "kc2_prefix_", "pin": "654321"},
            timeout=HTTP_TIMEOUT_SECONDS,
        )

    @pytest.mark.parametrize("prompt", TWO_FA_PROMPTS)
    def test_handle_2fa_matches_both_prompt_variants(self, monkeypatch, prompt):
        assert TWO_FA_PROMPT in TWO_FA_PROMPTS
        assert any("yout" in item for item in TWO_FA_PROMPTS)
        assert any("your" in item for item in TWO_FA_PROMPTS)
        bot, session = self._make_bot(BotConfig(euserv_2fa="JBSWY3DPEHPK3PXP"))
        response = Mock()
        response.text = f"<div>{prompt}</div>"
        response.raise_for_status = Mock()
        session.post.return_value = response
        monkeypatch.setattr(Euserv_Renewal, "_totp", Mock(return_value="654321"))

        result = bot._handle_2fa('<input type="hidden" name="sess_id" value="sid">')

        assert result is None
        response.raise_for_status.assert_called_once()
        assert any("2FA验证失败" in msg for msg in bot.log_messages)

    def test_handle_2fa_without_secret_returns_none_without_posting(self):
        bot, session = self._make_bot(BotConfig())

        result = bot._handle_2fa('<input type="hidden" name="sess_id" value="sid">')

        assert result is None
        session.post.assert_not_called()
        assert any("未配置EUSERV_2FA" in msg for msg in bot.log_messages)

    def test_handle_2fa_propagates_raise_for_status_error(self, monkeypatch):
        bot, session = self._make_bot(BotConfig(euserv_2fa="JBSWY3DPEHPK3PXP"))
        response = Mock()
        response.raise_for_status = Mock(
            side_effect=requests.HTTPError("2fa post failed")
        )
        session.post.return_value = response
        monkeypatch.setattr(Euserv_Renewal, "_totp", Mock(return_value="654321"))

        with pytest.raises(requests.HTTPError, match="2fa post failed"):
            bot._handle_2fa('<input type="hidden" name="sess_id" value="sid">')

        response.raise_for_status.assert_called_once()

    @pytest.mark.parametrize("prompt", TWO_FA_PROMPTS)
    def test_attempt_login_detects_both_two_fa_prompt_variants(
        self, monkeypatch, prompt
    ):
        bot = RenewalBot(
            BotConfig(euserv_username="user", euserv_password="secret", euserv_2fa="X")
        )
        initial_response = Mock()
        initial_response.raise_for_status = Mock()
        initial_response.cookies = {"PHPSESSID": "sess-123"}
        initial_response.text = ""
        logo_response = Mock()
        login_response = Mock()
        login_response.raise_for_status = Mock()
        login_response.text = f"<p>{prompt}</p>"
        session = MagicMock()
        session.get.side_effect = [initial_response, logo_response]
        session.post.return_value = login_response
        bot.session = session
        handled_response = Mock()
        handled_response.text = "Hello, user!"
        handled_response.raise_for_status = Mock()
        handle_2fa = Mock(return_value=handled_response)
        monkeypatch.setattr(bot, "_handle_2fa", handle_2fa)

        assert bot._attempt_login({"user-agent": "ua"}) is True

        assert bot.sess_id == "sess-123"
        login_response.raise_for_status.assert_called_once()
        handle_2fa.assert_called_once_with(login_response.text)


class TestPinRetrieval:
    """Test _get_pin_from_gmail retry timing and IMAP timeout"""

    def test_get_pin_from_gmail_skips_sleep_on_final_retry(self, monkeypatch):
        bot = RenewalBot(
            BotConfig(
                email_host="imap.example.com",
                email_username="user@example.com",
                email_password="secret",
            )
        )
        fetch_mock = Mock(return_value=None)
        monkeypatch.setattr(bot, "_try_fetch_pin_once", fetch_mock)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        with pytest.raises(PinRetrievalError, match="多次尝试后仍无法获取PIN码邮件"):
            bot._get_pin_from_gmail(min_uid=7)

        assert fetch_mock.call_count == EMAIL_MAX_RETRIES
        assert [c.kwargs["min_uid"] for c in fetch_mock.call_args_list] == [
            7
        ] * EMAIL_MAX_RETRIES
        assert [c.args for c in sleep_mock.call_args_list] == [
            (EMAIL_CHECK_INTERVAL,),
            (EMAIL_CHECK_INTERVAL,),
        ]
        assert any("未找到PIN邮件" in msg for msg in bot.log_messages)

    def test_get_pin_from_gmail_retries_errors_and_skips_final_sleep(
        self, monkeypatch
    ):
        bot = RenewalBot(
            BotConfig(
                email_host="imap.example.com",
                email_username="user@example.com",
                email_password="secret",
            )
        )
        fetch_mock = Mock(side_effect=OSError("connection reset"))
        monkeypatch.setattr(bot, "_try_fetch_pin_once", fetch_mock)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        with pytest.raises(PinRetrievalError, match="邮件连接错误: connection reset"):
            bot._get_pin_from_gmail()

        assert fetch_mock.call_count == EMAIL_MAX_RETRIES
        assert [c.args for c in sleep_mock.call_args_list] == [
            (EMAIL_CHECK_INTERVAL,),
            (EMAIL_CHECK_INTERVAL,),
        ]

    def test_get_pin_from_gmail_returns_pin_without_sleep(self, monkeypatch):
        bot = RenewalBot(
            BotConfig(
                email_host="imap.example.com",
                email_username="user@example.com",
                email_password="secret",
            )
        )
        fetch_mock = Mock(return_value="123456")
        monkeypatch.setattr(bot, "_try_fetch_pin_once", fetch_mock)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)

        assert bot._get_pin_from_gmail(min_uid=3) == "123456"
        fetch_mock.assert_called_once()
        assert fetch_mock.call_args.kwargs["min_uid"] == 3
        sleep_mock.assert_not_called()

    def test_get_pin_from_gmail_passes_timeout_to_imap4_ssl(self, monkeypatch):
        raw_bytes = _build_iso8859_pin_email()
        mail = MagicMock()
        mail.uid.side_effect = [
            ("OK", [b"101"]),
            ("OK", [(b"1 (RFC822 {123})", raw_bytes)]),
        ]
        imap_cls = MagicMock(return_value=mail)
        monkeypatch.setattr(Euserv_Renewal.imaplib, "IMAP4_SSL", imap_cls)
        sleep_mock = Mock()
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", sleep_mock)
        bot = RenewalBot(
            BotConfig(
                email_host="imap.example.com",
                email_username="user@example.com",
                email_password="secret",
            )
        )

        pin = bot._get_pin_from_gmail()

        assert pin == "123456"
        imap_cls.assert_called_once_with(
            "imap.example.com", timeout=HTTP_TIMEOUT_SECONDS
        )
        sleep_mock.assert_not_called()
        mail.login.assert_called_once_with("user@example.com", "secret")
        mail.select.assert_called_once_with("inbox")
        mail.logout.assert_called_once()

    def test_try_fetch_pin_once_defaults_to_imap_gmail_com(self, monkeypatch):
        mail = MagicMock()
        mail.uid.return_value = ("OK", [b""])
        imap_cls = MagicMock(return_value=mail)
        monkeypatch.setattr(Euserv_Renewal.imaplib, "IMAP4_SSL", imap_cls)
        bot = RenewalBot(BotConfig(email_username="user", email_password="secret"))

        assert bot._try_fetch_pin_once("(SINCE ...)") is None
        imap_cls.assert_called_once_with(
            "imap.gmail.com", timeout=HTTP_TIMEOUT_SECONDS
        )
        mail.logout.assert_called_once()


class TestParseServerRow:
    """Test _parse_server_row positive extend-action verification"""

    @staticmethod
    def _row(action_html: str, server_id: str = "12345"):
        html = (
            "<table><tr>"
            f'<td class="td-z1-sp1-kc">{server_id}</td>'
            '<td class="td-z1-sp2-kc">'
            f'<div class="kc2_order_action_container">{action_html}</div>'
            "</td></tr></table>"
        )
        return BeautifulSoup(html, "html.parser").select_one("tr")

    @pytest.mark.parametrize(
        "action_html",
        [
            "<span>Extend contract</span>",
            '<input type="submit" value="EXTEND CONTRACT">',
            '<button value="Extend contract">Extend</button>',
            '<input type="submit" name="Submit" value="Continue">',
            '<div class="kc2_order_extend_contract_term_container">Extend</div>',
        ],
    )
    def test_renewable_rows_are_positively_verified(self, action_html):
        bot = RenewalBot(BotConfig())

        result = bot._parse_server_row(self._row(action_html, "12345"))

        assert result == {"id": "12345", "renewable": True, "date": None}

    def test_returns_date_for_row_with_renewal_date_pattern(self):
        bot = RenewalBot(BotConfig())
        row = self._row(
            "<span>Contract extension possible from 2025-08-01</span>", "777"
        )

        assert bot._parse_server_row(row) == {
            "id": "777",
            "renewable": False,
            "date": "2025-08-01",
        }

    def test_returns_unknown_date_when_pattern_has_no_date(self):
        bot = RenewalBot(BotConfig())
        row = self._row(
            "<span>Contract extension possible from next month</span>", "888"
        )

        assert bot._parse_server_row(row) == {
            "id": "888",
            "renewable": False,
            "date": UNKNOWN_DATE,
        }

    @pytest.mark.parametrize(
        "action_html",
        [
            "<span>Contract cancelled</span>",
            '<span>Cancel contract</span><input type="submit" value="Cancel contract">',
            "",
        ],
    )
    def test_cancelled_or_non_renewable_rows_return_none(self, action_html):
        bot = RenewalBot(BotConfig())

        assert bot._parse_server_row(self._row(action_html, "999")) is None

    def test_row_missing_id_or_action_container_returns_none(self):
        soup = BeautifulSoup(
            "<table>"
            '<tr><td class="other"></td>'
            '<td class="td-z1-sp2-kc">'
            '<div class="kc2_order_action_container">Extend contract</div>'
            "</td></tr>"
            '<tr><td class="td-z1-sp1-kc">123</td>'
            '<td class="td-z1-sp2-kc"></td></tr>'
            "</table>",
            "html.parser",
        )
        rows = soup.select("tr")
        bot = RenewalBot(BotConfig())

        assert bot._parse_server_row(rows[0]) is None
        assert bot._parse_server_row(rows[1]) is None


class TestSanitizeDebugHtml:
    """Test _sanitize_debug_html redaction rules"""

    def test_redacts_emails_session_ids_and_hidden_input_values(self):
        html = (
            "<html><body>"
            "Contact: user@example.com"
            '<input type="hidden" name="sess_id" value="hidden-secret">'
            '<input type="text" name="note" value="keep-visible">'
            '<a href="https://support.euserv.com/index.iphp?sess_id=abc123&PHPSESSID=def456">link</a>'
            '<script>var sess_id = "script-sess"; '
            "var PHPSESSID = 'script-php';</script>"
            "<INPUT TYPE='HIDDEN' VALUE='upper-secret'>"
            "</body></html>"
        )

        sanitized = _sanitize_debug_html(html)

        assert "user@example.com" not in sanitized
        assert "***@***" in sanitized
        assert "hidden-secret" not in sanitized
        assert "upper-secret" not in sanitized
        assert 'value="***"' in sanitized
        assert 'VALUE="***"' in sanitized
        assert 'value="keep-visible"' in sanitized
        assert "abc123" not in sanitized
        assert "def456" not in sanitized
        assert "script-sess" not in sanitized
        assert "script-php" not in sanitized
        assert "sess_id=***" in sanitized
        assert "PHPSESSID=***" in sanitized


class TestRenewValidation:
    """Test _renew final response/token validation"""

    @staticmethod
    def _make_response(json_payload=None, text="", json_error=None):
        response = Mock()
        response.raise_for_status = Mock()
        response.text = text
        if json_error is not None:
            response.json.side_effect = json_error
        else:
            response.json.return_value = json_payload if json_payload is not None else {}
        return response

    def _make_bot(self, monkeypatch, responses):
        bot = RenewalBot(BotConfig())
        bot.sess_id = "test-session"
        bot.session = MagicMock()
        bot.session.post.side_effect = responses
        monkeypatch.setattr(bot, "_get_latest_pin_email_uid", Mock(return_value=0))
        monkeypatch.setattr(bot, "_get_pin_from_gmail", Mock(return_value="123456"))
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", Mock())
        return bot

    @pytest.mark.parametrize(
        "token_payload",
        [
            {"rs": "success", "token": {}},
            {"rs": "success", "token": {"value": ""}},
            {"rs": "success"},
            {"rs": "success", "token": "token-as-string"},
        ],
    )
    def test_renew_rejects_missing_token_value(self, monkeypatch, token_payload):
        bot = self._make_bot(
            monkeypatch,
            [
                self._make_response(),
                self._make_response(),
                self._make_response(token_payload),
            ],
        )

        with pytest.raises(RenewalError, match="缺少续期 Token"):
            bot._renew("12345")

        assert bot.session.post.call_count == 3

    def test_renew_rejects_token_error_response(self, monkeypatch):
        bot = self._make_bot(
            monkeypatch,
            [
                self._make_response(),
                self._make_response(),
                self._make_response({"rs": "error", "message": "invalid pin"}),
            ],
        )

        with pytest.raises(RenewalError, match="获取Token失败"):
            bot._renew("12345")

        assert bot.session.post.call_count == 3

    def test_renew_rejects_final_error_json(self, monkeypatch):
        final_response = self._make_response(
            {"rs": "error", "message": "failed"}, text='{"rs": "error"}'
        )
        bot = self._make_bot(
            monkeypatch,
            [
                self._make_response(),
                self._make_response(),
                self._make_response(
                    {"rs": "success", "token": {"value": "token-value"}}
                ),
                final_response,
            ],
        )

        with pytest.raises(RenewalError) as exc_info:
            bot._renew("12345")

        assert "续期提交失败" in str(exc_info.value)
        assert '{"rs": "error"}' in str(exc_info.value)
        assert bot.session.post.call_count == 4
        final_response.raise_for_status.assert_called_once()

    @pytest.mark.parametrize(
        "login_text",
        [
            '<input name="subaction" value="login">',
            "Please login to continue",
            f"<p>{CAPTCHA_PROMPT}</p>",
            f"<p>{TWO_FA_PROMPT}</p>",
        ],
    )
    def test_renew_rejects_login_redirect_response(self, monkeypatch, login_text):
        final_response = self._make_response(
            text=login_text, json_error=ValueError("not JSON")
        )
        bot = self._make_bot(
            monkeypatch,
            [
                self._make_response(),
                self._make_response(),
                self._make_response(
                    {"rs": "success", "token": {"value": "token-value"}}
                ),
                final_response,
            ],
        )

        with pytest.raises(RenewalError, match="会话已失效或返回登录页"):
            bot._renew("12345")

        assert bot.session.post.call_count == 4
        final_response.raise_for_status.assert_called_once()


class TestProcessServerRenewals:
    """Test _process_server_renewals error isolation and continuation"""

    def test_returns_true_when_all_servers_succeed(self, monkeypatch):
        bot = RenewalBot(BotConfig())
        renew_mock = Mock()
        monkeypatch.setattr(bot, "_renew", renew_mock)

        result = bot._process_server_renewals([{"id": "1"}, {"id": "2"}])

        assert result is True
        assert [c.args for c in renew_mock.call_args_list] == [("1",), ("2",)]

    @pytest.mark.parametrize(
        "exc_cls", [RenewalError, PinRetrievalError, requests.RequestException]
    )
    def test_catches_errors_and_continues_remaining_servers(
        self, monkeypatch, exc_cls
    ):
        bot = RenewalBot(BotConfig())
        attempted = []

        def fake_renew(order_id):
            attempted.append(order_id)
            if order_id == "1":
                raise exc_cls("boom")

        monkeypatch.setattr(bot, "_renew", fake_renew)

        result = bot._process_server_renewals([{"id": "1"}, {"id": "2"}])

        assert result is False
        assert attempted == ["1", "2"]
        assert any(
            "服务器 1" in msg and "严重错误" in msg and "boom" in msg
            for msg in bot.log_messages
        )
        assert any(
            "服务器 2" in msg and "成功提交" in msg for msg in bot.log_messages
        )


class TestOutputNextSchedule:
    """Test _output_next_schedule date validation and output"""

    def test_writes_cron_and_date_for_valid_date(self, tmp_path):
        output = tmp_path / "github_output.txt"
        bot = RenewalBot(BotConfig(github_output=str(output)))

        bot._output_next_schedule("2026-08-05")

        assert output.read_text(encoding="utf-8").splitlines() == [
            "next_cron=0 0 5 8 *",
            "next_date=2026-08-05",
        ]
        assert any("下次续约日期: 2026-08-05" in msg for msg in bot.log_messages)

    @pytest.mark.parametrize(
        "invalid_date", ["2026-99-99", "2026-02-30", "not-a-date", ""]
    )
    def test_rejects_invalid_calendar_dates(self, tmp_path, invalid_date):
        output = tmp_path / "github_output.txt"
        bot = RenewalBot(BotConfig(github_output=str(output)))

        bot._output_next_schedule(invalid_date)

        assert not output.exists()
        assert bot.log_messages
        assert bot.log_messages[-1].startswith("⚠️")
        assert "解析续约日期失败" in bot.log_messages[-1]

    def test_uses_module_github_output_when_config_is_empty(
        self, monkeypatch, tmp_path
    ):
        output = tmp_path / "module_output.txt"
        monkeypatch.setattr(Euserv_Renewal, "GITHUB_OUTPUT", str(output))
        bot = RenewalBot(BotConfig(github_output=""))

        bot._output_next_schedule("2026-12-31")

        assert "next_cron=0 0 31 12 *" in output.read_text(encoding="utf-8")
        assert "next_date=2026-12-31" in output.read_text(encoding="utf-8")


class TestRunStatusAndExceptions:
    """Test run() fail-closed status and unexpected exception handling"""

    @staticmethod
    def _configure_bot(monkeypatch, bot, post_check_result=True):
        monkeypatch.setattr(bot, "validate_config", lambda: (True, []))
        monkeypatch.setattr(bot, "prewarm_ocr", Mock())
        monkeypatch.setattr(bot, "_perform_login", Mock())
        monkeypatch.setattr(bot, "_safe_refresh_session", Mock())
        monkeypatch.setattr(
            bot,
            "_check_post_renewal_status",
            Mock(return_value=post_check_result),
        )
        monkeypatch.setattr(bot, "_cleanup", Mock())
        send_mock = Mock()
        monkeypatch.setattr(bot, "send_status_email", send_mock)
        return send_mock

    def test_unexpected_request_exception_sends_failure_status(self, monkeypatch):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot)
        monkeypatch.setattr(
            bot, "_get_servers", Mock(side_effect=requests.RequestException("boom"))
        )

        result = bot.run()

        assert result == EXIT_FAILURE
        send_mock.assert_called_once_with("失败")
        assert any(
            "RequestException" in msg and "boom" in msg for msg in bot.log_messages
        )

    def test_success_sends_success_status_and_exit_success(self, monkeypatch):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot)
        monkeypatch.setattr(
            bot,
            "_get_servers",
            Mock(return_value=[{"id": "1", "renewable": True, "date": None}]),
        )
        monkeypatch.setattr(bot, "_process_server_renewals", Mock(return_value=True))

        result = bot.run()

        assert result == EXIT_SUCCESS
        send_mock.assert_called_once_with("成功")

    def test_skipped_sends_skipped_status_and_exit_skipped(self, monkeypatch):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot)
        monkeypatch.setattr(
            bot,
            "_get_servers",
            Mock(return_value=[{"id": "1", "renewable": False, "date": "2025-08-01"}]),
        )
        monkeypatch.setattr(bot, "_log_non_renewable_servers", Mock())

        result = bot.run()

        assert result == EXIT_SKIPPED
        send_mock.assert_called_once_with("跳过")

    def test_renewal_failure_sends_failure_status_and_exit_failure(self, monkeypatch):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot)
        monkeypatch.setattr(
            bot,
            "_get_servers",
            Mock(return_value=[{"id": "1", "renewable": True, "date": None}]),
        )
        monkeypatch.setattr(bot, "_process_server_renewals", Mock(return_value=False))

        result = bot.run()

        assert result == EXIT_FAILURE
        send_mock.assert_called_once_with("失败")

    def test_no_servers_sends_abnormal_status_and_exit_failure(self, monkeypatch):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot)
        monkeypatch.setattr(bot, "_get_servers", Mock(return_value=[]))

        result = bot.run()

        assert result == EXIT_FAILURE
        send_mock.assert_called_once_with("异常")
        assert any("未检测到任何服务器合同" in msg for msg in bot.log_messages)
        bot._check_post_renewal_status.assert_not_called()

    def test_post_renewal_check_still_renewable_sends_failure_status(
        self, monkeypatch
    ):
        bot = RenewalBot()
        send_mock = self._configure_bot(monkeypatch, bot, post_check_result=False)
        monkeypatch.setattr(
            bot,
            "_get_servers",
            Mock(return_value=[{"id": "1", "renewable": True, "date": None}]),
        )
        monkeypatch.setattr(bot, "_process_server_renewals", Mock(return_value=True))

        result = bot.run()

        assert result == EXIT_FAILURE
        send_mock.assert_called_once_with("失败")
        bot._check_post_renewal_status.assert_called_once()


class TestWorkflowCriticalFixes:
    """Test workflow fixes for failure retry and expression injection"""

    workflow_path = (
        Path(__file__).resolve().parent.parent
        / ".github"
        / "workflows"
        / "renewal.yml"
    )

    def test_failure_schedules_next_day_retry(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        assert "Schedule next-day retry on failure" in content
        assert "if: failure() && steps.renewal.outcome == 'failure'" in content
        assert (
            "tomorrow = datetime.now(timezone.utc).date() + timedelta(days=1)"
            in content
        )
        assert "new_cron = f'0 0 {tomorrow.day} {tomorrow.month} *'" in content
        assert "next_date = tomorrow.isoformat()" in content
        assert "os.environ['GITHUB_ENV']" in content
        assert "NEXT_DATE={next_date}" in content
        assert "ci(renewal): 续约失败，顺延重试时间至 $NEXT_DATE" in content
        assert 'if [ -z "$GH_TOKEN" ]; then' in content
        assert "Upload failed captcha for debugging" in content
        upload_index = content.index("Upload failed captcha for debugging")
        assert "if: failure()" in content[upload_index : upload_index + 200]

    def test_success_schedule_step_has_no_expression_injection_and_validates(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        start = content.index("name: Update schedule for next renewal")
        end = content.index("- name: Schedule next-day retry on failure", start)
        step = content[start:end]
        run_body = step.split("run:", 1)[1]
        assert "${{" not in run_body
        assert "os.environ['NEXT_CRON'].strip()" in run_body
        assert (
            r"re.fullmatch(r'0 0 ([1-9]|[12]\d|3[01]) ([1-9]|1[0-2]) \*', new_cron)"
            in run_body
        )
        assert "lambda m: m.group(1) + new_cron" in run_body
        assert (
            'git commit -m "ci(renewal): 更新下次续约时间为 $NEXT_DATE"' in step
        )
        assert 'if [ -z "$GH_TOKEN" ]; then' in step


class TestWorkflowHardening:
    """Test workflow permissions, concurrency, pinned actions, env, and artifacts"""

    workflow_path = (
        Path(__file__).resolve().parent.parent
        / ".github"
        / "workflows"
        / "renewal.yml"
    )

    def test_permissions_concurrency_and_job_timeout(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        assert "permissions:\n  contents: read\n" in content
        assert (
            "concurrency:\n"
            "  group: euserv-renewal\n"
            "  cancel-in-progress: false\n" in content
        )
        job_start = content.index("renew-vps:")
        job_header = content[job_start : content.index("steps:", job_start)]
        assert re.search(r"(?m)^\s+timeout-minutes:\s*120\s*$", job_header)

    def test_all_actions_are_sha_pinned(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        uses_lines = [
            line.strip()
            for line in content.splitlines()
            if line.strip().startswith("uses:")
        ]
        assert len(uses_lines) == 4
        for line in uses_lines:
            assert re.fullmatch(
                r"uses:\s+[\w.-]+/[\w.-]+@[0-9a-f]{40}(?:\s+#.*)?", line
            ), line
        for action in (
            "actions/checkout@",
            "actions/setup-python@",
            "astral-sh/setup-uv@",
            "actions/upload-artifact@",
        ):
            assert any(line.startswith(f"uses: {action}") for line in uses_lines)

    def test_checkout_uses_pat_with_workflow_scope_fallback(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        assert (
            "token: ${{ secrets.PAT_WITH_WORKFLOW_SCOPE || github.token }}"
            in content
        )

    def test_python_version_env_drives_setup_and_cache_key(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        assert 'PYTHON_VERSION: "3.12"' in content
        assert "python-version: ${{ env.PYTHON_VERSION }}" in content
        assert 'cache-dependency-glob: "uv.lock"' in content
        assert "cache-suffix: py${{ env.PYTHON_VERSION }}" in content
        assert "uv sync --frozen --no-dev --no-build" in content
        assert "source .venv/bin/activate" in content
        assert "pip install" not in content

    def test_failed_debug_artifacts_include_debug_page_html(self):
        content = self.workflow_path.read_text(encoding="utf-8")
        upload_start = content.index("- name: Upload failed captcha for debugging")
        upload_step = content[upload_start:]
        assert "captcha_failed.png" in upload_step
        assert "debug_page.html" in upload_step
        artifact_paths = [
            line.strip()
            for line in upload_step.splitlines()
            if line.strip() in ("captcha_failed.png", "debug_page.html")
        ]
        assert artifact_paths == ["captcha_failed.png", "debug_page.html"]
        assert "if-no-files-found: ignore" in upload_step


class TestAiaSslFallback:
    """Test root-anchored RFC 5280 AIA SSL intermediate resolution."""

    def test_extract_ca_issuers_from_der_extracts_http_urls_only(self):
        oid = b"\x06\x08\x2b\x06\x01\x05\x05\x07\x30\x02"
        url_http = b"http://yr2.i.lencr.org/"
        url_https = b"https://ca.example.com/inter.crt"
        url_ldap = b"ldap://ignored.example.com/cn=ca"
        der = (
            b"\x30\x82"
            + oid
            + bytes([0x86, len(url_http)])
            + url_http
            + oid
            + bytes([0x86, len(url_ldap)])
            + url_ldap
            + oid
            + bytes([0x86, len(url_https)])
            + url_https
        )
        assert _extract_ca_issuers_from_der(der) == [
            "http://yr2.i.lencr.org/",
            "https://ca.example.com/inter.crt",
        ]
        assert _extract_ca_issuers_from_der(b"no-aia-here") == []

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("http://yr2.i.lencr.org/", True),
            ("https://x1.i.lencr.org/cert.der", True),
            ("file:///etc/passwd", False),
            ("http://localhost/cert.der", False),
            ("http://127.0.0.1/cert.der", False),
            ("http://10.0.0.1/cert.der", False),
            ("http://169.254.169.254/latest/meta-data", False),
            ("http://issuer.local/cert.der", False),
            ("http://issuer.internal/cert.der", False),
        ],
    )
    def test_is_safe_aia_url(self, url, expected):
        assert _is_safe_aia_url(url) is expected

    def test_fetch_aia_intermediate_rejects_oversized_and_non_ca_and_self_signed(
        self, monkeypatch
    ):
        oversized = MagicMock(content=b"x" * 70000)
        oversized.raise_for_status = Mock()
        monkeypatch.setattr(Euserv_Renewal.requests, "get", Mock(return_value=oversized))
        assert _fetch_aia_intermediate("http://yr2.i.lencr.org/") is None

        pem_bytes = b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n"
        valid_resp = MagicMock(content=pem_bytes)
        valid_resp.raise_for_status = Mock()
        monkeypatch.setattr(
            Euserv_Renewal.requests, "get", Mock(return_value=valid_resp)
        )

        # Reject non-CA (get_ca_certs returns [])
        non_ca_ctx = MagicMock()
        non_ca_ctx.get_ca_certs.return_value = []
        monkeypatch.setattr(
            Euserv_Renewal.ssl, "SSLContext", Mock(return_value=non_ca_ctx)
        )
        assert _fetch_aia_intermediate("http://yr2.i.lencr.org/") is None

        # Reject self-signed (subject == issuer)
        self_signed_ctx = MagicMock()
        self_signed_ctx.get_ca_certs.return_value = [
            {
                "subject": ((("commonName", "Root"),),),
                "issuer": ((("commonName", "Root"),),),
            }
        ]
        monkeypatch.setattr(
            Euserv_Renewal.ssl, "SSLContext", Mock(return_value=self_signed_ctx)
        )
        assert _fetch_aia_intermediate("http://yr2.i.lencr.org/") is None

        # Accept valid non-self-signed CA intermediate
        valid_ctx = MagicMock()
        valid_ctx.get_ca_certs.return_value = [
            {
                "subject": ((("commonName", "YR2"),),),
                "issuer": ((("commonName", "Root YR"),),),
                "caIssuers": ("http://yr.i.lencr.org/",),
            }
        ]
        monkeypatch.setattr(
            Euserv_Renewal.ssl, "SSLContext", Mock(return_value=valid_ctx)
        )
        fetched = _fetch_aia_intermediate("http://yr2.i.lencr.org/")
        assert fetched == (pem_bytes.decode("ascii"), ["http://yr.i.lencr.org/"])

    def test_perform_login_enables_aia_ssl_and_retries(self, monkeypatch):
        fake_session = MagicMock()
        monkeypatch.setattr(
            Euserv_Renewal.requests, "Session", MagicMock(return_value=fake_session)
        )
        monkeypatch.setattr(Euserv_Renewal.time, "sleep", lambda _: None)

        fake_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        monkeypatch.setattr(
            Euserv_Renewal, "_build_aia_ssl_context", Mock(return_value=fake_ctx)
        )

        ssl_err = requests.exceptions.SSLError(
            "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
            "unable to get local issuer certificate"
        )
        bot = RenewalBot()
        monkeypatch.setattr(
            bot, "_attempt_login", Mock(side_effect=[ssl_err, True])
        )

        bot._perform_login()

        assert bot._ssl_context is fake_ctx
        assert bot._attempt_login.call_count == 2
        assert fake_session.mount.call_count == 2
        mounted_adapter = fake_session.mount.call_args_list[-1][0][1]
        assert isinstance(mounted_adapter, _SSLContextAdapter)
        assert any("AIA" in msg for msg in bot.log_messages)


# Run tests if executed directly
if __name__ == "__main__":
    pytest.main([__file__, "-v"])
