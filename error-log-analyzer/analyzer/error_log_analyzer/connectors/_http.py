"""HTTP plumbing shared by the REST connectors.

* builds an ``httpx.Client`` from a connector config: base URL, timeout (``timeout_seconds``),
  TLS (``verify_tls`` default true, ``ca_bundle``, optional ``client_cert``/``client_key``), proxy
  (``proxy``, ``trust_env``) and authentication;
* enforces read-only use: GET/HEAD always, POST only to paths the connector declares as read-only
  search endpoints (Splunk search export, Elasticsearch ``_search``, ...), nothing else;
* turns transport and HTTP errors into short ``ConnectorError`` messages with every secret scrubbed;
* keeps secrets out of ``httpx`` request logs.
"""

from __future__ import annotations

import json
import logging
import re
import ssl
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx

from error_log_analyzer.connectors._common import collect_secrets, display_url, scrub
from error_log_analyzer.connectors.base import ConnectorError

PRODUCT_NAME = "TCS AI-Driven Application Error Log Analyzer"
USER_AGENT = "tcs-error-log-analyzer/0.1"

# ---------------------------------------------------------------------------
# Keep secrets out of httpx's own INFO logs ("HTTP Request: GET https://...?api_key=...").
# ---------------------------------------------------------------------------

_SECRETS: set[str] = set()
_SECRETS_LOCK = threading.Lock()


class _ScrubFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # pragma: no cover - trivial
        if _SECRETS:
            try:
                msg = record.getMessage()
            except Exception:  # noqa: BLE001
                return True
            with _SECRETS_LOCK:
                cleaned = scrub(msg, _SECRETS)
            if cleaned != msg:
                record.msg, record.args = cleaned, None
        return True


_FILTER = _ScrubFilter()
for _name in ("httpx", "httpx2", "httpcore"):
    _logger = logging.getLogger(_name)
    if not any(isinstance(f, _ScrubFilter) for f in _logger.filters):
        _logger.addFilter(_FILTER)


def register_secrets(secrets: set[str]) -> None:
    with _SECRETS_LOCK:
        _SECRETS.update(s for s in secrets if s)


# ---------------------------------------------------------------------------
# Client construction
# ---------------------------------------------------------------------------


def _resolve_file(value: str) -> str:
    p = Path(value).expanduser()
    if not p.is_absolute():
        from error_log_analyzer.config import PROJECT_ROOT  # local import: config is optional for library users
        if not p.exists() and (PROJECT_ROOT / p).exists():
            p = PROJECT_ROOT / p
    return str(p)


def tls_verify(config: dict[str, Any]) -> ssl.SSLContext | bool:
    """``verify`` argument for httpx from ``verify_tls`` / ``ca_bundle`` / ``client_cert``."""
    verify = config.get("verify_tls", True)
    if isinstance(verify, str):
        verify = verify.strip().lower() not in ("false", "0", "no", "off")
    cert, key = config.get("client_cert"), config.get("client_key")
    ca = config.get("ca_bundle")
    if not cert:
        if not verify:
            return False
        if not ca:
            return True  # httpx default trust store
    try:
        ctx = ssl.create_default_context(cafile=_resolve_file(ca) if ca else None)
        if not ca:
            try:
                import certifi  # httpx's default trust store
                ctx.load_verify_locations(certifi.where())
            except Exception:  # noqa: BLE001 - fall back to the system store
                pass
        if not verify:
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        if cert:
            ctx.load_cert_chain(_resolve_file(cert), _resolve_file(key) if key else None)
    except (OSError, ssl.SSLError) as exc:
        raise ConnectorError(f"TLS setup failed (ca_bundle/client_cert): {type(exc).__name__}") from None
    return ctx


def auth_from_config(config: dict[str, Any], *, api_key_scheme: str | None = None,
                     token_scheme: str = "Bearer") -> tuple[dict[str, str], httpx.Auth | None]:
    """Headers and auth for the usual options: ``api_key`` (ES), ``token`` (bearer), ``username``/``password``."""
    headers: dict[str, str] = {}
    auth: httpx.Auth | None = None
    if api_key_scheme and config.get("api_key"):
        headers["Authorization"] = f"{api_key_scheme} {config['api_key']}"
    elif config.get("token"):
        headers["Authorization"] = f"{token_scheme} {config['token']}"
    elif config.get("username") is not None and config.get("password") is not None and config.get("username") != "":
        auth = httpx.BasicAuth(str(config["username"]), str(config["password"]))
    return headers, auth


def timeout_from_config(config: dict[str, Any], default: float = 30.0) -> httpx.Timeout:
    total = float(config.get("timeout_seconds", default) or default)
    return httpx.Timeout(total, connect=min(10.0, total))


# ---------------------------------------------------------------------------
# Read-only session
# ---------------------------------------------------------------------------

_STATUS_HINTS = {
    400: "the request was rejected",
    401: "check credentials",
    403: "the account is not allowed to read this data (check its roles)",
    404: "not found",
    405: "method not allowed",
    408: "request timed out",
    429: "rate limited, try again later",
}


def _error_detail(resp: httpx.Response) -> str:
    """A short, human-readable reason from a product's error body."""
    try:
        text = resp.text
    except Exception:  # noqa: BLE001
        return ""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    detail = ""
    if isinstance(body, dict):
        msgs = body.get("messages")
        err = body.get("error")
        if isinstance(msgs, list) and msgs:  # Splunk
            detail = "; ".join(str(m.get("text", "")) for m in msgs if isinstance(m, dict))
        elif isinstance(err, dict):  # Elasticsearch / ServiceNow
            rc = err.get("root_cause")
            if isinstance(rc, list) and rc and isinstance(rc[0], dict):
                detail = str(rc[0].get("reason") or rc[0].get("type") or "")
            detail = detail or str(err.get("reason") or err.get("message") or err.get("detail")
                                   or err.get("type") or "")
        elif isinstance(err, str):
            detail = err
        elif body.get("message"):
            detail = str(body["message"])
    elif text and not text.lstrip().startswith("<"):
        detail = text.strip()
    detail = re.sub(r"\s+", " ", detail).strip()
    return detail[:240]


class HttpSession:
    """A small read-only wrapper around ``httpx.Client`` for one connector instance."""

    def __init__(self, config: dict[str, Any], *, product: str, base_url: str,
                 headers: dict[str, str] | None = None, auth: httpx.Auth | None = None,
                 read_only_posts: tuple[str, ...] = (), auth_hint: str = "check credentials",
                 secrets: set[str] | None = None, client: httpx.Client | None = None):
        if not base_url:
            raise ConnectorError(f"{product}: 'url' is required")
        if not re.match(r"^https?://", base_url, re.I):
            raise ConnectorError(f"{product}: url must start with http:// or https://")
        self.product = product
        self.base_url = base_url.rstrip("/")
        self.auth_hint = auth_hint
        self.read_only_posts = tuple(re.compile(p) for p in read_only_posts)
        self.secrets = set(secrets or set()) | collect_secrets(config) | collect_secrets({"h": headers or {}})
        for value in (headers or {}).values():
            parts = str(value).split(None, 1)
            if len(parts) == 2 and parts[0].lower() in ("bearer", "apikey", "basic", "token", "api-token"):
                self.secrets.add(parts[1])
        register_secrets(self.secrets)
        self.timeout = timeout_from_config(config)
        if client is not None:
            self.client = client
        else:
            kwargs: dict[str, Any] = dict(
                base_url=self.base_url, headers={"Accept": "application/json", "User-Agent": USER_AGENT,
                                                 **(headers or {})},
                auth=auth, timeout=self.timeout, verify=tls_verify(config),
                trust_env=bool(config.get("trust_env", True)), follow_redirects=False,
            )
            if config.get("proxy"):
                kwargs["proxy"] = config["proxy"]
            self.client = httpx.Client(**kwargs)

    # -- guards ---------------------------------------------------------------

    def _check(self, method: str, path: str) -> None:
        m = method.upper()
        if m in ("GET", "HEAD"):
            return
        clean = path.split("?", 1)[0]
        if m == "POST" and any(p.fullmatch(clean) for p in self.read_only_posts):
            return
        raise ConnectorError(f"{self.product}: read-only connector refuses {m} {clean}")

    def _fail(self, exc: Exception) -> ConnectorError:
        where = display_url(self.base_url)
        if isinstance(exc, httpx.TimeoutException):
            msg = f"{self.product} timed out after {self.timeout.read or self.timeout.connect:g}s ({where})"
        elif isinstance(exc, httpx.ConnectError):
            reason = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in reason or "certificate verify failed" in reason.lower():
                msg = (f"{self.product} TLS certificate not trusted at {where}: set ca_bundle, "
                       f"or verify_tls: false for a lab instance")
            else:
                msg = f"{self.product} is unreachable at {where}: {reason[:160] or type(exc).__name__}"
        elif isinstance(exc, httpx.HTTPError):
            msg = f"{self.product} request failed: {type(exc).__name__}: {str(exc)[:160]}"
        else:
            msg = f"{self.product} request failed: {type(exc).__name__}"
        return ConnectorError(scrub(msg, self.secrets))

    def raise_for_status(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        code = resp.status_code
        hint = self.auth_hint if code == 401 else _STATUS_HINTS.get(code, "server error" if code >= 500 else "error")
        if code == 404:
            hint = f"not found ({resp.request.url.path})"
        detail = _error_detail(resp)
        msg = f"{self.product} returned {code}: {hint}"
        if detail and code != 401:
            msg += f" ({detail})"
        raise ConnectorError(scrub(msg, self.secrets))

    # -- requests -------------------------------------------------------------

    def request(self, method: str, path: str, *, check: bool = True, **kwargs: Any) -> httpx.Response:
        self._check(method, path)
        try:
            resp = self.client.request(method.upper(), path, **kwargs)
        except httpx.HTTPError as exc:
            raise self._fail(exc) from None
        if check:
            self.raise_for_status(resp)
        return resp

    def get(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", path, **kwargs)

    def get_json(self, path: str, **kwargs: Any) -> Any:
        return self.json(self.get(path, **kwargs))

    def json(self, resp: httpx.Response) -> Any:
        try:
            return resp.json()
        except ValueError:
            raise ConnectorError(f"{self.product} returned a non-JSON response "
                                 f"({resp.headers.get('content-type', 'unknown type')})") from None

    @contextmanager
    def stream(self, method: str, path: str, *, ok_statuses: tuple[int, ...] = (),
               **kwargs: Any) -> Iterator[httpx.Response]:
        """Streamed request; statuses in ``ok_statuses`` are handed back instead of raising."""
        self._check(method, path)
        try:
            with self.client.stream(method.upper(), path, **kwargs) as resp:
                if resp.status_code >= 400 and resp.status_code not in ok_statuses:
                    resp.read()
                    self.raise_for_status(resp)
                yield resp
        except httpx.HTTPError as exc:
            raise self._fail(exc) from None

    def close(self) -> None:
        self.client.close()
