"""ServiceNow (read-only, Table API GET only).

Two classes share one client:

* ``ServiceNowProvider`` - knowledge (``kb_knowledge``), resolved incidents (``incident``), CMDB
  applications (``cmdb_ci_appl``) and implemented changes (``change_request``), configured under
  ``knowledge:``.
* ``ServiceNowEventSource`` (``type: servicenow`` under ``sources:``) - Event Management events
  (``em_event`` by default, or ``em_alert``) as log events.

Config::

    instance: https://dev12345.service-now.com   # or just "dev12345"
    username: ${SN_USERNAME}                     # basic auth, or token: ${SN_TOKEN} (OAuth bearer)
    password: ${SN_PASSWORD}
    timezone: UTC              # time zone of the integration user's profile (dates come back in it)
    date_format: "%Y-%m-%d %H:%M:%S"
    page_size: 500
    # provider only
    serves: [kb, incidents, cmdb, changes]
    kb_query: ""               # extra encoded query for kb_knowledge (e.g. kb_knowledge_base.title=IT)
    incident_query: ""         # extra encoded query for incidents
    incident_days: 365
    category_map: {database: Database, network: "Network / timeout"}
    cmdb_table: cmdb_ci_appl
    cmdb_relations: false      # also read cmdb_rel_ci "Depends on::Used by" between applications
    version_regex: '\\bv?(\\d+\\.\\d+(?:\\.\\d+)*(?:[-+][\\w.]+)?)\\b'
    # event source only
    table: em_event

Every request uses ``sysparm_display_value=true``, ``sysparm_exclude_reference_link=true``,
``sysparm_limit`` and ``sysparm_offset`` paging. There is no code path that writes.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone, tzinfo
from html import unescape
from html.parser import HTMLParser
from typing import Any

from error_log_analyzer.connectors._common import SafeDescribeMixin, filter_events, iso_ms, normalize_levels, to_utc
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.knowledge.base import Provider
from error_log_analyzer.knowledge.local import parse_kb_markdown
from error_log_analyzer.models import (
    CATEGORIES, AppMeta, ConnectionStatus, Deployment, Incident, KBArticle, LogEvent, LogQuery,
)
from error_log_analyzer.pipeline.parse import normalize_level, parse_timestamp

log = logging.getLogger(__name__)

_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")
_DATE_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%d-%m-%Y %H:%M:%S",
                 "%m-%d-%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%m/%d/%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S",
                 "%Y-%m-%d")
DEFAULT_CATEGORY_MAP = {
    "database": "Database",
    "db": "Database",
    "network": "Network / timeout",
    "hardware": "Resource",
    "security": "Authentication / authorization",
    "access": "Authentication / authorization",
}
DEFAULT_VERSION_RE = r"\bv?(\d+\.\d+(?:\.\d+)*(?:[-+][\w.]+)?)\b"
_ENV_RE = re.compile(r"\b(prod|production|staging|stage|preprod|uat|qa|test|dev)\b", re.I)
_ENV_NORMAL = {"production": "prod", "stage": "staging"}
_KB_REF_RE = re.compile(r"\bKB-?\d{4,}\b")
_TRAILER_RE = re.compile(r"(?im)^\s*(service|error signature|category)\s*:\s*(.+?)\s*$")

#: Event Management severity -> level (numbers and the labels display_value=true returns)
SEVERITY_LEVELS = {
    "0": "INFO", "clear": "INFO", "1": "FATAL", "critical": "FATAL", "2": "ERROR", "major": "ERROR",
    "3": "WARN", "minor": "WARN", "4": "WARN", "warning": "WARN", "5": "INFO", "info": "INFO",
}
LEVEL_SEVERITIES = {"FATAL": ["1"], "ERROR": ["2"], "WARN": ["3", "4"], "INFO": ["5", "0"], "DEBUG": ["5"],
                    "TRACE": ["5"]}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def make_timezone(name: str | None) -> tzinfo:
    name = (name or "UTC").strip()
    if name.upper() in ("UTC", "GMT", "Z", "ETC/UTC"):
        return timezone.utc
    m = re.fullmatch(r"([+-])(\d{2}):?(\d{2})", name)
    if m:
        delta = timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        return timezone(delta if m.group(1) == "+" else -delta)
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:  # noqa: BLE001 - ZoneInfoNotFoundError, ValueError
        raise ConnectorError(f"ServiceNow: unknown timezone {name!r} (use an IANA name such as "
                             "Europe/London; on Windows install the tzdata package)") from None


def encoded_value(value: Any) -> str:
    """A value safe to put in an encoded query (``^`` separates conditions, so it is removed)."""
    return re.sub(r"[\^\r\n]", " ", str(value)).strip()


class _HtmlToMarkdown(HTMLParser):
    _BLOCK = {"p", "div", "section", "article", "table", "tr", "blockquote", "header", "footer"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.lists: list[list[Any]] = []  # [kind, counter]
        self.skip = 0
        self.pre = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("script", "style"):
            self.skip += 1
        elif re.fullmatch(r"h[1-6]", tag):
            self.out.append("\n\n## ")
        elif tag in self._BLOCK:
            self.out.append("\n\n")
        elif tag == "br":
            self.out.append("\n")
        elif tag in ("ol", "ul"):
            self.lists.append([tag, 0])
            self.out.append("\n")
        elif tag == "li":
            indent = "   " * max(0, len(self.lists) - 1)
            if self.lists and self.lists[-1][0] == "ol":
                self.lists[-1][1] += 1
                self.out.append(f"\n{indent}{self.lists[-1][1]}. ")
            else:
                self.out.append(f"\n{indent}- ")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag == "code" and not self.pre:
            self.out.append("`")
        elif tag == "pre":
            self.pre += 1
            self.out.append("\n\n")
        elif tag == "td":
            self.out.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif re.fullmatch(r"h[1-6]", tag) or tag in self._BLOCK:
            self.out.append("\n\n")
        elif tag in ("ol", "ul"):
            if self.lists:
                self.lists.pop()
            self.out.append("\n")
        elif tag in ("strong", "b"):
            self.out.append("**")
        elif tag == "code" and not self.pre:
            self.out.append("`")
        elif tag == "pre":
            self.pre = max(0, self.pre - 1)
            self.out.append("\n\n")

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        self.out.append(data if self.pre else re.sub(r"\s+", " ", data))


_SECTION_WORDS = r"(symptoms?|cause|root cause|diagnos\w*(?: steps)?|diagnostic steps|resolution(?: steps)?|" \
                 r"fix|remediation|verification|verify|issue|problem|solution|workaround)"
_PSEUDO_HEADING_RE = re.compile(rf"(?im)^\s*(?:\*\*)?\s*{_SECTION_WORDS}\s*:?\s*(?:\*\*)?\s*:?\s*$")
_SYNONYMS = {"issue": "Symptoms", "problem": "Symptoms", "solution": "Resolution steps",
             "workaround": "Resolution steps", "verify": "Verification"}


def html_to_markdown(html: str) -> str:
    """Convert KB article HTML to Markdown with ``## `` headings and numbered/bulleted list items."""
    if not html:
        return ""
    if "<" not in html:
        text = unescape(html)
    else:
        parser = _HtmlToMarkdown()
        parser.feed(html)
        parser.close()
        text = "".join(parser.out)
    lines = [ln.rstrip() for ln in text.splitlines()]
    text = "\n".join(ln if ln.strip() else "" for ln in lines)
    text = re.sub(r"\*\*\s*\*\*", "", text)
    text = re.sub(r"(?m)^##\s+\*\*(.+?)\*\*\s*$", r"## \1", text)

    def heading(m: re.Match[str]) -> str:
        word = m.group(1).strip()
        return "## " + _SYNONYMS.get(word.lower(), word[:1].upper() + word[1:])

    text = _PSEUDO_HEADING_RE.sub(heading, text)
    text = re.sub(r"(?m)^(##[^\n]*)\n(?!\n)", r"\1\n\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _meta_tokens(meta: str) -> list[str]:
    if not meta:
        return []
    if "\n" in meta or "|" in meta:
        parts = re.split(r"[\n|]", meta)
    elif ";" in meta:
        parts = meta.split(";")
    else:
        parts = meta.split(",")
    return [p.strip() for p in parts if p.strip()]


def map_category(value: str, category_map: dict[str, str]) -> str:
    v = (value or "").strip()
    if not v:
        return ""
    mapped = category_map.get(v.lower())
    if mapped is not None:
        return mapped
    for cat in CATEGORIES:
        if cat.lower() == v.lower():
            return cat
    return v


def criticality(value: Any, default: int = 3) -> int:
    m = re.match(r"\s*(\d)", str(value or ""))
    if m:
        return min(4, max(1, int(m.group(1))))
    words = {"most critical": 1, "critical": 1, "high": 1, "somewhat critical": 2, "medium": 2,
             "less critical": 3, "low": 3, "not critical": 4}
    return words.get(str(value or "").strip().lower(), default)


def _display(value: Any) -> str:
    """Reference fields come back as a string (display value) or {"display_value": ...}."""
    if isinstance(value, dict):
        return str(value.get("display_value") or value.get("value") or "")
    return "" if value is None else str(value)


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


def instance_url(value: Any) -> str:
    """``dev12345`` / ``dev12345.service-now.com`` / a full URL -> ``https://dev12345.service-now.com``."""
    instance = str(value or "").strip().rstrip("/")
    if instance and not re.match(r"^https?://", instance, re.I):
        instance = f"https://{instance}" + ("" if "." in instance else ".service-now.com")
    return instance


class ServiceNowClient:
    """Read-only Table API client (GET only)."""

    def __init__(self, config: dict[str, Any]):
        instance = instance_url(config.get("instance") or config.get("url"))
        self.instance = instance
        headers, auth = auth_from_config(config)
        self.http = HttpSession(config, product="ServiceNow", base_url=instance, headers=headers, auth=auth,
                                auth_hint="check username/password or OAuth token")
        self.tz = make_timezone(config.get("timezone"))
        self.date_format = config.get("date_format")
        self.page_size = max(1, min(int(config.get("page_size", 500)), 10_000))

    def table(self, table: str, *, query: str, fields: list[str], limit: int) -> list[dict[str, Any]]:
        if not _TABLE_RE.match(table):
            raise ConnectorError(f"ServiceNow: invalid table name {table!r}")
        rows: list[dict[str, Any]] = []
        offset = 0
        while len(rows) < limit:
            n = min(self.page_size, limit - len(rows))
            params = self.table_params(query=query, fields=fields, limit=n, offset=offset)
            data = self.http.get_json(f"/api/now/table/{table}", params=params)
            batch = (data or {}).get("result") if isinstance(data, dict) else None
            if not isinstance(batch, list):
                raise ConnectorError("ServiceNow returned an unexpected response (no 'result' list)")
            rows.extend(r for r in batch if isinstance(r, dict))
            if len(batch) < n:
                break
            offset += len(batch)
        return rows[:limit]

    @staticmethod
    def table_params(*, query: str, fields: list[str], limit: int, offset: int = 0) -> dict[str, str]:
        return {
            "sysparm_query": query,
            "sysparm_fields": ",".join(fields),
            "sysparm_limit": str(limit),
            "sysparm_offset": str(offset),
            "sysparm_display_value": "true",
            "sysparm_exclude_reference_link": "true",
            "sysparm_no_count": "true",
        }

    def parse_time(self, value: Any) -> datetime | None:
        if value in (None, ""):
            return None
        text = _display(value).strip()
        if not text:
            return None
        formats = ([self.date_format] if self.date_format else []) + list(_DATE_FORMATS)
        for fmt in formats:
            try:
                return datetime.strptime(text, fmt).replace(tzinfo=self.tz).astimezone(timezone.utc)
            except ValueError:
                continue
        return parse_timestamp(text, None) if re.search(r"\d{4}-\d{2}-\d{2}", text) else None

    def date_generate(self, dt: datetime) -> str:
        """``javascript:gs.dateGenerate(...)`` in the configured (user profile) time zone."""
        local = to_utc(dt).astimezone(self.tz)
        return f"javascript:gs.dateGenerate('{local:%Y-%m-%d}','{local:%H:%M:%S}')"

    def ping(self, table: str) -> None:
        self.table(table, query="", fields=["sys_id"], limit=1)

    def close(self) -> None:
        self.http.close()


# ---------------------------------------------------------------------------
# Knowledge, incidents, CMDB and changes
# ---------------------------------------------------------------------------

_TABLE_FOR = {"kb": "kb_knowledge", "incidents": "incident", "cmdb": "cmdb_ci_appl", "changes": "change_request"}


class ServiceNowProvider(Provider):
    """Read-only ServiceNow provider for KB articles, resolved incidents, CMDB apps and changes."""

    type = "servicenow"

    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        serves = config.get("serves") or ["kb", "incidents", "cmdb", "changes"]
        unknown = set(serves) - set(_TABLE_FOR)
        if unknown:
            raise ConnectorError(f"ServiceNow: unknown 'serves' entries {sorted(unknown)}; use {sorted(_TABLE_FOR)}")
        self.serves = set(serves)
        self.client = ServiceNowClient(config)
        self.category_map = {**DEFAULT_CATEGORY_MAP,
                             **{str(k).lower(): str(v) for k, v in (config.get("category_map") or {}).items()}}
        self.max_records = int(config.get("max_records", 2000))
        self.cmdb_table = str(config.get("cmdb_table") or "cmdb_ci_appl")
        self.version_re = re.compile(config.get("version_regex") or DEFAULT_VERSION_RE)
        self.raise_errors = bool(config.get("raise_errors", False))

    def _tables(self) -> dict[str, str]:
        tables = dict(_TABLE_FOR)
        tables["cmdb"] = self.cmdb_table
        return {k: v for k, v in tables.items() if k in self.serves}

    def _guard(self, what: str, fn: Any) -> Any:
        try:
            result = fn()
            self.last_error = None
            return result
        except ConnectorError as exc:
            self.last_error = f"{what}: {exc}"
            log.warning("ServiceNow provider %s: %s", self.name, self.last_error)
            if self.raise_errors:
                raise
            return []

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        failures = []
        for table in self._tables().values():
            try:
                self.client.ping(table)
            except ConnectorError as exc:
                failures.append(f"{table}: {exc}")
                if " 401" in str(exc):
                    break
        latency = (time.perf_counter() - t0) * 1000
        if failures:
            return ConnectionStatus(ok=False, detail="; ".join(failures)[:400], latency_ms=latency)
        return ConnectionStatus(ok=True, latency_ms=latency,
                                detail=f"ServiceNow {self.client.instance}: can read "
                                       + ", ".join(self._tables().values()))

    # -- KB -------------------------------------------------------------------

    def articles(self) -> list[KBArticle]:
        if "kb" not in self.serves:
            return []
        return self._guard("kb", self._articles)

    def _articles(self) -> list[KBArticle]:
        query = "workflow_state=published"
        if self.config.get("kb_query"):
            query += "^" + str(self.config["kb_query"])
        query += "^ORDERBYnumber"
        fields = ["sys_id", "number", "short_description", "text", "kb_category", "meta", "keywords",
                  "kb_knowledge_base", "sys_updated_on"]
        rows = self.client.table("kb_knowledge", query=query, fields=fields, limit=self.max_records)
        return [a for a in (self.article_from_row(r) for r in rows) if a is not None]

    def article_from_row(self, row: dict[str, Any]) -> KBArticle | None:
        number = _display(row.get("number"))
        if not number:
            return None
        url = f"{self.client.instance}/kb_view.do?sysparm_article={number}"
        article = parse_kb_markdown(html_to_markdown(_display(row.get("text"))), source=self.name, url=url)
        signatures, apps, tags = [], [], []
        category = ""
        for token in _meta_tokens(_display(row.get("meta"))) + _meta_tokens(_display(row.get("keywords"))):
            prefix, _, rest = token.partition(":")
            key = prefix.strip().lower()
            if rest and key == "app":
                apps.append(rest.strip())
            elif rest and key == "tag":
                tags.append(rest.strip())
            elif rest and key == "category":
                category = rest.strip()
            elif rest and key == "id":
                tags.append(rest.strip())
            elif token not in signatures:
                signatures.append(token)
        category = category or map_category(_display(row.get("kb_category")), self.category_map)
        return article.model_copy(update={
            "id": number, "title": _display(row.get("short_description")) or number,
            "category": category, "signatures": signatures, "apps": apps, "tags": tags,
        })

    # -- incidents ------------------------------------------------------------

    def incidents(self) -> list[Incident]:
        if "incidents" not in self.serves:
            return []
        return self._guard("incidents", self._incidents)

    def _incidents(self) -> list[Incident]:
        days = int(self.config.get("incident_days", 365))
        query = f"stateIN6,7^resolved_at>=javascript:gs.daysAgoStart({days})"
        if self.config.get("incident_query"):
            query += "^" + str(self.config["incident_query"])
        query += "^ORDERBYDESCresolved_at"
        fields = ["sys_id", "number", "short_description", "description", "close_notes", "close_code", "category",
                  "subcategory", "cmdb_ci", "business_service", "opened_at", "resolved_at"]
        rows = self.client.table("incident", query=query, fields=fields, limit=self.max_records)
        return [i for i in (self.incident_from_row(r) for r in rows) if i is not None]

    def incident_from_row(self, row: dict[str, Any]) -> Incident | None:
        number = _display(row.get("number"))
        if not number:
            return None
        description = _display(row.get("description"))
        close_notes = _display(row.get("close_notes"))
        trailer = {k.lower(): v for k, v in _TRAILER_RE.findall(description)}
        category = trailer.get("category") or _display(row.get("category"))
        service = _display(row.get("cmdb_ci")) or trailer.get("service") or _display(row.get("business_service"))
        refs = list(dict.fromkeys(_KB_REF_RE.findall(f"{close_notes}\n{description}")))
        return Incident(
            id=number, title=_display(row.get("short_description")) or number, description=description,
            resolution=close_notes, category=map_category(category, self.category_map), service=service,
            error_signature=trailer.get("error signature", ""),
            opened_at=self.client.parse_time(row.get("opened_at")),
            resolved_at=self.client.parse_time(row.get("resolved_at")),
            kb_refs=refs, source=self.name,
            url=f"{self.client.instance}/incident.do?sysparm_query=number={number}",
        )

    # -- CMDB -------------------------------------------------------------------

    def apps(self) -> list[AppMeta]:
        if "cmdb" not in self.serves:
            return []
        return self._guard("cmdb", self._apps)

    def _apps(self) -> list[AppMeta]:
        query = str(self.config.get("cmdb_query") or "")
        query = (query + "^" if query else "") + "ORDERBYname"
        fields = ["sys_id", "name", "short_description", "owned_by", "support_group", "business_criticality",
                  "version", "sys_class_name"]
        rows = self.client.table(self.cmdb_table, query=query, fields=fields, limit=self.max_records)
        apps = {}
        for row in rows:
            app = self.app_from_row(row)
            if app is not None:
                apps[app.service] = app
        if self.config.get("cmdb_relations"):
            rel_query = ("parent.sys_class_name=cmdb_ci_appl^child.sys_class_name=cmdb_ci_appl"
                         "^type.name=Depends on::Used by")
            rels = self.client.table("cmdb_rel_ci", query=rel_query, fields=["parent", "child", "type"],
                                     limit=self.max_records * 4)
            for rel in rels:
                parent, child = _display(rel.get("parent")), _display(rel.get("child"))
                if parent in apps and child and child not in apps[parent].downstream:
                    apps[parent].downstream.append(child)
                if child in apps and parent and parent not in apps[child].upstream:
                    apps[child].upstream.append(parent)
        return list(apps.values())

    def app_from_row(self, row: dict[str, Any]) -> AppMeta | None:
        name = _display(row.get("name"))
        if not name:
            return None
        owner = _display(row.get("support_group")) or _display(row.get("owned_by")) or "Unassigned"
        return AppMeta(service=name, display_name=name, owner_team=owner,
                       criticality=criticality(_display(row.get("business_criticality"))), source=self.name)

    # -- changes ----------------------------------------------------------------

    def deployments(self, since: datetime | None = None) -> list[Deployment]:
        if "changes" not in self.serves:
            return []
        return self._guard("changes", lambda: self._deployments(since))

    def _deployments(self, since: datetime | None) -> list[Deployment]:
        query = "stateIN0,3"
        if since is not None:
            gen = self.client.date_generate(since)
            query += f"^end_date>={gen}^ORclosed_at>={gen}"
        if self.config.get("change_query"):
            query += "^" + str(self.config["change_query"])
        query += "^ORDERBYDESCclosed_at"
        fields = ["sys_id", "number", "short_description", "cmdb_ci", "business_service", "end_date", "work_end",
                  "closed_at", "close_code"]
        rows = self.client.table("change_request", query=query, fields=fields, limit=self.max_records)
        out = []
        for row in rows:
            dep = self.deployment_from_row(row)
            if dep is not None and (since is None or dep.time >= to_utc(since)):
                out.append(dep)
        out.sort(key=lambda d: d.time)
        return out

    def deployment_from_row(self, row: dict[str, Any]) -> Deployment | None:
        text = _display(row.get("short_description"))
        versions = [m.group(1) for m in self.version_re.finditer(text)]
        when = (self.client.parse_time(row.get("work_end")) or self.client.parse_time(row.get("end_date"))
                or self.client.parse_time(row.get("closed_at")))
        service = _display(row.get("cmdb_ci")) or _display(row.get("business_service"))
        if not versions or when is None or not service:
            return None
        env_m = _ENV_RE.search(text)
        env = _ENV_NORMAL.get(env_m.group(1).lower(), env_m.group(1).lower()) if env_m else None
        return Deployment(service=service, version=versions[-1], env=env, time=when,
                          previous_version=versions[-2] if len(versions) > 1 else None,
                          change_id=_display(row.get("number")) or None, source=self.name)

    def close(self) -> None:
        self.client.close()


# ---------------------------------------------------------------------------
# Event Management events as a log source
# ---------------------------------------------------------------------------


@register("servicenow")
class ServiceNowEventSource(SafeDescribeMixin, LogSource):
    """Event Management events (``em_event``, or ``em_alert``) as read-only log events."""

    FIELDS = ["sys_id", "time_of_event", "source", "node", "resource", "type", "severity", "description",
              "message_key", "additional_info", "cmdb_ci", "metric_name", "event_class", "state"]

    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        self.client = ServiceNowClient(config)
        self.table = str(config.get("table") or "em_event")
        if not _TABLE_RE.match(self.table):
            raise ConnectorError(f"ServiceNow: invalid table name {self.table!r}")
        self.time_field = str(config.get("time_field") or ("initial_remote_time" if self.table == "em_alert"
                                                             else "time_of_event"))
        self.allow_native = bool(config.get("allow_native", True))

    def build_query(self, query: LogQuery) -> str:
        conds: list[str] = []
        if query.native:
            if not self.allow_native:
                raise ConnectorError("ServiceNow: native queries are disabled for this source (allow_native: false)")
            native = query.native.strip().strip("^")
            low = native.lower()
            if "javascript:" in low or "^nq" in low or "orderby" in low:
                raise ConnectorError("ServiceNow: native encoded query may not use javascript:, ^NQ or ORDERBY "
                                     "(the time window and order are applied by the connector)")
            conds.append(native)
        else:
            if query.levels:
                sev = [s for lvl in normalize_levels(query.levels) for s in LEVEL_SEVERITIES[lvl]]
                conds.append("severityIN" + ",".join(dict.fromkeys(sev)))
            if query.services:
                svc = [encoded_value(s) for s in query.services]
                alts = [f"additional_infoLIKE{s}" for s in svc] + [f"nodeIN{','.join(svc)}",
                                                                    f"cmdb_ci.nameIN{','.join(svc)}"]
                conds.append("^OR".join(alts))
            if query.text:
                t = encoded_value(query.text)
                conds.append(f"descriptionLIKE{t}^ORmessage_keyLIKE{t}")
            if query.trace_ids:
                conds.append("^OR".join(f"additional_infoLIKE{encoded_value(t)}" for t in query.trace_ids))
        conds.append(f"{self.time_field}>={self.client.date_generate(query.start)}")
        conds.append(f"{self.time_field}<{self.client.date_generate(query.end)}")
        return "^".join(conds) + f"^ORDERBY{self.time_field}"

    def render_query(self, query: LogQuery) -> str:
        return (f"GET /api/now/table/{self.table}?sysparm_query={self.build_query(query)}"
                f"&sysparm_limit={query.max_rows}\n"
                f"-- time range: {iso_ms(query.start)} to {iso_ms(query.end)} "
                f"(dates generated in time zone {self.client.tz})")

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        rows = self.client.table(self.table, query=self.build_query(query), fields=self.FIELDS,
                                 limit=int(query.max_rows))
        events = [ev for ev in (self.event_from_row(r) for r in rows) if ev is not None]
        # safety net: the instance time zone may be configured wrongly; services are matched loosely above
        events = filter_events(events, query, levels=False, text=False, trace_ids=False,
                               services=not query.native)
        events.sort(key=lambda e: to_utc(e.timestamp))
        return events

    def event_from_row(self, row: dict[str, Any]) -> LogEvent | None:
        ts = self.client.parse_time(row.get(self.time_field) or row.get("time_of_event") or row.get("sys_created_on"))
        if ts is None:
            return None
        info: dict[str, Any] = {}
        raw_info = _display(row.get("additional_info"))
        if raw_info:
            try:
                parsed = json.loads(raw_info)
                info = parsed if isinstance(parsed, dict) else {"additional_info": parsed}
            except ValueError:
                info = {"additional_info": raw_info}
        severity = _display(row.get("severity")).strip().lower()
        level = SEVERITY_LEVELS.get(severity) or SEVERITY_LEVELS.get(severity.split(" ")[0], None) \
            or normalize_level(severity)
        node = _display(row.get("node"))
        # the CI Event Management bound the event to names the application better than the host node
        service = (info.get("service") or info.get("service_name") or _display(row.get("cmdb_ci")) or node
                   or _display(row.get("source")) or "unknown")
        description = _display(row.get("description"))
        message = description.splitlines()[0] if description else \
            " ".join(x for x in (_display(row.get("type")), _display(row.get("resource"))) if x) or "(no description)"
        stack = info.get("stack_trace")
        if not stack and description and "\n" in description:
            stack = description.split("\n", 1)[1].strip() or None
        attrs = {f"em.{k}": _display(row.get(k)) for k in ("source", "type", "resource", "message_key", "event_class",
                                                          "metric_name", "state", "sys_id") if row.get(k)}
        attrs.update({k: v for k, v in info.items() if k not in ("service", "service_name", "trace_id", "env",
                                                                 "environment", "version", "stack_trace")})
        return LogEvent(
            timestamp=ts, level=level, service=str(service), message=message,
            trace_id=info.get("trace_id") or info.get("traceId"), host=node or None,
            env=info.get("env") or info.get("environment"), version=info.get("version"),
            stack_trace=stack, attributes=attrs, source_type="servicenow",
            raw=json.dumps(row, default=str)[:4000],
        )

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            self.client.ping(self.table)
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        return ConnectionStatus(ok=True, latency_ms=(time.perf_counter() - t0) * 1000,
                                detail=f"ServiceNow {self.client.instance}: can read {self.table}")

    def close(self) -> None:
        self.client.close()
