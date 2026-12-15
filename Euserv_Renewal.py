# SPDX-License-Identifier: GPL-3.0-or-later
# Inspired by https://github.com/zensea/AutoEUServerlessWith2FA and https://github.com/WizisCool/AutoEUServerless

import os
import re
import ssl
import sys
import time
import base64
import ipaddress
from dataclasses import dataclass
from enum import Enum
from urllib.parse import urlparse
import requests
from requests import certs as requests_certs
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from bs4 import BeautifulSoup
import imaplib
import email
from email.message import Message
from datetime import date, timedelta
from typing import Any, Callable
import smtplib
from email.mime.text import MIMEText
import hmac
import struct
import ast
import operator


# 自定义异常类
class CaptchaError(Exception):
    """验证码处理相关错误"""


class PinRetrievalError(Exception):
    """PIN码获取相关错误"""


class LoginError(Exception):
    """登录相关错误"""


class RenewalError(Exception):
    """续期相关错误"""


def _parse_smtp_port(raw: str, default: int = 587) -> int:
    """安全解析 SMTP 端口，非法值时回退到默认端口。"""
    text = raw.strip() if isinstance(raw, str) else ""
    try:
        port = int(text)
    except (ValueError, TypeError):
        return default
    if 1 <= port <= 65535:
        return port
    return default


def _infer_smtp_host(email_host: str) -> str:
    """根据 IMAP 主机推断 SMTP 主机。"""
    host = (email_host or "").strip()
    if not host:
        return ""
    return re.sub(r"^imap\.", "smtp.", host, count=1, flags=re.IGNORECASE)


# 环境变量配置
EUSERV_USERNAME = os.getenv("EUSERV_USERNAME", "")
EUSERV_PASSWORD = os.getenv("EUSERV_PASSWORD", "")
EUSERV_2FA = os.getenv("EUSERV_2FA", "")
CAPTCHA_USERID = os.getenv("CAPTCHA_USERID", "")
CAPTCHA_APIKEY = os.getenv("CAPTCHA_APIKEY", "")
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_USERNAME = os.getenv("EMAIL_USERNAME", "")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD", "")
NOTIFICATION_EMAIL = os.getenv("NOTIFICATION_EMAIL", "")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# 时间配置 (秒)
LOGIN_MAX_RETRY_COUNT = 3
PIN_WAIT_SECONDS = 30
HTTP_TIMEOUT_SECONDS = 30
RETRY_DELAY_SECONDS = 5
SERVER_LIST_RETRY_DELAY = 30
API_TIMEOUT_SECONDS = 20
POST_RENEWAL_CHECK_DELAY = 15
EMAIL_CHECK_INTERVAL = 30
EMAIL_MAX_RETRIES = 3

# 退出码定义 (用于智能调度)
EXIT_SUCCESS = 0  # 续约成功或无需续约
EXIT_FAILURE = 1  # 续约失败，需要重试
EXIT_SKIPPED = 2  # 未到续约日期，跳过执行

# SMTP 配置 (可选环境变量)
SMTP_HOST = os.getenv("SMTP_HOST") or _infer_smtp_host(EMAIL_HOST)
SMTP_PORT = _parse_smtp_port(os.getenv("SMTP_PORT", ""))

# GitHub Actions 输出文件
GITHUB_OUTPUT = os.getenv("GITHUB_OUTPUT", "")

# 登录检测字符串常量
CAPTCHA_PROMPT = "To finish the login process please solve the following captcha."
# 注意: EUserv 登录页存在拼写错误 "yout"，保留原始字符串用于匹配实际页面。
TWO_FA_PROMPT = (
    "To finish the login process enter the PIN that is shown in yout authenticator app."
)
TWO_FA_PROMPTS = (
    TWO_FA_PROMPT,
    "To finish the login process enter the PIN that is shown in your authenticator app.",
)
LOGIN_SUCCESS_INDICATORS = ("Hello", "Confirm or change your customer data here")
RENEWAL_DATE_PATTERN = r"Contract extension possible from"
UNKNOWN_DATE = "未知日期"
HTML_PARSER = "html.parser"

# URL 常量
EUSERV_ORIGIN = "https://support.euserv.com"
EUSERV_BASE_URL = f"{EUSERV_ORIGIN}/index.iphp"
EUSERV_CAPTCHA_URL = f"{EUSERV_ORIGIN}/securimage_show.php"
TRUECAPTCHA_API_URL = "https://api.apitruecaptcha.org/one/gettext"

# RFC 5280 AIA caIssuers OID (1.3.6.1.5.5.7.48.2)
_AIA_CA_ISSUERS_OID = b"\x06\x08\x2b\x06\x01\x05\x05\x07\x30\x02"
_AIA_MAX_CERT_BYTES = 65536
_AIA_MAX_DEPTH = 3

# IMAP 日期月份映射 (避免依赖 locale 的 %b)
_IMAP_MONTHS = (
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


def _format_imap_date(d: date) -> str:
    """格式化 IMAP SINCE 日期 (始终使用英文月份缩写，不依赖系统 locale)"""
    return f"{d.day:02d}-{_IMAP_MONTHS[d.month - 1]}-{d.year}"


@dataclass
class BotConfig:
    """脚本配置，支持从环境变量加载或显式注入。"""

    euserv_username: str = ""
    euserv_password: str = ""
    euserv_2fa: str = ""
    captcha_userid: str = ""
    captcha_apikey: str = ""
    email_host: str = ""
    email_username: str = ""
    email_password: str = ""
    notification_email: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    github_output: str = ""

    @classmethod
    def from_env(cls) -> "BotConfig":
        email_host = os.getenv("EMAIL_HOST", EMAIL_HOST)
        smtp_host_env = os.getenv("SMTP_HOST", "")
        if smtp_host_env:
            smtp_host = smtp_host_env
        elif SMTP_HOST:
            smtp_host = SMTP_HOST
        else:
            smtp_host = _infer_smtp_host(email_host)
        smtp_port_env = os.getenv("SMTP_PORT", "")
        smtp_port = (
            _parse_smtp_port(smtp_port_env)
            if smtp_port_env and smtp_port_env.strip()
            else SMTP_PORT
        )
        return cls(
            euserv_username=os.getenv("EUSERV_USERNAME", EUSERV_USERNAME),
            euserv_password=os.getenv("EUSERV_PASSWORD", EUSERV_PASSWORD),
            euserv_2fa=os.getenv("EUSERV_2FA", EUSERV_2FA),
            captcha_userid=os.getenv("CAPTCHA_USERID", CAPTCHA_USERID),
            captcha_apikey=os.getenv("CAPTCHA_APIKEY", CAPTCHA_APIKEY),
            email_host=email_host,
            email_username=os.getenv("EMAIL_USERNAME", EMAIL_USERNAME),
            email_password=os.getenv("EMAIL_PASSWORD", EMAIL_PASSWORD),
            notification_email=os.getenv("NOTIFICATION_EMAIL", NOTIFICATION_EMAIL),
            smtp_host=smtp_host,
            smtp_port=smtp_port,
            github_output=os.getenv("GITHUB_OUTPUT", GITHUB_OUTPUT),
        )


class LogLevel(Enum):
    """日志级别枚举"""

    INFO = "ℹ️"
    SUCCESS = "✅"
    WARNING = "⚠️"
    ERROR = "❌"
    PROGRESS = "🔄"
    CELEBRATION = "🎉"


def _hotp(key: str, counter: int, digits: int = 6, digest: str = "sha1") -> str:
    """HOTP 算法实现"""
    if digits <= 0:
        raise ValueError("digits must be positive")
    normalized = re.sub(r"[\s-]", "", key).rstrip("=").upper()
    padded = normalized + "=" * ((8 - len(normalized)) % 8)
    key_bytes = base64.b32decode(padded)
    counter_bytes = struct.pack(">Q", counter)
    mac = hmac.new(key_bytes, counter_bytes, digest).digest()
    offset = mac[-1] & 0x0F
    binary = struct.unpack(">L", mac[offset : offset + 4])[0] & 0x7FFFFFFF
    code = binary % (10**digits)
    return f"{code:0{digits}d}"


def _totp(key: str, time_step: int = 30, digits: int = 6, digest: str = "sha1") -> str:
    """TOTP 算法实现"""
    return _hotp(key, int(time.time() / time_step), digits, digest)


def _safe_eval_math(expr: str) -> int | None:
    """安全计算简单数学表达式 (仅支持 +, -, *, / 与一元正负号)"""
    ops: dict[Any, Callable[[Any, Any], Any]] = {
        ast.Add: operator.add,
        ast.Sub: operator.sub,
        ast.Mult: operator.mul,
        ast.Div: operator.floordiv,
    }
    unary_ops: dict[Any, Callable[[Any], Any]] = {
        ast.UAdd: operator.pos,
        ast.USub: operator.neg,
    }

    def _eval(node):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float)) and not isinstance(
                node.value, bool
            ):
                return node.value
            raise ValueError("Unsupported constant")
        if isinstance(node, ast.BinOp) and type(node.op) in ops:
            return ops[type(node.op)](_eval(node.left), _eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in unary_ops:
            return unary_ops[type(node.op)](_eval(node.operand))
        raise ValueError("Unsupported expression")

    try:
        return int(_eval(ast.parse(expr, mode="eval").body))
    except (SyntaxError, ValueError, TypeError, ZeroDivisionError):
        return None


def _clean_math_expr(raw: str) -> str:
    """统一清洗验证码数学表达式：替换常见字符并保留数字与运算符。"""
    cleaned = (
        raw.replace("x", "*")
        .replace("X", "*")
        .replace("=", "")
        .replace(" ", "")
        .strip()
    )
    return "".join(c for c in cleaned if c in "0123456789+-*/")


def _try_solve_math(raw: str) -> str | None:
    """尝试将原始文本作为数学表达式求解，失败返回 None。"""
    cleaned = _clean_math_expr(raw)
    if cleaned and any(op in cleaned for op in ["+", "-", "*", "/"]):
        result = _safe_eval_math(cleaned)
        if result is not None:
            return str(result)
    return None


def _find_earliest_renewal_date(server_list: list[dict]) -> str | None:
    """从服务器列表中查找最早的有效续约日期。"""
    earliest_date: str | None = None
    for server in server_list:
        server_date = server.get("date")
        if server_date and server_date != UNKNOWN_DATE:
            if earliest_date is None or server_date < earliest_date:
                earliest_date = server_date
    return earliest_date


def _sanitize_debug_html(html: str) -> str:
    """脱敏调试页面 HTML，移除邮箱、会话标识与隐藏表单值。"""

    def _redact_input_tag(match: re.Match) -> str:
        tag = match.group(0)
        if not re.search(r"""type\s*=\s*["']?hidden["']?""", tag, flags=re.I):
            return tag
        return re.sub(
            r"""(value\s*=\s*)(?:"[^"]*"|'[^']*'|[^\s>]+)""",
            r'\1"***"',
            tag,
            flags=re.I,
        )

    sanitized = re.sub(r"<input\b[^>]*>", _redact_input_tag, html, flags=re.I)
    sanitized = re.sub(
        r"[a-zA-Z0-9._%+-]{1,64}@(?:[a-zA-Z0-9-]{1,63}\.){1,10}[a-zA-Z]{2,24}",
        "***@***",
        sanitized,
    )
    sanitized = re.sub(
        r"""(["']?\b(?:sess_id|PHPSESSID)\b["']?\s*[=:]\s*["']?)([a-z0-9._~%+-]+)""",
        r"\1***",
        sanitized,
        flags=re.I,
    )
    return sanitized


class _SSLContextAdapter(HTTPAdapter):
    """使用自定义严格 SSLContext 的 HTTPS 适配器。"""

    def __init__(self, ssl_context: ssl.SSLContext, **kwargs: Any) -> None:
        self._ssl_context = ssl_context
        super().__init__(**kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any):
        kwargs["ssl_context"] = self._ssl_context
        return super().init_poolmanager(*args, **kwargs)


def _extract_ca_issuers_from_der(der: bytes) -> list[str]:
    """从 X.509 DER 证书字节中提取 AIA caIssuers HTTP/HTTPS URI。"""
    urls: list[str] = []
    pos = 0
    while True:
        idx = der.find(_AIA_CA_ISSUERS_OID, pos)
        if idx == -1:
            break
        pos = idx + len(_AIA_CA_ISSUERS_OID)
        if pos + 2 > len(der) or der[pos] != 0x86:
            continue
        length = der[pos + 1]
        if length >= 0x80 or pos + 2 + length > len(der):
            continue
        url = der[pos + 2 : pos + 2 + length].decode("ascii", errors="ignore")
        if url.startswith(("http://", "https://")):
            urls.append(url)
    return urls


def _is_safe_aia_url(url: str) -> bool:
    """校验 AIA 下载 URL，仅允许公网 HTTP/HTTPS 地址。"""
    parsed = urlparse(url)
    host = (parsed.hostname or "").strip().lower()
    if parsed.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith((".local", ".internal")):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _fetch_aia_intermediate(url: str) -> tuple[str, list[str]] | None:
    """下载并校验证书链中的非自签名 CA 中间证书。"""
    if not _is_safe_aia_url(url):
        return None
    resp = requests.get(url, timeout=API_TIMEOUT_SECONDS)
    resp.raise_for_status()
    raw = resp.content
    if len(raw) > _AIA_MAX_CERT_BYTES:
        return None
    inter_pem = (
        raw.decode("ascii")
        if raw.startswith(b"-----BEGIN")
        else ssl.DER_cert_to_PEM_cert(raw)
    )
    tmp_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    tmp_ctx.load_verify_locations(cadata=inter_pem)
    ca_certs = tmp_ctx.get_ca_certs()
    if not ca_certs:
        return None
    info = ca_certs[0]
    if info.get("subject") == info.get("issuer"):
        return None
    next_urls = list(
        info.get("caIssuers")
        or _extract_ca_issuers_from_der(ssl.PEM_cert_to_DER_cert(inter_pem))
    )
    return inter_pem, next_urls


def _collect_aia_intermediates(
    pending_urls: list[str], max_depth: int
) -> list[str]:
    """按 AIA 链递归收集非自签名 CA 中间证书。"""
    intermediates: list[str] = []
    seen: set[str] = set()
    for _ in range(max_depth):
        next_urls: list[str] = []
        for url in pending_urls:
            if url in seen:
                continue
            seen.add(url)
            try:
                fetched = _fetch_aia_intermediate(url)
            except (requests.RequestException, ssl.SSLError, OSError, ValueError):
                continue
            if fetched is not None:
                inter_pem, child_urls = fetched
                intermediates.append(inter_pem)
                next_urls.extend(child_urls)
        if not next_urls:
            break
        pending_urls = next_urls
    return intermediates


def _build_aia_ssl_context(
    host: str, port: int = 443, max_depth: int = _AIA_MAX_DEPTH
) -> ssl.SSLContext | None:
    """构造带 AIA 中间证书的严格根证书校验 SSLContext。"""
    leaf_pem = ssl.get_server_certificate((host, port), timeout=HTTP_TIMEOUT_SECONDS)
    pending_urls = _extract_ca_issuers_from_der(ssl.PEM_cert_to_DER_cert(leaf_pem))
    intermediates = _collect_aia_intermediates(pending_urls, max_depth)
    if not intermediates:
        return None
    ctx = ssl.create_default_context(cafile=requests_certs.where())
    ctx.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.load_verify_locations(cadata="\n".join(intermediates))
    return ctx


class EmailNotifier:
    """状态通知邮件发送器。"""

    def __init__(
        self, config: BotConfig, log_fn: Callable[[str, LogLevel], None]
    ) -> None:
        self.config = config
        self.log_fn = log_fn

    def send_status_email(self, subject_status: str, log_messages: list[str]) -> None:
        """发送状态通知邮件。"""
        if not (
            self.config.notification_email
            and self.config.email_username
            and self.config.email_password
        ):
            self.log_fn(
                "邮件通知所需的一个或多个Secrets未设置，跳过发送邮件。",
                LogLevel.INFO,
            )
            return
        if not self.config.smtp_host:
            self.log_fn("无法推断 SMTP 服务器地址，跳过发送邮件。", LogLevel.INFO)
            return
        self.log_fn("正在准备发送状态通知邮件...", LogLevel.INFO)
        sender = self.config.email_username
        recipient = self.config.notification_email
        subject = f"Euserv 续约脚本运行报告 - {subject_status}"
        body = "Euserv 自动续约脚本本次运行的详细日志如下：\n\n" + "\n".join(
            log_messages
        )
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = recipient
        try:
            if self.config.smtp_port == 465:
                with smtplib.SMTP_SSL(
                    self.config.smtp_host,
                    self.config.smtp_port,
                    timeout=HTTP_TIMEOUT_SECONDS,
                ) as server:
                    server.login(
                        self.config.email_username, self.config.email_password
                    )
                    server.sendmail(
                        self.config.email_username, [recipient], msg.as_string()
                    )
            else:
                with smtplib.SMTP(
                    self.config.smtp_host,
                    self.config.smtp_port,
                    timeout=HTTP_TIMEOUT_SECONDS,
                ) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(
                        self.config.email_username, self.config.email_password
                    )
                    server.sendmail(
                        self.config.email_username, [recipient], msg.as_string()
                    )
            self.log_fn("状态通知邮件已成功发送！", LogLevel.CELEBRATION)
        except (smtplib.SMTPException, OSError) as e:
            self.log_fn(f"发送邮件失败: {e}", LogLevel.ERROR)


class CaptchaSolver:
    """验证码识别器 (本地 ddddocr + TrueCaptcha API)。"""

    def __init__(
        self, config: BotConfig, log_fn: Callable[[str, LogLevel], None]
    ) -> None:
        self.config = config
        self.log_fn = log_fn
        self._ocr = None  # OCR 实例懒加载

    def _get_ocr(self):
        """获取或创建 OCR 实例（懒加载单例）"""
        if self._ocr is None:
            import ddddocr

            self._ocr = ddddocr.DdddOcr(show_ad=False)
            self._ocr.set_ranges("0123456789+-xX*/=")
        return self._ocr

    def prewarm_ocr(self, get_ocr: Callable[[], Any] | None = None) -> None:
        """预加载 OCR 模型，减少首次识别延迟"""
        self.log_fn("正在预加载 OCR 模型...", LogLevel.PROGRESS)
        try:
            (get_ocr or self._get_ocr)()
            self.log_fn("OCR 模型预加载完成", LogLevel.SUCCESS)
        except Exception as e:
            self.log_fn(f"OCR 预加载失败 (将在需要时重试): {e}", LogLevel.WARNING)

    def _solve_captcha_local(
        self, image_bytes: bytes, ocr: Any = None
    ) -> str | None:
        """使用本地 ddddocr 识别验证码"""
        if ocr is None:
            ocr = self._get_ocr()
        captcha_text = ocr.classification(image_bytes)

        if not captcha_text:
            return None

        # 尝试作为数学表达式计算
        result = _try_solve_math(captcha_text)
        return result if result else captcha_text

    def _parse_api_response(
        self, result_data: Any, attempt: int, max_retries: int
    ) -> tuple[bool, str | None]:
        """解析 TrueCaptcha API 响应，返回 (是否终止重试, 识别结果)。"""
        if not isinstance(result_data, dict):
            self.log_fn(
                f"API返回格式异常 (尝试 {attempt + 1}/{max_retries})",
                LogLevel.WARNING,
            )
            return False, None

        if result_data.get("status") == "error":
            self.log_fn(
                f"API返回错误: {result_data.get('message')}", LogLevel.INFO
            )
            return True, None

        captcha_text = result_data.get("result")
        if captcha_text:
            result = _try_solve_math(captcha_text)
            return True, (result if result else captcha_text)

        self.log_fn(
            f"API未返回识别结果 (尝试 {attempt + 1}/{max_retries})",
            LogLevel.WARNING,
        )
        return False, None

    def _solve_captcha_api(self, image_bytes: bytes) -> str | None:
        """使用 TrueCaptcha API 识别验证码"""
        encoded_string = base64.b64encode(image_bytes).decode("ascii")

        data = {
            "userid": self.config.captcha_userid,
            "apikey": self.config.captcha_apikey,
            "data": encoded_string,
        }

        max_retries = 3
        for attempt in range(max_retries):
            try:
                # 使用全局 requests.post 而非 session.post，
                # 避免将 EUserv 的 cookies 发送到第三方 API
                api_response = requests.post(
                    url=TRUECAPTCHA_API_URL, json=data, timeout=API_TIMEOUT_SECONDS
                )
                api_response.raise_for_status()
                should_stop, value = self._parse_api_response(
                    api_response.json(), attempt, max_retries
                )
                if should_stop:
                    return value
            except requests.RequestException as e:
                self.log_fn(
                    f"API请求失败 (尝试 {attempt + 1}/{max_retries}): {e}",
                    LogLevel.INFO,
                )
            if attempt < max_retries - 1:
                time.sleep(RETRY_DELAY_SECONDS)

        return None

    def solve(
        self,
        image_bytes: bytes,
        attempt: int = 1,
        solve_local: Callable[[bytes], str | None] | None = None,
        solve_api: Callable[[bytes], str | None] | None = None,
    ) -> str:
        """双保险验证码识别：本地优先，第3次尝试起强制使用API兜底"""
        local_fn = solve_local or self._solve_captcha_local
        api_fn = solve_api or self._solve_captcha_api

        api_tried = False
        # 如果是第3次（或更多次）尝试，且配置了 API，则直接使用 API
        if (
            attempt >= 3
            and self.config.captcha_userid
            and self.config.captcha_apikey
        ):
            self.log_fn(
                f"检测到第 {attempt} 次登录尝试，为保证成功率，直接切换到 TrueCaptcha API...",
                LogLevel.INFO,
            )
            api_tried = True
            result = api_fn(image_bytes)
            if result:
                self.log_fn(f"API 识别成功: {result}", LogLevel.INFO)
                return result

        # 否则优先尝试本地 OCR
        self.log_fn("正在使用本地 OCR (ddddocr) 识别验证码...", LogLevel.INFO)
        try:
            result = local_fn(image_bytes)
            if result:
                self.log_fn(f"本地 OCR 识别成功: {result}", LogLevel.INFO)
                return result
        except Exception as e:
            self.log_fn(f"本地 OCR 识别报错: {e}", LogLevel.INFO)

        if api_tried:
            raise CaptchaError("本地 OCR 和 TrueCaptcha API 均无法识别验证码")

        # 如果本地识别失败，回退到 API
        self.log_fn(
            "本地 OCR 识别失败，尝试切换到 TrueCaptcha API...", LogLevel.INFO
        )
        if self.config.captcha_userid and self.config.captcha_apikey:
            result = api_fn(image_bytes)
            if result:
                self.log_fn(f"API 识别成功: {result}", LogLevel.INFO)
                return result
            raise CaptchaError("TrueCaptcha API 也无法识别验证码")
        raise CaptchaError("本地 OCR 识别失败且未配置 API 凭据")


class ImapPinClient:
    """IMAP PIN 邮件检索客户端。"""

    def __init__(
        self, config: BotConfig, log_fn: Callable[[str, LogLevel], None]
    ) -> None:
        self.config = config
        self.log_fn = log_fn

    @staticmethod
    def build_pin_search_criteria() -> str:
        """构造 PIN 邮件搜索条件，SINCE 取昨天以兼容跨时区与 00:00 UTC 执行。"""
        since_str = _format_imap_date(date.today() - timedelta(days=1))
        return (
            f'(SINCE "{since_str}" FROM "no-reply@euserv.com" '
            'SUBJECT "EUserv - PIN for the Confirmation of a Security Check")'
        )

    def get_latest_pin_email_uid(self, search_criteria: str) -> int:
        """获取当前邮箱中符合条件的最新邮件 UID，无匹配时返回 0。"""
        mail: imaplib.IMAP4_SSL | None = None
        try:
            mail = imaplib.IMAP4_SSL(
                self.config.email_host or "imap.gmail.com",
                timeout=HTTP_TIMEOUT_SECONDS,
            )
            mail.login(
                self.config.email_username or "", self.config.email_password or ""
            )
            mail.select("inbox")
            status, messages = mail.uid("search", None, search_criteria)
            if status != "OK" or not messages or not messages[0]:
                return 0
            uids: list[int] = []
            for token in messages[0].split():
                try:
                    uids.append(int(token))
                except (TypeError, ValueError):
                    continue
            return max(uids) if uids else 0
        finally:
            if mail is not None:
                try:
                    mail.logout()
                except Exception:
                    pass

    @staticmethod
    def _decode_email_part(part: Message) -> str:
        """解码单个邮件分段的文本内容。"""
        charset = part.get_content_charset() or "utf-8"
        payload = part.get_payload(decode=True)
        if payload is None:
            return ""
        if isinstance(payload, bytes):
            return payload.decode(charset, errors="replace")
        return str(payload)

    @staticmethod
    def _is_email_attachment(part: Message) -> bool:
        """判断邮件分段是否为附件。"""
        return "attachment" in (part.get("Content-Disposition") or "").lower()

    @staticmethod
    def extract_email_body(msg: Message) -> str:
        """从邮件消息中提取正文内容 (跳过附件并支持 HTML 回退)"""
        if not msg.is_multipart():
            return ImapPinClient._decode_email_part(msg)

        html_body: str | None = None
        for part in msg.walk():
            if part.is_multipart() or ImapPinClient._is_email_attachment(part):
                continue
            content_type = part.get_content_type()
            if content_type == "text/plain":
                return ImapPinClient._decode_email_part(part)
            if content_type == "text/html" and html_body is None:
                html_body = ImapPinClient._decode_email_part(part)
        if html_body is not None:
            return BeautifulSoup(html_body, HTML_PARSER).get_text("\n")
        return ""

    def fetch_pin_from_email(
        self,
        mail: imaplib.IMAP4_SSL,
        search_criteria: str,
        min_uid: int = 0,
    ) -> str | None:
        """从邮箱中搜索并提取PIN码 (仅接受 UID 大于 min_uid 的邮件)"""
        status, messages = mail.uid("search", None, search_criteria)
        if status != "OK" or not messages or not messages[0]:
            return None

        uids: list[int] = []
        for token in messages[0].split():
            try:
                uid = int(token)
            except (TypeError, ValueError):
                continue
            if uid > min_uid:
                uids.append(uid)
        if not uids:
            return None

        latest_uid = str(max(uids))
        _, data = mail.uid("fetch", latest_uid, "(RFC822)")
        if not data:
            return None
        raw_data = None
        for item in data:
            if (
                isinstance(item, tuple)
                and len(item) > 1
                and isinstance(item[1], bytes)
            ):
                raw_data = item[1]
                break
        if raw_data is None:
            return None
        msg = email.message_from_bytes(raw_data)
        body = self.extract_email_body(msg)

        pin_match = re.search(r"PIN:\s*\n?(\d{6})", body, re.IGNORECASE)
        if pin_match:
            return pin_match.group(1)
        return None

    def try_fetch_pin_once(
        self, search_criteria: str, min_uid: int = 0
    ) -> str | None:
        """单次尝试从 Gmail 获取 PIN 码"""
        mail = imaplib.IMAP4_SSL(
            self.config.email_host or "imap.gmail.com",
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        try:
            mail.login(
                self.config.email_username or "", self.config.email_password or ""
            )
            mail.select("inbox")
            pin = self.fetch_pin_from_email(mail, search_criteria, min_uid=min_uid)
            if pin:
                self.log_fn(
                    f"成功从Gmail获取PIN码: ****{str(pin)[-2:]}", LogLevel.INFO
                )
                return pin
        finally:
            try:
                mail.logout()
            except Exception:
                pass
        return None

    def get_pin(
        self,
        min_uid: int = 0,
        fetch_once: Callable[..., str | None] | None = None,
    ) -> str:
        """从Gmail获取PIN码"""
        self.log_fn("正在连接Gmail获取PIN码...", LogLevel.INFO)
        search_criteria = self.build_pin_search_criteria()
        fetch_fn = fetch_once or self.try_fetch_pin_once

        last_error: Exception | None = None
        for i in range(EMAIL_MAX_RETRIES):
            try:
                pin = fetch_fn(search_criteria, min_uid=min_uid)
                if pin:
                    return pin
                if i < EMAIL_MAX_RETRIES - 1:
                    self.log_fn(
                        f"第{i + 1}次尝试：未找到PIN邮件，等待{EMAIL_CHECK_INTERVAL}秒...",
                        LogLevel.INFO,
                    )
                    time.sleep(EMAIL_CHECK_INTERVAL)
                else:
                    self.log_fn(
                        f"第{i + 1}次尝试：未找到PIN邮件。", LogLevel.INFO
                    )
            except (imaplib.IMAP4.error, OSError) as e:
                last_error = e
                self.log_fn(
                    f"获取PIN码时发生错误 (尝试 {i + 1}/{EMAIL_MAX_RETRIES}): {e}",
                    LogLevel.INFO,
                )
                if i < EMAIL_MAX_RETRIES - 1:
                    self.log_fn(
                        f"将在 {EMAIL_CHECK_INTERVAL} 秒后重试...", LogLevel.INFO
                    )
                    time.sleep(EMAIL_CHECK_INTERVAL)
        if last_error:
            raise PinRetrievalError(f"邮件连接错误: {last_error}") from last_error
        raise PinRetrievalError("多次尝试后仍无法获取PIN码邮件。")


class RenewalBot:
    """
    Euserv VPS 自动续期机器人类。

    封装了所有业务逻辑和状态，提供更好的可测试性和可维护性。
    """

    def __init__(self, config: BotConfig | None = None):
        """初始化机器人实例。"""
        self.config = config if config is not None else BotConfig.from_env()
        self.log_messages: list[str] = []
        self.current_login_attempt = 1
        self.session: requests.Session | None = None
        self.sess_id: str | None = None
        self._ssl_context: ssl.SSLContext | None = None
        self._captcha_solver = CaptchaSolver(self.config, self.log)
        self._email_notifier = EmailNotifier(self.config, self.log)
        self._pin_client = ImapPinClient(self.config, self.log)

    @property
    def _ocr(self):
        """OCR 实例（转发到 CaptchaSolver，保持向后兼容）。"""
        return self._captcha_solver._ocr

    @_ocr.setter
    def _ocr(self, value) -> None:
        self._captcha_solver._ocr = value

    def _cleanup(self) -> None:
        """清理资源，关闭 HTTP Session"""
        if self.session is not None:
            self.session.close()
            self.session = None

    # ==================== 日志相关 ====================

    def log(self, info: str, level: LogLevel = LogLevel.INFO) -> None:
        """记录日志消息到实例日志列表。"""
        formatted = f"{level.value} {info}" if level != LogLevel.INFO else info
        print(formatted)
        self.log_messages.append(formatted)

    # ==================== 配置验证 ====================

    def validate_config(self) -> tuple[bool, list[str]]:
        """验证必需配置，返回 (是否通过, 缺失项列表)。"""
        required = {
            "EUSERV_USERNAME": self.config.euserv_username,
            "EUSERV_PASSWORD": self.config.euserv_password,
            "EMAIL_HOST": self.config.email_host,
            "EMAIL_USERNAME": self.config.email_username,
            "EMAIL_PASSWORD": self.config.email_password,
        }
        missing = [k for k, v in required.items() if not v]
        return len(missing) == 0, missing

    # ==================== 邮件发送 ====================

    def send_status_email(self, subject_status: str) -> None:
        """发送状态通知邮件。"""
        self._email_notifier.send_status_email(subject_status, self.log_messages)

    # ==================== OCR 相关 ====================

    def _get_ocr(self):
        """获取或创建 OCR 实例（懒加载单例）"""
        return self._captcha_solver._get_ocr()

    def prewarm_ocr(self) -> None:
        """预加载 OCR 模型，减少首次识别延迟"""
        self._captcha_solver.prewarm_ocr(get_ocr=self._get_ocr)

    def _solve_captcha_local(self, image_bytes: bytes) -> str | None:
        """使用本地 ddddocr 识别验证码"""
        return self._captcha_solver._solve_captcha_local(
            image_bytes, ocr=self._get_ocr()
        )

    def _solve_captcha_api(self, image_bytes: bytes) -> str | None:
        """使用 TrueCaptcha API 识别验证码"""
        return self._captcha_solver._solve_captcha_api(image_bytes)

    def _solve_captcha(self, image_bytes: bytes) -> str:
        """双保险验证码识别：本地优先，第3次尝试起强制使用API兜底"""
        return self._captcha_solver.solve(
            image_bytes,
            attempt=self.current_login_attempt,
            solve_local=self._solve_captcha_local,
            solve_api=self._solve_captcha_api,
        )

    # ==================== 验证码和2FA处理 ====================

    def _require_session(self) -> requests.Session:
        """返回当前 HTTP 会话，未初始化时抛出 LoginError。"""
        if self.session is None:
            raise LoginError("HTTP 会话未初始化")
        return self.session

    def _handle_captcha(
        self, url: str, captcha_image_url: str, headers: dict
    ) -> requests.Response | None:
        """处理图片验证码，返回更新后的响应"""
        self.log("检测到图片验证码，正在处理...")
        session = self._require_session()
        image_res = session.get(
            captcha_image_url,
            headers={"user-agent": USER_AGENT},
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        image_res.raise_for_status()
        image_bytes = image_res.content

        captcha_code = self._solve_captcha(image_bytes)

        self.log(f"验证码计算结果是: {captcha_code}")
        post_data = {
            "email": self.config.euserv_username,
            "password": self.config.euserv_password,
            "subaction": "login",
            "sess_id": self.sess_id,
            "captcha_code": str(captcha_code),
        }
        response = session.post(
            url, headers=headers, data=post_data, timeout=HTTP_TIMEOUT_SECONDS
        )
        response.raise_for_status()

        if CAPTCHA_PROMPT in response.text:
            self.log("图片验证码验证失败")
            # 验证失败时保存验证码图片用于调试
            try:
                with open("captcha_failed.png", "wb") as f:
                    f.write(image_bytes)
                self.log(
                    f"失败的验证码图片已保存到 captcha_failed.png，识别结果为: {captcha_code}"
                )
            except OSError as e:
                self.log(f"保存验证码图片失败: {e}")
            return None
        self.log("图片验证码验证通过")
        return response

    def _handle_2fa(self, response_text: str) -> requests.Response | None:
        """处理2FA验证，返回更新后的响应"""
        self.log("检测到需要2FA验证")
        if not self.config.euserv_2fa:
            self.log("未配置EUSERV_2FA Secret，无法进行2FA登录。")
            return None

        two_fa_code = _totp(self.config.euserv_2fa)
        self.log(f"已生成2FA动态密码: ****{two_fa_code[-2:]}")

        soup = BeautifulSoup(response_text, HTML_PARSER)
        hidden_inputs = soup.find_all("input", type="hidden")
        two_fa_data = {
            str(inp["name"]): str(inp.get("value", ""))
            for inp in hidden_inputs
            if inp.get("name")
        }
        two_fa_data["pin"] = two_fa_code

        session = self._require_session()
        response = session.post(
            EUSERV_BASE_URL,
            headers={"user-agent": USER_AGENT, "origin": EUSERV_ORIGIN},
            data=two_fa_data,
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        if any(p in response.text for p in TWO_FA_PROMPTS):
            self.log("2FA验证失败")
            return None
        self.log("2FA验证通过")
        return response

    @staticmethod
    def _is_login_success(response_text: str) -> bool:
        """检查是否登录成功"""
        return any(indicator in response_text for indicator in LOGIN_SUCCESS_INDICATORS)

    # ==================== 登录流程 ====================

    def _refresh_session(self) -> None:
        """续期流程后重新登录，确保 session 未过期。"""
        self.log("续期操作时间较长，正在重新登录以刷新 session...")
        self._cleanup()
        self._perform_login()

    def _safe_refresh_session(self) -> None:
        """安全刷新 session，失败时仅记录警告而不影响主流程状态。"""
        try:
            self._refresh_session()
        except LoginError as e:
            self.log(f"刷新 session 失败 (不影响已提交的续约): {e}", LogLevel.WARNING)

    def _create_https_adapter(self, retry_strategy: Retry) -> HTTPAdapter:
        """创建 HTTPS 适配器，已缓存 AIA SSLContext 时优先复用。"""
        if self._ssl_context is not None:
            return _SSLContextAdapter(self._ssl_context, max_retries=retry_strategy)
        return HTTPAdapter(max_retries=retry_strategy)

    def _try_enable_aia_ssl(
        self,
        session: requests.Session,
        retry_strategy: Retry,
        err: requests.exceptions.SSLError,
    ) -> bool:
        """当服务端缺失中间证书时尝试通过 AIA 补全并保持严格根证书校验。"""
        err_text = str(err)
        if (
            "CERTIFICATE_VERIFY_FAILED" not in err_text
            and "unable to get local issuer certificate" not in err_text
        ):
            return False
        host = urlparse(EUSERV_ORIGIN).hostname or "support.euserv.com"
        try:
            ctx = _build_aia_ssl_context(host)
        except (OSError, ssl.SSLError, ValueError):
            return False
        if ctx is None:
            return False
        self._ssl_context = ctx
        session.mount("https://", self._create_https_adapter(retry_strategy))
        self.log(
            "检测到服务端证书链不完整，已通过 AIA 补全中间证书并保持完整根证书校验",
            LogLevel.WARNING,
        )
        return True

    def _perform_login(self) -> None:
        """执行登录流程，包含重试逻辑。成功后设置 self.sess_id 和 self.session。"""
        headers = {"user-agent": USER_AGENT, "origin": EUSERV_ORIGIN}
        session = requests.Session()
        self.session = session

        # 配置自动重试策略 (仅对连接错误和 5xx 状态码重试，且仅针对幂等方法)
        retry_strategy = Retry(
            total=2,
            backoff_factor=1,
            status_forcelist=[500, 502, 503, 504],
            allowed_methods=["GET", "HEAD"],
        )
        session.mount("https://", self._create_https_adapter(retry_strategy))

        for attempt in range(LOGIN_MAX_RETRY_COUNT):
            self.current_login_attempt = attempt + 1
            if attempt > 0:
                self.log(f"登录尝试第 {attempt + 1}/{LOGIN_MAX_RETRY_COUNT} 次...")
                time.sleep(RETRY_DELAY_SECONDS)

            try:
                if self._attempt_login(headers):
                    return
            except requests.exceptions.SSLError as e:
                self.log(f"登录尝试失败: {e}")
                if self._ssl_context is None:
                    self._try_enable_aia_ssl(session, retry_strategy, e)
            except (requests.RequestException, ValueError, CaptchaError) as e:
                self.log(f"登录尝试失败: {e}")

        raise LoginError("登录失败次数过多，退出脚本。")

    def _attempt_login(self, headers: dict) -> bool:
        """单次登录尝试，成功返回 True 并设置 self.sess_id/self.session。"""
        session = self._require_session()
        sess_res = session.get(
            EUSERV_BASE_URL, headers=headers, timeout=HTTP_TIMEOUT_SECONDS
        )
        sess_res.raise_for_status()
        sess_id = sess_res.cookies.get("PHPSESSID")
        if not sess_id:
            raise ValueError("无法从初始响应的Cookie中找到PHPSESSID")

        # [C1 fix] 立即同步 sess_id，确保后续验证码/2FA 流程可用
        self.sess_id = sess_id

        # 模拟浏览器行为：请求 logo 以获取完整的 Cookie 链
        session.get(
            f"{EUSERV_ORIGIN}/pic/logo_small.png",
            headers=headers,
            timeout=HTTP_TIMEOUT_SECONDS,
        )

        login_data = {
            "email": self.config.euserv_username,
            "password": self.config.euserv_password,
            "form_selected_language": "en",
            "Submit": "Login",
            "subaction": "login",
            "sess_id": sess_id,
        }
        response = session.post(
            EUSERV_BASE_URL,
            headers=headers,
            data=login_data,
            timeout=HTTP_TIMEOUT_SECONDS,
        )
        response.raise_for_status()

        if self._is_login_success(response.text):
            self.log("登录成功")
            return True

        # 处理验证码
        if CAPTCHA_PROMPT in response.text:
            response = self._handle_captcha(EUSERV_BASE_URL, EUSERV_CAPTCHA_URL, headers)
            if response is None:
                return False

        # 处理2FA
        if any(p in response.text for p in TWO_FA_PROMPTS):
            response = self._handle_2fa(response.text)
            if response is None:
                return False

        if self._is_login_success(response.text):
            self.log("登录成功")
            return True

        self.log("登录失败，所有验证尝试后仍未成功。")
        return False

    # ==================== PIN 码获取 ====================

    @staticmethod
    def _extract_email_body(msg: Message) -> str:
        """从邮件消息中提取正文内容"""
        return ImapPinClient.extract_email_body(msg)

    def _fetch_pin_from_email(
        self,
        mail: imaplib.IMAP4_SSL,
        search_criteria: str,
        min_uid: int = 0,
    ) -> str | None:
        """从邮箱中搜索并提取PIN码 (仅接受 UID 大于 min_uid 的邮件)"""
        return self._pin_client.fetch_pin_from_email(
            mail, search_criteria, min_uid=min_uid
        )

    def _try_fetch_pin_once(
        self, search_criteria: str, min_uid: int = 0
    ) -> str | None:
        """单次尝试从 Gmail 获取 PIN 码"""
        return self._pin_client.try_fetch_pin_once(
            search_criteria, min_uid=min_uid
        )

    @staticmethod
    def _build_pin_search_criteria() -> str:
        """构造 PIN 邮件搜索条件，SINCE 取昨天以兼容跨时区与 00:00 UTC 执行。"""
        return ImapPinClient.build_pin_search_criteria()

    def _get_latest_pin_email_uid(self, search_criteria: str) -> int:
        """获取当前邮箱中符合条件的最新邮件 UID，无匹配时返回 0。"""
        return self._pin_client.get_latest_pin_email_uid(search_criteria)

    def _get_pin_from_gmail(self, min_uid: int = 0) -> str:
        """从Gmail获取PIN码"""
        return self._pin_client.get_pin(
            min_uid=min_uid, fetch_once=self._try_fetch_pin_once
        )

    # ==================== 服务器列表 ====================

    def _parse_server_row(self, tr) -> dict | None:
        """解析单行 <tr> 元素，返回服务器信息字典，无效行返回 None。"""
        server_id_tag = tr.select_one(".td-z1-sp1-kc")
        if not server_id_tag:
            return None
        server_id = server_id_tag.get_text(strip=True)
        action_container = tr.select_one(".td-z1-sp2-kc .kc2_order_action_container")
        if not action_container:
            return None
        action_text = action_container.get_text()
        if RENEWAL_DATE_PATTERN in action_text:
            renewal_date_match = re.search(r"\d{4}-\d{2}-\d{2}", action_text)
            renewal_date = (
                renewal_date_match.group(0) if renewal_date_match else UNKNOWN_DATE
            )
            return {"id": server_id, "renewable": False, "date": renewal_date}
        has_extend_action = (
            "Extend contract" in action_text
            or action_container.find(
                ["input", "button", "a"],
                attrs={"value": re.compile(r"Extend contract", re.I)},
            )
            is not None
            or action_container.select_one(
                "input[name='Submit'], .kc2_order_extend_contract_term_container"
            )
            is not None
        )
        if has_extend_action:
            return {"id": server_id, "renewable": True, "date": None}
        return None

    def _get_servers(self) -> list[dict]:
        """获取服务器列表及其续约状态"""
        self.log("正在访问服务器列表页面...")
        url = f"{EUSERV_BASE_URL}?sess_id={self.sess_id}"
        headers = {"user-agent": USER_AGENT}
        session = self._require_session()
        f = session.get(url=url, headers=headers, timeout=HTTP_TIMEOUT_SECONDS)
        f.raise_for_status()
        soup = BeautifulSoup(f.text, HTML_PARSER)
        selector = "#kc2_order_customer_orders_tab_content_1 .kc2_order_table.kc2_content_table tr, #kc2_order_customer_orders_tab_content_2 .kc2_order_table.kc2_content_table tr"
        matched_rows = soup.select(selector)
        server_list = [
            s for s in (self._parse_server_row(tr) for tr in matched_rows) if s is not None
        ]
        self.log(f"发现 {len(server_list)} 台服务器合同")

        if not server_list:
            self.log(
                "未能从页面解析出任何服务器信息，可能是页面结构变化！",
                LogLevel.WARNING,
            )
            # 保存已脱敏的 HTML 用于离线调试
            try:
                with open("debug_page.html", "w", encoding="utf-8") as debug_f:
                    debug_f.write(_sanitize_debug_html(f.text))
                self.log("已保存页面 HTML 到 debug_page.html", LogLevel.INFO)
            except OSError as e:
                self.log(f"保存调试页面失败: {e}", LogLevel.WARNING)

        return server_list

    # ==================== 续期流程 ====================

    def _renew(self, order_id: str) -> None:
        """执行服务器续约流程"""
        self.log(f"正在为服务器 {order_id} 触发续订流程...")
        session = self._require_session()
        url = EUSERV_BASE_URL
        headers = {
            "user-agent": USER_AGENT,
            "Host": "support.euserv.com",
            "origin": EUSERV_ORIGIN,
        }
        data1 = {
            "Submit": "Extend contract",
            "sess_id": self.sess_id,
            "ord_no": order_id,
            "subaction": "choose_order",
            "choose_order_subaction": "show_contract_details",
        }
        step1 = session.post(
            url, headers=headers, data=data1, timeout=HTTP_TIMEOUT_SECONDS
        )
        step1.raise_for_status()

        # [Critical #2] 在发送 step2 前快照基线 UID，避免复用旧 PIN 邮件
        search_criteria = self._build_pin_search_criteria()
        try:
            baseline_uid = self._get_latest_pin_email_uid(search_criteria)
        except (imaplib.IMAP4.error, OSError) as e:
            self.log(
                f"获取基线邮件 UID 失败，将回退为 0: {e}", LogLevel.WARNING
            )
            baseline_uid = 0
        data2 = {
            "sess_id": self.sess_id,
            "subaction": "show_kc2_security_password_dialog",
            "prefix": "kc2_customer_contract_details_extend_contract_",
            "type": "1",
        }
        step2 = session.post(
            url, headers=headers, data=data2, timeout=HTTP_TIMEOUT_SECONDS
        )
        step2.raise_for_status()
        time.sleep(PIN_WAIT_SECONDS)
        pin = self._get_pin_from_gmail(min_uid=baseline_uid)
        data3 = {
            "auth": pin,
            "sess_id": self.sess_id,
            "subaction": "kc2_security_password_get_token",
            "prefix": "kc2_customer_contract_details_extend_contract_",
            "type": 1,
            "ident": f"kc2_customer_contract_details_extend_contract_{order_id}",
        }
        f = session.post(
            url, headers=headers, data=data3, timeout=HTTP_TIMEOUT_SECONDS
        )
        f.raise_for_status()
        response_json = f.json()
        if not isinstance(response_json, dict) or response_json.get("rs") != "success":
            raise RenewalError(f"获取Token失败: {f.text}")
        token_obj = response_json.get("token")
        token = token_obj.get("value") if isinstance(token_obj, dict) else None
        if not token:
            raise RenewalError(f"响应中缺少续期 Token: {f.text}")
        self.log("成功获取续期Token")
        data4 = {
            "sess_id": self.sess_id,
            "ord_id": order_id,
            "subaction": "kc2_customer_contract_details_extend_contract_term",
            "token": token,
        }
        final_res = session.post(
            url, headers=headers, data=data4, timeout=HTTP_TIMEOUT_SECONDS
        )
        final_res.raise_for_status()
        try:
            final_json = final_res.json()
        except ValueError:
            if (
                CAPTCHA_PROMPT in final_res.text
                or any(p in final_res.text for p in TWO_FA_PROMPTS)
                or 'name="subaction" value="login"' in final_res.text
                or "Please login" in final_res.text
            ):
                raise RenewalError("续期提交失败: 会话已失效或返回登录页")
        else:
            if (
                isinstance(final_json, dict)
                and "rs" in final_json
                and final_json.get("rs") != "success"
            ):
                raise RenewalError(f"续期提交失败: {final_res.text}")

    # ==================== 续期后检查 ====================

    def _log_non_renewable_servers(self, all_servers: list) -> None:
        """记录无需续期的服务器信息并输出下次续约日期。"""
        self.log("检测到所有服务器均无需续期。详情如下：", LogLevel.SUCCESS)
        non_renewable_servers = [
            server for server in all_servers if not server["renewable"]
        ]
        for server in non_renewable_servers:
            self.log(f"   - 服务器 {server['id']}: 可续约日期为 {server['date']}")

        earliest_date = _find_earliest_renewal_date(non_renewable_servers)
        if earliest_date and (self.config.github_output or GITHUB_OUTPUT):
            self._output_next_schedule(str(earliest_date))

    def _output_next_schedule(self, date_str: str) -> None:
        """输出下次续约日期的 cron 表达式到 GITHUB_OUTPUT。"""
        try:
            dt = date.fromisoformat(date_str)
            cron_expr = f"0 0 {dt.day} {dt.month} *"
            self.log(f"📅 下次续约日期: {date_str}", LogLevel.INFO)
            self.log(f"🔄 设置下次运行 cron: {cron_expr}", LogLevel.INFO)
            output_path = self.config.github_output or GITHUB_OUTPUT
            if not output_path:
                return
            with open(output_path, "a") as f:
                f.write(f"next_cron={cron_expr}\n")
                f.write(f"next_date={date_str}\n")
        except (ValueError, OSError) as e:
            self.log(f"解析续约日期失败: {e}", LogLevel.WARNING)

    def _process_server_renewals(self, servers_to_renew: list) -> bool:
        """处理服务器续期，返回是否全部成功。"""
        self.log(
            f"🔍 检测到 {len(servers_to_renew)} 台服务器需要续期: {[s['id'] for s in servers_to_renew]}"
        )
        all_success = True
        for server in servers_to_renew:
            self.log(f"\n🔄 --- 正在为服务器 {server['id']} 执行续期 ---")
            try:
                self._renew(server["id"])
                self.log(
                    f"服务器 {server['id']} 的续期流程已成功提交。", LogLevel.SUCCESS
                )
            except (RenewalError, PinRetrievalError, requests.RequestException) as e:
                self.log(
                    f"为服务器 {server['id']} 续期时发生严重错误: {e}", LogLevel.ERROR
                )
                all_success = False
        return all_success

    def _check_post_renewal_status(self) -> bool:
        """检查续期后的服务器状态，并显示下次续约日期。"""
        time.sleep(POST_RENEWAL_CHECK_DELAY)
        server_list = self._fetch_server_list_with_retry()
        servers_still_to_renew = [
            sv["id"] for sv in server_list if sv.get("renewable")
        ]

        if servers_still_to_renew:
            for server_id in servers_still_to_renew:
                self.log(
                    f"警告: 服务器 {server_id} 在续期操作后仍显示为可续约状态。",
                    LogLevel.WARNING,
                )
        elif server_list:
            self.log("所有服务器均已成功续订或无需续订！", LogLevel.CELEBRATION)
        else:
            self.log("续期后未能获取到任何服务器信息。", LogLevel.WARNING)

        # 无论续约状态如何，都尝试输出下次续约日期
        self._display_next_renewal_dates(server_list)
        return bool(server_list) and not servers_still_to_renew

    def _fetch_server_list_with_retry(self) -> list[dict]:
        """获取服务器列表，如果没有日期则重试一次。"""
        server_list = self._get_servers()
        has_valid_date = any(
            s.get("date") and s.get("date") != UNKNOWN_DATE for s in server_list
        )
        if not has_valid_date:
            self.log(f"首次读取未获取到续约日期，等待 {SERVER_LIST_RETRY_DELAY} 秒后重试...")
            time.sleep(SERVER_LIST_RETRY_DELAY)
            server_list = self._get_servers()
        return server_list

    def _display_next_renewal_dates(self, server_list: list[dict]) -> None:
        """显示每台服务器的下次续约日期并输出最早日期。"""
        for server in server_list:
            if server["date"] and server["date"] != UNKNOWN_DATE:
                self.log(f"   - 服务器 {server['id']}: 下次可续约日期 {server['date']}")

        earliest_date = _find_earliest_renewal_date(server_list)
        if earliest_date:
            self.log(f"📅 下次续约窗口开启时间: {earliest_date}", LogLevel.INFO)
            if self.config.github_output or GITHUB_OUTPUT:
                self._output_next_schedule(str(earliest_date))

    # ==================== 主入口 ====================

    def run(self) -> int:
        """执行续期任务的主入口。

        Returns:
            EXIT_SUCCESS (0): 续约成功或无需续约
            EXIT_FAILURE (1): 续约失败
            EXIT_SKIPPED (2): 未到续约日期
        """
        config_ok, missing = self.validate_config()
        if not config_ok:
            self.log(f"必要的配置未设置: {', '.join(missing)}", LogLevel.ERROR)
            if self.log_messages:
                self.send_status_email("配置错误")
            return EXIT_FAILURE

        # [Critical #3] 默认失败关闭，只有完整成功路径才更新为成功
        status = "失败"
        exit_code = EXIT_FAILURE
        renewal_succeeded = False
        try:
            self.log("--- 开始 Euserv 自动续期任务 ---")

            self._perform_login()

            all_servers = self._get_servers()
            servers_to_renew = [server for server in all_servers if server["renewable"]]

            if not all_servers:
                self.log(
                    "未检测到任何服务器合同，请检查页面是否正常！", LogLevel.WARNING
                )
                status = "异常"
                exit_code = EXIT_FAILURE
                return EXIT_FAILURE
            elif not servers_to_renew:
                # 智能调度：未到续约日期，跳过执行
                self._log_non_renewable_servers(all_servers)
                self.log("未到续约日期，跳过执行。", LogLevel.INFO)
                status = "跳过"
                exit_code = EXIT_SKIPPED
                return EXIT_SKIPPED
            else:
                renewal_succeeded = self._process_server_renewals(servers_to_renew)
                if not renewal_succeeded:
                    status = "失败"
                    exit_code = EXIT_FAILURE
                self._safe_refresh_session()

            post_check_ok = self._check_post_renewal_status()
            self.log("\n🏁 --- 所有工作完成 ---")
            if renewal_succeeded and post_check_ok:
                status = "成功"
                exit_code = EXIT_SUCCESS
            else:
                status = "失败"
                exit_code = EXIT_FAILURE

        except (LoginError, RenewalError, PinRetrievalError, CaptchaError) as e:
            status = "失败"
            exit_code = EXIT_FAILURE
            self.log(
                f"❗ 脚本执行过程中发生致命错误: {type(e).__name__}: {e}"
            )
        except Exception as e:
            status = "失败"
            exit_code = EXIT_FAILURE
            self.log(
                f"❗ 脚本执行过程中发生未预期错误: {type(e).__name__}: {e}"
            )
        finally:
            self._cleanup()  # 关闭 HTTP Session
            self.send_status_email(status)

        return exit_code


def main() -> None:
    """向后兼容的入口点，使用 RenewalBot 实例。"""
    bot = RenewalBot()
    exit_code = bot.run()
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
