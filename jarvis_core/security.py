"""Autenticação automática por sessão, proteção CSRF e validação estrita (127.0.0.1)."""

from __future__ import annotations

import hmac
import re
import secrets
import urllib.parse
from typing import Any, Mapping, Optional

MAX_JSON_BODY_BYTES = 10 * 1024 * 1024  # 10 MB

_ALLOWED_HOSTS_BASE = {"127.0.0.1", "localhost", "::1", "[::1]"}
_REDACT_PATTERNS = (
    re.compile(r"(AIza[0-9A-Za-z_\-]{20,})"),
    re.compile(r"(sk-or-v1-[0-9A-Za-z_\-]{16,})"),
    re.compile(r"(sk-[0-9A-Za-z_\-]{20,})"),
    re.compile(r"(gsk_[0-9A-Za-z_\-]{20,})"),
)


def redact_secrets(text: str) -> str:
    """Remove chaves de API conhecidas de logs, relatórios e respostas de erro."""
    s = str(text or "")
    for pat in _REDACT_PATTERNS:
        s = pat.sub("[CHAVE_OCULTADA]", s)
    return s


def is_loopback_host(host_header: str, expected_port: int = 0) -> bool:
    """Garante que o cabeçalho Host aponta estritamente para loopback local."""
    raw = str(host_header or "").strip().lower()
    if not raw:
        return True  # clientes HTTP/1.0 internos sem Host
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return False
        hostname = raw[: end + 1]
        rest = raw[end + 1 :]
        port_str = rest[1:] if rest.startswith(":") else ""
    elif ":" in raw:
        hostname, port_str = raw.rsplit(":", 1)
    else:
        hostname, port_str = raw, ""
    if hostname not in _ALLOWED_HOSTS_BASE:
        return False
    if port_str and expected_port > 0:
        try:
            if int(port_str) != int(expected_port):
                return False
        except ValueError:
            return False
    return True


def is_allowed_origin(origin_or_referer: str, expected_port: int) -> bool:
    """Bloqueia requisições cross-origin vindas de abas externas (proteção CSRF)."""
    raw = str(origin_or_referer or "").strip()
    if not raw:
        return True  # chamadas diretas sem Origin (ex: script local com token)
    if raw.lower() == "null":
        return False
    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    port = parsed.port
    if expected_port > 0 and port is not None and int(port) != int(expected_port):
        return False
    return True


class SessionAuthManager:
    """Gera token aleatório por sessão em memória (zero senha manual)."""

    def __init__(self) -> None:
        self._token: str = secrets.token_urlsafe(32)
        self.rejected_count: int = 0
        self.accepted_count: int = 0

    @property
    def token(self) -> str:
        return self._token

    def rotate(self) -> str:
        self._token = secrets.token_urlsafe(32)
        return self._token

    def _extract_token(self, headers: Mapping[str, Any]) -> str:
        direct = str(headers.get("X-Jarvis-Token") or headers.get("x-jarvis-token") or "").strip()
        if direct:
            return direct
        auth = str(headers.get("Authorization") or headers.get("authorization") or "").strip()
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        return ""

    def verify_request(
        self,
        headers: Mapping[str, Any],
        expected_port: int,
        require_token: bool = True,
        require_same_origin: bool = True,
    ) -> tuple[bool, int, str]:
        """Valida Host, Origin/Referer e token efêmero da sessão."""
        host = str(headers.get("Host") or headers.get("host") or "")
        if not is_loopback_host(host, expected_port=expected_port):
            self.rejected_count += 1
            return False, 403, "Host não autorizado."

        if require_same_origin:
            origin = str(headers.get("Origin") or headers.get("origin") or "")
            if origin and not is_allowed_origin(origin, expected_port=expected_port):
                self.rejected_count += 1
                return False, 403, "Origem bloqueada pela proteção CSRF."
            referer = str(headers.get("Referer") or headers.get("referer") or "")
            if referer and not is_allowed_origin(referer, expected_port=expected_port):
                self.rejected_count += 1
                return False, 403, "Referência bloqueada pela proteção CSRF."

        if require_token:
            provided = self._extract_token(headers)
            if not provided or not hmac.compare_digest(provided.encode("utf-8"), self._token.encode("utf-8")):
                self.rejected_count += 1
                return False, 401, "Token de sessão ausente ou inválido."

        self.accepted_count += 1
        return True, 200, "ok"

    def inject_html_token(self, html: str) -> str:
        """Injeta o token efêmero na meta tag do HTML servido pelo próprio agente."""
        meta = f'<meta name="jarvis-session-token" content="{self._token}">'
        meta_pat = r'<meta\s+name="jarvis-session-token"\s+content="[^"]*">'
        if re.search(meta_pat, html):
            return re.sub(meta_pat, meta, html, count=1)
        if "</head>" in html:
            return html.replace("</head>", f"  {meta}\n</head>", 1)
        return meta + "\n" + html

    def status_snapshot(self) -> dict[str, Any]:
        """Retorna métricas de segurança sem expor o valor do token."""
        return {
            "enabled": True,
            "mode": "ephemeral_session_token_csrf",
            "tokenLengthChars": len(self._token),
            "acceptedRequests": self.accepted_count,
            "rejectedRequests": self.rejected_count,
        }


def validate_content_length(raw_header: Optional[str], max_bytes: int = MAX_JSON_BODY_BYTES) -> tuple[bool, int, str]:
    if raw_header is None or str(raw_header).strip() == "":
        return True, 0, ""
    try:
        length = int(str(raw_header).strip())
    except ValueError:
        return False, 400, "Cabeçalho Content-Length inválido."
    if length < 0:
        return False, 400, "Content-Length negativo."
    if length > max_bytes:
        return False, 413, f"Corpo da requisição excede o limite de {max_bytes} bytes."
    return True, length, ""


def sanitize_text_field(value: Any, max_len: int = 2000, allow_empty: bool = False) -> tuple[bool, str, str]:
    if value is None:
        s = ""
    elif not isinstance(value, (str, int, float, bool)):
        return False, "", "Tipo de campo inválido."
    else:
        s = str(value)
    # Remove caracteres de controle perigosos preservando quebras de linha e tabulação
    s = "".join(ch for ch in s if ch in ("\n", "\r", "\t") or ord(ch) >= 32).strip()
    if len(s) > max_len:
        s = s[:max_len]
    if not s and not allow_empty:
        return False, "", "Campo obrigatório vazio."
    return True, s, ""


def security_headers() -> dict[str, str]:
    """Cabeçalhos defensivos aplicados à UI e API local em 127.0.0.1."""
    return {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
        "Permissions-Policy": "camera=(), geolocation=()",
        "Content-Security-Policy": (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'"
        ),
    }
