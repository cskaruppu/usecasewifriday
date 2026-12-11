"""Integrations an admin adds, tests and removes at runtime from the UI (no restart).

* ``catalog()`` describes every connector, knowledge provider and hand-off target the UI can add, with the
  form fields derived from the config keys each connector really reads.
* ``test_integration()`` builds a throwaway connector or provider and runs ``test_connection()``.
* ``save_integration()`` / ``delete_integration()`` change the running engine (sources start being polled,
  knowledge is reloaded, hand-off targets switch over) and persist the entry to
  ``settings.integrations_file`` (default ``state/integrations.yaml``), which ``config.load_settings``
  merges at the next start.

Secrets never reach that file, a log line or an API response. A secret typed into the form is put in this
process's environment as ``ELA_<NAME>_<FIELD>`` for this run only, and the file stores ``${ELA_<NAME>_<FIELD>}``;
the response says which variables to keep with ``setx`` (the value itself is never echoed back). A
``${VAR}`` reference is stored as it is.
"""

from __future__ import annotations

import copy
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

import yaml

from error_log_analyzer.config import Settings, expand_env
from error_log_analyzer.connectors._common import MASK, collect_secrets, scrub
from error_log_analyzer.connectors._http import register_secrets
from error_log_analyzer.connectors.base import SECRET_HINTS
from error_log_analyzer.models import ConnectionStatus

log = logging.getLogger(__name__)

KINDS = ("source", "knowledge", "handoff")
_SECTION = {"source": "sources", "knowledge": "knowledge"}
#: hand-off catalog type -> key under ``settings.handoff``
HANDOFF_TARGETS = {"servicenow_ticket": "servicenow", "teams": "teams"}
#: other names accepted for a type (catalog type, connector type)
TYPE_ALIASES = {"generic_http": "http"}
_SPEC_ALIASES = {"opensearch": "elasticsearch"}

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
#: a whole-value environment reference that carries no literal default: ${VAR} or ${VAR:-}
_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-)?\}$")
_ANY_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-[^}]*)?\}")
_URL_PASSWORD_RE = re.compile(r"[a-z][a-z0-9+.-]*://[^/@\s:]*:[^/@\s]+@", re.I)
_EXTRA_SECRET_KEYS = {"webhook_url"}

FILE_HEADER = (
    "# Integrations added from the Integrations page of the TCS AI-Driven Application Error Log Analyzer.\n"
    "# Same shape as the main config; entries here replace config entries with the same name at start-up.\n"
    "# No secrets in this file: only ${VAR} references. Set the variables before you start the analyzer.\n"
)

_LOCK = threading.RLock()
_ENV_SET: set[str] = set()  # ELA_* variables this process set from the form


class IntegrationError(Exception):
    """A request the API answers with ``status`` (400 bad input, 404 unknown, 409 conflict)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Catalog
# ---------------------------------------------------------------------------


def _f(key: str, label: str, type_: str = "text", *, required: bool = False, default: Any = None,
       secret: bool = False, help: str = "", options: list[str] | None = None, fmt: str | None = None) -> dict[str, Any]:
    field: dict[str, Any] = {"key": key, "label": label, "type": type_, "required": required, "default": default,
                             "secret": secret, "help": help}
    if options is not None:
        field["options"] = options
    if fmt:
        field["format"] = fmt  # "json": a text area whose value is a JSON object
    return field


_LEVELS = ["TRACE", "DEBUG", "INFO", "WARN", "ERROR", "FATAL"]


def _source_common() -> list[dict[str, Any]]:
    return [
        _f("levels", "Levels to poll", "list", default=["WARN", "ERROR", "FATAL"], options=_LEVELS,
           help="Only these levels are fetched on each poll. Leave empty for all levels."),
        _f("services", "Services", "list", default=[], help="Only these services. Leave empty for all."),
        _f("env", "Environment label", help="Stamped on events that name no environment, e.g. prod."),
        _f("client", "Client (tenant)", help="Default client for this source's events when an event names none."),
        _f("cloud", "Cloud", help="Default cloud for this source's events, e.g. Azure, AWS, GCP or on-prem."),
        _f("max_rows", "Max rows per query", "number", default=5000, help="Hard cap on events per query or poll."),
        _f("max_window_hours", "Max window (hours)", "number", default=24,
           help="Hard cap on the time window of one query."),
    ]


def _http_common() -> list[dict[str, Any]]:
    return [
        _f("timeout_seconds", "Timeout (seconds)", "number", default=30),
        _f("verify_tls", "Verify TLS certificate", "bool", default=True,
           help="Keep on outside a lab. For a private certificate authority set the CA bundle instead."),
        _f("ca_bundle", "CA bundle (PEM file path)", help="PEM file of a private certificate authority."),
        _f("proxy", "Proxy URL", help="Explicit proxy. By default HTTPS_PROXY and NO_PROXY are honoured."),
    ]


def _basic_auth(user_help: str = "Basic authentication instead of a token.") -> list[dict[str, Any]]:
    return [
        _f("username", "Username", help=user_help),
        _f("password", "Password", "password", secret=True),
    ]


def _servicenow_connection(read_only: bool = True) -> list[dict[str, Any]]:
    role = ("an integration user with read-only roles" if read_only
            else "an integration user that may create incidents (itil)")
    return [
        _f("instance", "Instance", required=True,
           help="dev316857, dev316857.service-now.com or https://dev316857.service-now.com"),
        _f("username", "Username", help=f"Basic authentication: {role}."),
        _f("password", "Password", "password", secret=True),
        _f("token", "OAuth token", "password", secret=True, help="Bearer token instead of username and password."),
    ]


def catalog() -> list[dict[str, Any]]:
    """Every type the Integrations page can add, with its form fields."""
    pdi = "docs/servicenow-pdi.md"
    cp = "docs/connecting-platforms.md"
    return [
        {"type": "splunk", "kind": "source", "title": "Splunk",
         "description": "Splunk Enterprise or Splunk Cloud: SPL through the REST search export endpoint on the "
                        "management port (read-only).",
         "fields": [
             _f("url", "Management URL", required=True,
                help="https://splunk.example.com:8089 (the management port, not Splunk Web)."),
             _f("token", "Authentication token", "password", secret=True,
                help="Token of a role with the search capability on these indexes only."),
             *_basic_auth(),
             _f("index", "Indexes", "list", default=[], help="One or more indexes, e.g. app_logs."),
             _f("sourcetypes", "Sourcetypes", "list", default=[], help="Optional sourcetype filter."),
             _f("service_field", "Service field", default="service",
                help="Field that holds the application name (source or sourcetype if there is none)."),
             _f("level_field", "Level field", help="Optional: filter levels on this field instead of words."),
             _f("allow_native", "Allow native SPL in Ask the logs", "bool", default=True,
                help="Write commands, macros and custom time ranges are always refused."),
             _f("web_url", "Splunk Web URL", help="e.g. https://splunk.example.com:8000, for 'Open in Splunk' links."),
             *_source_common(), *_http_common()],
         "docs": f"{cp}#splunk-enterprise-or-splunk-cloud"},
        {"type": "elasticsearch", "kind": "source", "title": "Elasticsearch / ELK / OpenSearch",
         "description": "Elasticsearch, Elastic Cloud or OpenSearch: a bool query to POST /<index>/_search "
                        "(read-only). Field names default to the Elastic Common Schema.",
         "fields": [
             _f("url", "Elasticsearch URL", required=True,
                help="https://elastic.example.com:9200 (the Elasticsearch endpoint, not Kibana)."),
             _f("index", "Index pattern", default="logs-*", help="Index, alias, data stream or pattern."),
             _f("api_key", "API key", "password", secret=True,
                help="Encoded API key with read and view_index_metadata on the log indices only."),
             *_basic_auth("Basic authentication instead of an API key (usual for OpenSearch)."),
             _f("token", "Bearer token", "password", secret=True),
             _f("timestamp_field", "Timestamp field", default="@timestamp"),
             _f("level_field", "Level field", default="log.level"),
             _f("service_field", "Service field", default="service.name"),
             _f("message_field", "Message field", default="message"),
             _f("trace_field", "Trace id field", default="trace.id"),
             _f("allow_native", "Allow native queries in Ask the logs", "bool", default=True,
                help="JSON query objects; scripts are refused."),
             _f("web_url", "Kibana URL", help="e.g. https://kibana.example.com, for 'Open in Kibana' links."),
             *_source_common(), *_http_common()],
         "docs": f"{cp}#elasticsearch-elastic-cloud-and-opensearch-elk"},
        {"type": "loki", "kind": "source", "title": "Grafana Loki",
         "description": "Grafana Loki or Grafana Cloud Logs: LogQL through GET /loki/api/v1/query_range.",
         "fields": [
             _f("url", "Loki URL", required=True, help="https://loki.example.com or http://loki:3100"),
             *_basic_auth("Basic authentication (Grafana Cloud: the Loki instance id)."),
             _f("token", "Bearer token", "password", secret=True),
             _f("tenant", "Tenant (X-Scope-OrgID)", help="For multi-tenant Loki."),
             _f("service_label", "Service label", default="service_name",
                help="Stream label that holds the application name."),
             _f("selector", "Stream selector", help='Optional base selector, e.g. {env="prod"}'),
             _f("page_size", "Page size", "number", default=5000, help="Entries per request."),
             _f("allow_native", "Allow native LogQL in Ask the logs", "bool", default=True),
             _f("web_url", "Grafana URL", help="e.g. https://grafana.example.com, for 'Open in Grafana' links."),
             *_source_common(), *_http_common()],
         "docs": f"{cp}#grafana-loki-and-grafana-cloud"},
        {"type": "servicenow", "kind": "source", "title": "ServiceNow Event Management (events)",
         "description": "ServiceNow Event Management events (em_event, or em_alert) as log events. Table API GET "
                        "only.",
         "fields": [
             *_servicenow_connection(),
             _f("table", "Table", "select", default="em_event", options=["em_event", "em_alert"]),
             _f("time_field", "Time field", help="Default: time_of_event (em_event) or initial_remote_time "
                                                 "(em_alert)."),
             _f("timezone", "Time zone of the user's profile", default="UTC",
                help="The Table API returns dates in this time zone, e.g. UTC or Europe/London."),
             _f("date_format", "Date format", help='Only if the profile uses a custom format, e.g. "%d-%m-%Y %H:%M:%S".'),
             _f("page_size", "Page size", "number", default=500),
             _f("allow_native", "Allow encoded queries in Ask the logs", "bool", default=True),
             *_source_common(), *_http_common()],
         "docs": pdi},
        {"type": "http", "kind": "source", "title": "Generic HTTP / REST API",
         "description": "Any JSON log-search API without a dedicated connector (Datadog, Dynatrace, New Relic, "
                        "Sumo Logic, an internal API). GET, or POST to the search endpoint only.",
         "fields": [
             _f("url", "Search URL", required=True, help="Absolute URL of the search endpoint."),
             _f("method", "Method", "select", default="GET", options=["GET", "POST"]),
             _f("token", "Bearer token", "password", secret=True),
             *_basic_auth(),
             _f("auth.type", "Auth type", "select", options=["", "bearer", "basic", "header"],
                help="Only for an API key in a custom header: choose header and fill the two fields below."),
             _f("auth.header_name", "API key header", help="e.g. DD-API-KEY"),
             _f("auth.token", "API key", "password", secret=True),
             _f("headers", "Extra headers", fmt="json",
                help='JSON object. Values of headers whose name contains key, token, secret or authorization '
                     'are stored as secrets, e.g. {"DD-APPLICATION-KEY": "${DD_APP_KEY}"}'),
             _f("params", "Query parameters", fmt="json",
                help='JSON object; placeholders such as {start_iso}, {end_ms}, {max_rows}, {query}.'),
             _f("body", "Request body (POST)", fmt="json", help="JSON body with the same placeholders."),
             _f("results_path", "Results path", help="Dot path to the list of results, e.g. data"),
             _f("field_map", "Field map", fmt="json",
                help='JSON object, e.g. {"timestamp": "attributes.timestamp", "message": "attributes.message"}'),
             _f("line_field", "Raw line field", help="Parse this field as a raw log line instead."),
             _f("next_page_path", "Next page path", help="Dot path to the next cursor or URL."),
             _f("page_param", "Page parameter", help="Where the cursor goes (body dot path or query parameter)."),
             _f("max_pages", "Max pages", "number", default=10),
             _f("default_query", "Default query", help="The {query} placeholder when no native query is given."),
             _f("query_parts", "Query parts", fmt="json", help="Optional: build {query} from the filters."),
             _f("test_url", "Test URL", help="Optional GET on the same host used by Test instead of a search."),
             _f("product", "Product name", help="Shown in messages, e.g. Datadog."),
             _f("service", "Default service", help="Service for results that name none."),
             *_source_common(), *_http_common()],
         "docs": f"{cp}#datadog-dynatrace-new-relic-sumo-logic-graylog-and-other-http-apis"},
        {"type": "file", "kind": "source", "title": "Log files and folders",
         "description": "Tails files, folders, globs and .gz files on the analyzer's machine or a share.",
         "fields": [
             _f("path", "Path", required=True,
                help="A file, a glob (C:/logs/**/*.log) or a folder (*.log, *.txt, *.json, *.jsonl, *.gz)."),
             _f("format", "Format", "select", default="auto",
                options=["auto", "json", "logfmt", "syslog", "text", "plain"]),
             _f("service", "Default service", help="For lines that name none (default: from the file name)."),
             _f("from_start", "Read whole file on the first poll", "bool", default=False),
             _f("recursive", "Include sub-folders", "bool", default=False),
             _f("encoding", "Encoding", default="utf-8", help="utf-8, latin-1 or cp1252."),
             _f("idle_flush_seconds", "Stack-trace wait (seconds)", "number", default=2),
             *_source_common()],
         "docs": f"{cp}#log-files-and-folders"},
        {"type": "servicenow", "kind": "knowledge", "title": "ServiceNow knowledge, incidents, CMDB and changes",
         "description": "Knowledge articles (kb_knowledge), resolved incidents, CMDB applications and implemented "
                        "changes, read with Table API GET only. They feed citations, similar incidents, owners "
                        "and the release guard.",
         "fields": [
             *_servicenow_connection(),
             _f("serves", "Read", "list", default=["kb", "incidents", "cmdb", "changes"],
                options=["kb", "incidents", "cmdb", "changes"]),
             _f("timezone", "Time zone of the user's profile", default="UTC"),
             _f("date_format", "Date format", help="Only if the profile uses a custom format."),
             _f("page_size", "Page size", "number", default=500),
             _f("max_records", "Max records per table", "number", default=2000),
             _f("kb_query", "Extra KB query", help="Encoded query, e.g. kb_knowledge_base.title=IT"),
             _f("incident_query", "Extra incident query", help="Encoded query added to resolved incidents."),
             _f("incident_days", "Incidents resolved in the last (days)", "number", default=365),
             _f("cmdb_table", "CMDB table", default="cmdb_ci_appl"),
             _f("cmdb_query", "Extra CMDB query"),
             _f("cmdb_relations", "Read 'Depends on' relations", "bool", default=False),
             _f("change_query", "Extra change query"),
             _f("category_map", "Category map", fmt="json",
                help='JSON object: ServiceNow category -> analyzer category, e.g. {"database": "Database"}'),
             _f("version_regex", "Version pattern", help="Regex that finds versions in change descriptions."),
             *_http_common()],
         "docs": pdi},
        {"type": "local", "kind": "knowledge", "title": "Local knowledge files",
         "description": "KB articles (Markdown), past incidents (JSON), the application catalogue (YAML) and "
                        "deployments (JSON) kept with the analyzer.",
         "fields": [
             _f("kb_dir", "KB folder", help="Folder of Markdown articles, e.g. data/kb"),
             _f("incidents_file", "Incidents file", help="JSON list, e.g. data/incidents.json"),
             _f("apps_file", "Applications file", help="YAML, e.g. data/apps.yaml"),
             _f("deployments_file", "Deployments file", help="JSON list")],
         "docs": f"{cp}#connect-in-six-steps"},
        {"type": "servicenow_ticket", "kind": "handoff", "title": "ServiceNow incident (hand-off)",
         "description": "Creates an incident with the diagnosis when a person presses 'Create ticket'. It never "
                        "updates or closes tickets and never runs any resolution step.",
         "fields": [
             *_servicenow_connection(read_only=False),
             _f("table", "Ticket table", default="incident"),
             _f("assignment_group", "Default assignment group", help="Group name, e.g. Service Desk."),
             _f("assignment_group_map", "Assignment group per owner team", fmt="json",
                help='JSON object: owner team (from the CMDB) -> group, e.g. {"Payments Platform": "Payments SRE"}'),
             _f("caller_id", "Caller", help="User name or sys_id recorded as the caller."),
             _f("set_cmdb_ci", "Set the configuration item to the service", "bool", default=True),
             _f("priority_map", "Priority map", fmt="json",
                help='Optional JSON: {"P4": {"impact": 2, "urgency": 3}}. Default P1 1/1, P2 1/2, P3 2/2, P4 3/3.'),
             *_http_common()],
         "docs": pdi},
        {"type": "teams", "kind": "handoff", "title": "Microsoft Teams (hand-off)",
         "description": "Posts the diagnosis as an Adaptive Card to a channel when a person presses 'Post to "
                        "Teams'. Use a Teams Workflows 'post to a channel when a webhook request is received' URL.",
         "fields": [
             _f("webhook_url", "Webhook URL", "password", required=True, secret=True,
                help="The URL Teams gave you. Anyone with it can post to the channel, so it is kept as a secret."),
             _f("timeout_seconds", "Timeout (seconds)", "number", default=30),
             _f("proxy", "Proxy URL")],
         "docs": f"{cp}#hand-off-to-servicenow-and-teams"},
    ]


def catalog_entry(kind: str, type_: str) -> dict[str, Any] | None:
    t = _SPEC_ALIASES.get(TYPE_ALIASES.get(type_, type_), TYPE_ALIASES.get(type_, type_))
    return next((c for c in catalog() if c["kind"] == kind and c["type"] == t), None)


def resolve_kind_type(kind: str, type_: str) -> tuple[str, str, dict[str, Any]]:
    """(kind, connector type, catalog entry) or IntegrationError."""
    kind = (kind or "").strip().lower()
    type_ = (type_ or "").strip().lower()
    if kind not in KINDS:
        raise IntegrationError(400, f"kind must be one of {', '.join(KINDS)}")
    spec = catalog_entry(kind, type_)
    if spec is None:
        known = sorted(c["type"] for c in catalog() if c["kind"] == kind)
        raise IntegrationError(400, f"Unknown {kind} type {type_!r}. The Integrations page can add: "
                                    f"{', '.join(known)}. Other types go in the config file.")
    return kind, TYPE_ALIASES.get(type_, type_), spec


def handoff_type(target: str) -> str:
    return next((t for t, k in HANDOFF_TARGETS.items() if k == target), target)


# ---------------------------------------------------------------------------
# Form values -> config
# ---------------------------------------------------------------------------


def _get(obj: Any, path: tuple[str, ...]) -> Any:
    for part in path:
        if not isinstance(obj, dict):
            return None
        obj = obj.get(part)
    return obj


def _set(obj: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    for part in path[:-1]:
        nxt = obj.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            obj[part] = nxt
        obj = nxt
    obj[path[-1]] = value


def _coerce(field: dict[str, Any] | None, value: Any) -> Any:
    """A form value as the config value the connector expects; None means 'use the default'."""
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            return None
    if value is None:
        return None
    if field is None:
        return value
    label, kind = field["label"], field["type"]
    if field.get("format") == "json":
        if isinstance(value, str):
            import json

            try:
                value = json.loads(value)
            except ValueError:
                raise IntegrationError(400, f"{label} must be a JSON object") from None
        if not isinstance(value, (dict, list)):
            raise IntegrationError(400, f"{label} must be a JSON object")
        return value or None
    if kind == "number":
        try:
            num = float(value)
        except (TypeError, ValueError):
            raise IntegrationError(400, f"{label} must be a number") from None
        return int(num) if num.is_integer() else num
    if kind == "bool":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
        raise IntegrationError(400, f"{label} must be true or false")
    if kind == "list":
        items = value if isinstance(value, list) else re.split(r"[,\n]", str(value))
        out = [str(v).strip() for v in items if str(v).strip()]
        return out or None
    if kind == "select":
        text = str(value)
        if field.get("options") and text not in field["options"]:
            raise IntegrationError(400, f"{label} must be one of {', '.join(o for o in field['options'] if o)}")
        return text
    return value if isinstance(value, (dict, list)) else str(value)


def normalize_config(spec: dict[str, Any], config: dict[str, Any] | None) -> dict[str, Any]:
    """Form values -> a config dict: types coerced, empty values dropped, ``a.b`` keys nested."""
    fields = {f["key"]: f for f in spec["fields"]}
    out: dict[str, Any] = {}
    for key, value in (config or {}).items():
        key = str(key)
        if key in ("name", "type", "kind", "enabled"):
            continue
        if isinstance(value, dict) and key not in fields:  # already nested, e.g. auth: {...}
            for sub, v in value.items():
                full = f"{key}.{sub}"
                coerced = _coerce(fields.get(full), v)
                if coerced is not None:
                    _set(out, (key, str(sub)), coerced)
            continue
        coerced = _coerce(fields.get(key), value)
        if coerced is not None:
            _set(out, tuple(key.split(".")) if key in fields else (key,), coerced)
    auth = out.get("auth")
    if isinstance(auth, dict) and not auth.get("type"):
        out.pop("auth")  # no custom auth block: the top-level token / username / password apply
    return out


def _secret_key(key: str) -> bool:
    k = key.lower()
    return k in _EXTRA_SECRET_KEYS or any(h in k for h in SECRET_HINTS)


def secret_paths(spec: dict[str, Any] | None, cfg: dict[str, Any]) -> list[tuple[str, ...]]:
    """Paths of the secret values in ``cfg``: catalog fields marked secret, plus secret-looking keys."""
    declared = {tuple(f["key"].split(".")): bool(f["secret"]) for f in (spec or {}).get("fields", [])}
    out: list[tuple[str, ...]] = []

    def walk(node: Any, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, path + (str(k),))
        elif isinstance(node, str) and node and path:
            if declared.get(path, path not in declared and _secret_key(path[-1])):
                out.append(path)

    walk(cfg, ())
    return out


def _ident(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", text).upper()


def env_var_name(kind: str, name: str, path: tuple[str, ...]) -> str:
    owner = f"HANDOFF_{name}" if kind == "handoff" else name
    return f"ELA_{_ident(owner)}_{_ident('_'.join(path))}"


def powershell_hint(var: str) -> str:
    return f'setx {var} "<value you entered>"'


def is_reference(value: Any) -> bool:
    return isinstance(value, str) and bool(_REF_RE.match(value.strip()))


def store_secret(var: str, value: str) -> str:
    """Put a literal secret in this process's environment and return the reference to store."""
    os.environ[var] = value
    _ENV_SET.add(var)
    register_secrets({value})
    return "${" + var + "}"


def _process_secrets(kind: str, name: str, spec: dict[str, Any], cfg: dict[str, Any],
                     existing_raw: dict[str, Any] | None, existing_runtime: dict[str, Any] | None
                     ) -> tuple[dict[str, Any], list[dict[str, str]], list[str]]:
    """Replace every secret in ``cfg`` with a ``${VAR}`` reference. Returns (stored, secrets_to_persist, warnings)."""
    stored = copy.deepcopy(cfg)
    persist: list[dict[str, str]] = []
    warnings: list[str] = []
    for path in secret_paths(spec, cfg):
        value = str(_get(cfg, path)).strip()
        field = ".".join(path)
        if set(value) == {"*"}:  # the masked value the API showed: keep what is stored
            raw = _get(existing_raw or {}, path)
            if is_reference(raw):
                _set(stored, path, str(raw).strip())
                continue
            current = _get(existing_runtime or {}, path)
            if not current:
                raise IntegrationError(400, f"{field}: no stored value to keep; enter the secret again")
            value = str(current)
        if is_reference(value):
            var = _REF_RE.match(value).group(1)  # type: ignore[union-attr]
            if not os.environ.get(var):
                warnings.append(f"{var} is not set in the analyzer's environment, so {field} is empty for now. "
                                f"Set it (setx {var} ...) and restart, or enter the value instead.")
            _set(stored, path, value)
            continue
        if "${" in value:
            raise IntegrationError(400, f"{field}: use a plain ${{VAR}} reference (no default value) or the secret "
                                        "itself")
        var = env_var_name(kind, name, path)
        _set(stored, path, store_secret(var, value))
        persist.append({"env": var, "field": field, "powershell": powershell_hint(var)})
    return stored, persist, warnings


def _check_no_literal_secrets(spec: dict[str, Any] | None, stored: dict[str, Any]) -> None:
    """Refuse anything that would put a secret in the file (a bug elsewhere, or a password in a URL)."""
    for path in secret_paths(spec, stored):
        if not is_reference(_get(stored, path)):
            raise IntegrationError(500, f"refusing to write a literal secret for {'.'.join(path)}")

    def walk(node: Any, path: tuple[str, ...]) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                walk(v, path + (str(k),))
        elif isinstance(node, list):
            for v in node:
                walk(v, path)
        elif isinstance(node, str) and _URL_PASSWORD_RE.search(node):
            raise IntegrationError(400, f"{'.'.join(path)}: do not put a password in a URL; use the username and "
                                        "password fields")

    walk(stored, ())


def _check_required(spec: dict[str, Any], stored: dict[str, Any]) -> None:
    for f in spec["fields"]:
        if f["required"] and _get(stored, tuple(f["key"].split("."))) in (None, "", []):
            raise IntegrationError(400, f"{f['label']} is required")


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def integrations_path(settings: Settings) -> Path:
    return settings.path(settings.integrations_file)


def read_file(settings: Settings) -> dict[str, Any]:
    """The integrations file as written (``${VAR}`` references, not expanded)."""
    path = integrations_path(settings)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise IntegrationError(500, f"{path.name} cannot be read ({type(exc).__name__}); fix or remove it") from None
    return data if isinstance(data, dict) else {}


def write_file(settings: Settings, data: dict[str, Any]) -> Path:
    for key, section in _SECTION.items():
        for entry in data.get(section) or []:
            _check_no_literal_secrets(catalog_entry(key, str(entry.get("type", ""))), entry)
    for target, cfg in (data.get("handoff") or {}).items():
        _check_no_literal_secrets(catalog_entry("handoff", handoff_type(target)), cfg)
    for llm in [data.get("llm") or {}, *(data.get("llm_fallbacks") or [])]:
        if isinstance(llm, dict) and llm.get("api_key") and not is_reference(llm["api_key"]):
            raise IntegrationError(500, "refusing to write a literal LLM API key")
    # an empty llm_fallbacks list is kept: it replaces the config's fallback tiers at start-up
    clean = {k: v for k, v in data.items() if v not in (None, [], {}) or k == "llm_fallbacks"}
    path = integrations_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(FILE_HEADER + yaml.safe_dump(clean, sort_keys=False, allow_unicode=True, width=120),
                   encoding="utf-8")
    os.replace(tmp, path)
    return path


_RAW_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}


def read_main_config(settings: Settings) -> dict[str, Any]:
    """The main YAML config as written (to show ``${VAR}`` references and restore overridden entries)."""
    if not settings.config_path:
        return {}
    path = Path(settings.config_path)
    try:
        mtime = path.stat().st_mtime
        cached = _RAW_CACHE.get(str(path))
        if cached and cached[0] == mtime:
            return cached[1]
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    data = data if isinstance(data, dict) else {}
    _RAW_CACHE[str(path)] = (mtime, data)
    return data


def _entry_name(entry: dict[str, Any]) -> str:
    return str(entry.get("name") or entry.get("type") or "")


def _find(data: dict[str, Any], kind: str, name: str) -> dict[str, Any] | None:
    if kind == "handoff":
        cfg = (data.get("handoff") or {}).get(name)
        return cfg if isinstance(cfg, dict) else None
    return next((e for e in data.get(_SECTION[kind]) or [] if isinstance(e, dict) and _entry_name(e) == name), None)


def _runtime_entry(settings: Settings, kind: str, name: str) -> dict[str, Any] | None:
    if kind == "handoff":
        cfg = settings.handoff.get(name)
        return cfg if isinstance(cfg, dict) else None
    return next((e for e in getattr(settings, _SECTION[kind]) if _entry_name(e) == name), None)


# ---------------------------------------------------------------------------
# Redacted views
# ---------------------------------------------------------------------------


def redact(spec: dict[str, Any] | None, runtime: dict[str, Any], raw: dict[str, Any] | None) -> dict[str, Any]:
    """``runtime`` with secrets replaced by their ``${VAR}`` reference (from ``raw``) or by the mask."""
    secret_set = {p for p in secret_paths(spec, runtime)}
    known = collect_secrets(runtime) | {str(_get(runtime, p)) for p in secret_set}

    def walk(node: Any, path: tuple[str, ...]) -> Any:
        if isinstance(node, dict):
            return {k: walk(v, path + (str(k),)) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v, path) for v in node]
        if isinstance(node, str):
            if path in secret_set or (path and _secret_key(path[-1]) and node):
                ref = _get(raw or {}, path)
                return str(ref).strip() if is_reference(ref) else MASK
            return scrub(node, known) if known else node
        return copy.deepcopy(node)

    out = walk(runtime, ())
    # a secret field whose variable is unset is empty at runtime: still show its reference
    for path in secret_paths(spec, raw or {}):
        ref = _get(raw or {}, path)
        if is_reference(ref) and _get(out, path) in (None, ""):
            _set(out, path, str(ref).strip())
    return out


def unset_variables(raw: dict[str, Any] | None) -> list[str]:
    names: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)
        elif isinstance(node, str):
            for m in _ANY_REF_RE.finditer(node):
                if not os.environ.get(m.group(1)) and m.group(1) not in names:
                    names.append(m.group(1))

    walk(raw or {})
    return names


def _describe(engine: Any, kind: str, name: str, runtime: dict[str, Any], file_raw: dict[str, Any] | None,
              config_raw: dict[str, Any] | None) -> dict[str, Any]:
    type_ = handoff_type(name) if kind == "handoff" else str(runtime.get("type") or name)
    spec = catalog_entry(kind, type_)
    raw = file_raw if file_raw is not None else config_raw
    body = {k: v for k, v in runtime.items() if k not in ("name", "type", "enabled")}
    raw_body = {k: v for k, v in (raw or {}).items() if k not in ("name", "type", "enabled")}
    status: dict[str, Any] = {}
    if kind == "source":
        src = engine.sources.get(name)
        err = engine.source_errors.get(name) if hasattr(engine, "source_errors") else None
        if src is not None:
            d = src.describe()
            status = {"last_error": d.get("last_error") or err, "last_warning": d.get("last_warning"),
                      "last_poll": d.get("last_poll"), "events_read": d.get("events_read")}
        else:
            status = {"last_error": err}
    elif kind == "knowledge":
        prov = next((p for p in engine.providers if p.name == name), None)
        status = {"last_error": prov.last_error if prov else None, "loaded": prov is not None,
                  "serves": sorted(getattr(prov, "serves", set()) or []) if prov else []}
    else:
        from error_log_analyzer.ops.handoff import is_configured

        status = {"configured": is_configured(name, runtime)}
    return {
        "kind": kind, "type": type_, "name": name, "title": spec["title"] if spec else type_,
        "enabled": bool(runtime.get("enabled", True)),
        "origin": "ui" if file_raw is not None else "config",
        "added_in_ui": file_raw is not None,
        "overrides_config": file_raw is not None and config_raw is not None,
        "config": redact(spec, body, raw_body),
        "unset_env": unset_variables(raw_body),
        "status": status,
    }


def list_integrations(engine: Any) -> list[dict[str, Any]]:
    settings: Settings = engine.settings
    file_data = read_file(settings)
    main = read_main_config(settings)
    out = []
    for kind, section in _SECTION.items():
        for entry in getattr(settings, section):
            name = _entry_name(entry)
            out.append(_describe(engine, kind, name, entry, _find(file_data, kind, name), _find(main, kind, name)))
    for target, cfg in settings.handoff.items():
        if isinstance(cfg, dict):
            out.append(_describe(engine, "handoff", target, cfg, _find(file_data, "handoff", target),
                                 _find(main, "handoff", target)))
    return out


# ---------------------------------------------------------------------------
# Test, save, delete
# ---------------------------------------------------------------------------


def _build(kind: str, entry: dict[str, Any]) -> Any:
    if kind == "source":
        from error_log_analyzer.connectors.registry import build_source

        return build_source(entry)
    from error_log_analyzer.knowledge.registry import build_provider

    return build_provider(entry)


def _close(obj: Any) -> None:
    try:
        close = getattr(obj, "close", None)
        if close:
            close()
    except Exception:  # noqa: BLE001 - closing a client must never fail a request
        pass


def test_integration(engine: Any, kind: str, type_: str, config: dict[str, Any],
                     name: str | None = None) -> ConnectionStatus:
    """Build a throwaway connector, provider or hand-off client and test it. Nothing is saved."""
    kind, type_, spec = resolve_kind_type(kind, type_)
    cfg = normalize_config(spec, config)
    existing_name = HANDOFF_TARGETS[type_] if kind == "handoff" else name
    existing = _runtime_entry(engine.settings, kind, existing_name) if existing_name else None
    for path in secret_paths(spec, cfg):
        if set(str(_get(cfg, path))) == {"*"}:
            current = _get(existing or {}, path)
            if not current:
                return ConnectionStatus(ok=False, detail=f"{'.'.join(path)}: enter the secret to test it")
            _set(cfg, path, current)
    runtime = expand_env(cfg)
    secrets = collect_secrets(runtime) | {str(_get(runtime, p)) for p in secret_paths(spec, runtime)}
    register_secrets(secrets)
    try:
        _check_required(spec, runtime)
    except IntegrationError as exc:
        return ConnectionStatus(ok=False, detail=str(exc))
    try:
        if kind == "handoff":
            from error_log_analyzer.ops.handoff import test_target

            return test_target(HANDOFF_TARGETS[type_], runtime)
        obj = _build(kind, {**runtime, "name": name or f"test-{type_}", "type": type_})
        try:
            return obj.test_connection()
        finally:
            _close(obj)
    except Exception as exc:  # noqa: BLE001 - any failure is a failed test, with secrets scrubbed
        return ConnectionStatus(ok=False, detail=scrub(f"{exc}", secrets)[:400] or type(exc).__name__)


def _install(engine: Any, kind: str, name: str, runtime_entry: dict[str, Any] | None, built: Any = None) -> None:
    """Make the running engine use ``runtime_entry`` (None removes the integration)."""
    settings: Settings = engine.settings
    if kind == "handoff":
        handoff = dict(settings.handoff)
        if runtime_entry is None:
            handoff.pop(name, None)
        else:
            handoff[name] = runtime_entry
        settings.handoff = handoff
        return
    section = _SECTION[kind]
    entries = list(getattr(settings, section))
    idx = next((i for i, e in enumerate(entries) if _entry_name(e) == name), None)
    if runtime_entry is None:
        if idx is not None:
            entries.pop(idx)
    elif idx is None:
        entries.append(runtime_entry)
    else:
        entries[idx] = runtime_entry
    setattr(settings, section, entries)
    if kind == "source":
        sources = dict(engine.sources)  # swap the dict: threads iterating the old one are unaffected
        old = sources.pop(name, None)
        if built is not None:
            sources[name] = built
        engine.sources = sources
        engine.source_errors.pop(name, None)
        engine.poll_stats.pop(name, None)
        if old is not None and old is not built:
            _close(old)
    else:
        providers = [p for p in engine.providers if p.name != name]
        old = [p for p in engine.providers if p.name == name]
        if built is not None and runtime_entry is not None and runtime_entry.get("enabled", True):
            providers.append(built)
        elif built is not None:
            _close(built)  # disabled: validated, not loaded
        engine.providers = providers
        for p in old:
            if p is not built:
                _close(p)
        engine.reload_knowledge()


def save_integration(engine: Any, *, kind: str, type_: str, name: str, config: dict[str, Any],
                     enabled: bool = True) -> dict[str, Any]:
    """Add or update an integration, apply it to the running engine and persist it (without secrets)."""
    kind, type_, spec = resolve_kind_type(kind, type_)
    if kind == "handoff":
        name = HANDOFF_TARGETS[type_]
    elif not name or not _NAME_RE.match(name):
        raise IntegrationError(400, "name must be 1-64 letters, digits, '.', '_' or '-' (starting with a letter "
                                    "or digit)")
    with _LOCK:
        settings: Settings = engine.settings
        if kind in _SECTION:
            other = "knowledge" if kind == "source" else "source"
            if _runtime_entry(settings, other, name) is not None:
                raise IntegrationError(409, f"A {other} integration is already named {name!r}; choose another name")
        file_data = read_file(settings)
        main = read_main_config(settings)
        existing_file = _find(file_data, kind, name)
        existing_config = _find(main, kind, name)
        existing_runtime = _runtime_entry(settings, kind, name)
        cfg = normalize_config(spec, config)
        stored, persist, warnings = _process_secrets(kind, name, spec, cfg, existing_file or existing_config,
                                                     existing_runtime)
        _check_no_literal_secrets(spec, stored)
        _check_required(spec, stored)
        runtime = expand_env(stored)
        new_vars = [p["env"] for p in persist]
        try:
            built = None
            if kind == "handoff":
                from error_log_analyzer.ops.handoff import validate_target

                warnings += validate_target(name, runtime)
                file_entry = {**stored, **({} if enabled else {"enabled": False})}
                runtime_entry = {**runtime, **({} if enabled else {"enabled": False})}
            else:
                file_entry = {"name": name, "type": type_, "enabled": enabled, **stored}
                runtime_entry = {"name": name, "type": type_, "enabled": enabled, **runtime}
                try:
                    built = _build(kind, runtime_entry)
                except Exception as exc:  # noqa: BLE001 - a bad config is the caller's error
                    secrets = collect_secrets(runtime_entry)
                    raise IntegrationError(400, scrub(f"Cannot use this configuration: {exc}", secrets)[:400]) from None
            if kind == "handoff":
                file_data.setdefault("handoff", {})[name] = file_entry
            else:
                section = file_data.setdefault(_SECTION[kind], [])
                idx = next((i for i, e in enumerate(section) if _entry_name(e) == name), None)
                if idx is None:
                    section.append(file_entry)
                else:
                    section[idx] = file_entry
            path = write_file(settings, file_data)
        except Exception:
            for var in new_vars:  # nothing was saved: forget the secrets put in the environment
                os.environ.pop(var, None)
                _ENV_SET.discard(var)
            if built is not None:
                _close(built)
            raise
        _install(engine, kind, name, runtime_entry, built)
        item = _describe(engine, kind, name, runtime_entry, file_entry, existing_config)
    out: dict[str, Any] = {
        "ok": True, "created": existing_file is None, "applied": True, "integration": item,
        "saved_to": str(path), "secrets_to_persist": persist, "warnings": warnings,
    }
    if persist:
        out["note"] = ("Secrets are not in the file. They are set for this run only; run the commands in "
                       "secrets_to_persist in PowerShell, with your value, so they are there after a restart.")
    if kind == "knowledge":
        out["knowledge"] = {"articles": len(engine.articles), "incidents": len(engine.incidents),
                            "apps": len(engine.apps)}
    log.info("Integration %s %s/%s saved", name, kind, type_)
    return out


def delete_integration(engine: Any, name: str, kind: str | None = None) -> dict[str, Any]:
    """Remove an integration added in the UI. Integrations from the main config are refused (409)."""
    if kind is not None and kind not in KINDS:
        raise IntegrationError(400, f"kind must be one of {', '.join(KINDS)}")
    with _LOCK:
        settings: Settings = engine.settings
        file_data = read_file(settings)
        kinds = [kind] if kind else list(KINDS)
        matches = [k for k in kinds if _find(file_data, k, name) is not None]
        if not matches:
            if any(_runtime_entry(settings, k, name) is not None for k in kinds):
                raise IntegrationError(409, f"{name!r} comes from the config file "
                                            f"({Path(settings.config_path).name or 'main config'}), not from the "
                                            "Integrations page; edit that file to change or remove it")
            raise IntegrationError(404, f"No integration named {name!r}")
        if len(matches) > 1:
            raise IntegrationError(400, f"Several integrations are named {name!r}; add ?kind=" + "|".join(matches))
        kind = matches[0]
        removed = _find(file_data, kind, name)
        if kind == "handoff":
            file_data["handoff"].pop(name, None)
        else:
            file_data[_SECTION[kind]] = [e for e in file_data[_SECTION[kind]] if _entry_name(e) != name]
        write_file(settings, file_data)
        original = _find(read_main_config(settings), kind, name)
        restored = False
        if original is not None:  # the UI entry overrode a config entry: put the config one back
            runtime = expand_env(original)
            built, error = None, None
            if kind != "handoff":
                try:
                    built = _build(kind, runtime)
                except Exception as exc:  # noqa: BLE001 - shown on the Connections page, as at start-up
                    error = scrub(f"{type(exc).__name__}: {exc}", collect_secrets(runtime))
            _install(engine, kind, name, runtime, built)
            if error and kind == "source":
                engine.source_errors[name] = error
            restored = True
        else:
            _install(engine, kind, name, None)
        prefix = env_var_name(kind, name, ()).rstrip("_") + "_"
        for var in [m.group(1) for m in _ANY_REF_RE.finditer(str(removed))]:
            if var.startswith(prefix) and var in _ENV_SET:
                os.environ.pop(var, None)
                _ENV_SET.discard(var)
    log.info("Integration %s (%s) removed", name, kind)
    return {"ok": True, "removed": {"kind": kind, "name": name}, "restored_from_config": restored}
