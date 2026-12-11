"""Hand-off: share a diagnosis as a ServiceNow incident or a Microsoft Teams message.

This is the only module that writes to another system, and it writes in exactly two ways: it creates one
record in the configured ServiceNow ticket table (``POST /api/now/table/incident``), or it posts one
Adaptive Card to a Teams webhook. It never updates, resolves or closes a ticket, and it never runs, schedules
or triggers any resolution step: the steps travel as text, under a heading saying they are for human
execution only. A hand-off only happens when a person presses the button (an API call by a signed-in user
with the ``handoff`` permission); nothing in the analyzer calls ``send`` on its own.

The ServiceNow log and knowledge connector (``connectors/servicenow.py``) stays read-only; the HTTP session
here allows a POST to the ticket table and nothing else.

Configuration (``handoff:`` in the config, or the Integrations page)::

    handoff:
      servicenow:
        instance: ${SN_INSTANCE:-}       # dev316857 or https://dev316857.service-now.com
        username: ${SN_USERNAME:-}
        password: ${SN_PASSWORD:-}       # or token: ${SN_TOKEN:-}
        table: incident
        assignment_group: ""             # default group
        assignment_group_map: {}         # owner_team -> group name
        caller_id: ""
        set_cmdb_ci: true                # configuration item = the service name
        priority_map: {}                 # e.g. {P4: {impact: 2, urgency: 3}}
      teams:
        webhook_url: ${TEAMS_WEBHOOK_URL:-}   # Teams Workflows / incoming webhook URL
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any
from urllib.parse import urlsplit

from error_log_analyzer.connectors._common import collect_secrets, scrub
from error_log_analyzer.connectors._http import HttpSession, auth_from_config
from error_log_analyzer.connectors.base import ConnectorError
from error_log_analyzer.connectors.servicenow import instance_url
from error_log_analyzer.models import ConnectionStatus
from error_log_analyzer.pipeline.scoring import SEVERITY_LABELS
from error_log_analyzer.store import from_epoch

PRODUCT = "TCS AI-Driven Application Error Log Analyzer"
TARGETS = ("servicenow", "teams")
HUMAN_ONLY = "FOR HUMAN EXECUTION ONLY — the analyzer has not run and will not run any of these steps"
DIAGNOSIS_ONLY = "Diagnosis only: the analyzer has not changed, restarted or rolled back anything."
#: our severity -> ServiceNow impact / urgency (1 high .. 3 low)
DEFAULT_PRIORITY_MAP: dict[str, tuple[int, int]] = {"P1": (1, 1), "P2": (1, 2), "P3": (2, 2), "P4": (3, 3)}
SN_CATEGORY = {"Database": "database", "Network / timeout": "network", "Resource": "hardware"}
CLOSED_STATES = {"resolved", "closed", "canceled", "cancelled", "6", "7", "8"}
TICKET_FIELDS = ["sys_id", "number", "state", "active", "assigned_to", "assignment_group", "sys_updated_on"]
TEAMS_HOSTS = (".webhook.office.com", ".logic.azure.com", ".powerplatform.com", ".powerautomate.com",
               "outlook.office.com", "outlook.office365.com")
SHORT_DESCRIPTION_MAX = 160
DESCRIPTION_MAX = 4000

_TABLE_RE = re.compile(r"^[A-Za-z0-9_]+$")
_SYS_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_ID_RE = re.compile(r"\b(?:log:\d+|deploy:[\w.@:-]+|KB-?\d+|RB-\d+|INC-?\d+|KB\d+)\b")

TABLE_SQL = (
    "CREATE TABLE IF NOT EXISTS handoffs ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT, cluster_id TEXT, target TEXT, ref TEXT, url TEXT, status TEXT,"
    " user TEXT, ts REAL, payload_hash TEXT, detail TEXT)"
)


class HandoffError(Exception):
    """A hand-off the API answers with ``status`` (400 not configured / bad input, 502 the target failed)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


def ensure_table(store: Any) -> None:
    store.execute(TABLE_SQL)
    store.execute("CREATE INDEX IF NOT EXISTS ix_handoffs_cluster ON handoffs(cluster_id, ts)")


def _record(engine: Any, cluster_id: str, target: str, ref: str | None, url: str | None, status: str, user: str,
            payload: Any, detail: dict[str, Any] | None = None) -> int:
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()
    cur = engine.store.execute(
        "INSERT INTO handoffs(cluster_id, target, ref, url, status, user, ts, payload_hash, detail)"
        " VALUES (?,?,?,?,?,?,?,?,?)",
        (cluster_id, target, ref, url, status, user, time.time(), digest, json.dumps(detail or {}, default=str)))
    return int(cur.lastrowid)


def _row_out(row: dict[str, Any]) -> dict[str, Any]:
    detail = json.loads(row.get("detail") or "{}")
    out = {k: row[k] for k in ("id", "cluster_id", "target", "ref", "url", "status", "user", "payload_hash")}
    out["ts"] = from_epoch(row["ts"]).isoformat() if row.get("ts") else None
    out["ticket"] = {k: detail.get(k) for k in TICKET_FIELDS} if row["target"] == "servicenow" else None
    return out


def _is_open(state: Any, active: Any = None) -> bool:
    if active is not None and str(active).lower() in ("true", "false"):
        return str(active).lower() == "true"
    return str(state or "").strip().lower() not in CLOSED_STATES


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def target_config(settings: Any, target: str) -> dict[str, Any]:
    if target not in TARGETS:
        raise HandoffError(400, f"target must be one of {', '.join(TARGETS)}")
    cfg = settings.handoff.get(target)
    return cfg if isinstance(cfg, dict) else {}


def is_configured(target: str, cfg: dict[str, Any] | None) -> bool:
    cfg = cfg or {}
    if cfg.get("enabled") is False:
        return False
    if target == "servicenow":
        return bool(cfg.get("instance") or cfg.get("url")) and bool(
            cfg.get("token") or (cfg.get("username") and cfg.get("password")))
    if target == "teams":
        return bool(cfg.get("webhook_url"))
    return False


def targets(settings: Any) -> list[dict[str, Any]]:
    """Which hand-off targets are configured (no secrets)."""
    sn = target_config(settings, "servicenow")
    teams = target_config(settings, "teams")
    sn_ok, teams_ok = is_configured("servicenow", sn), is_configured("teams", teams)
    host = urlsplit(instance_url(sn.get("instance") or sn.get("url"))).hostname if sn_ok else None
    teams_host = urlsplit(str(teams.get("webhook_url") or "")).hostname if teams_ok else None
    return [
        {"target": "servicenow", "title": "ServiceNow incident", "action": "Create ticket", "configured": sn_ok,
         "detail": (f"{host}, table {sn.get('table') or 'incident'}" if sn_ok
                    else "Not configured: an admin adds it on the Integrations page")},
        {"target": "teams", "title": "Microsoft Teams", "action": "Post to Teams", "configured": teams_ok,
         "detail": (f"Webhook on {teams_host}" if teams_ok
                    else "Not configured: an admin adds it on the Integrations page")},
    ]


def _priority(cfg: dict[str, Any], sev: str) -> tuple[int, int]:
    custom = cfg.get("priority_map") or {}
    entry = custom.get(sev) if isinstance(custom, dict) else None
    if isinstance(entry, dict):
        try:
            return int(entry.get("impact")), int(entry.get("urgency"))
        except (TypeError, ValueError):
            pass
    return DEFAULT_PRIORITY_MAP.get(sev, (3, 3))


def check_webhook_url(url: str) -> tuple[str, str, str, bool]:
    """(origin, path?query, host, known host) of a Teams webhook URL, or HandoffError. Never echoes the URL."""
    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError:
        raise HandoffError(400, "The Teams webhook URL is not a valid URL") from None
    if parts.scheme != "https" or not parts.hostname:
        raise HandoffError(400, "The Teams webhook URL must be an https:// URL")
    if parts.username or parts.password:
        raise HandoffError(400, "The Teams webhook URL must not contain a user name or password")
    if not parts.path or parts.path == "/":
        raise HandoffError(400, "The Teams webhook URL has no path; copy the whole URL Teams gave you")
    host = parts.hostname.lower()
    known = any(host.endswith(h) if h.startswith(".") else host == h for h in TEAMS_HOSTS)
    origin = f"https://{parts.hostname}" + (f":{port}" if port else "")
    return origin, parts.path + (f"?{parts.query}" if parts.query else ""), host, known


def validate_target(target: str, cfg: dict[str, Any]) -> list[str]:
    """Shape checks before a target is saved. Returns warnings; raises HandoffError on bad input."""
    warnings: list[str] = []
    if target == "servicenow":
        if not instance_url(cfg.get("instance") or cfg.get("url")):
            warnings.append("instance is empty (its environment variable is not set?)")
        if not _TABLE_RE.match(str(cfg.get("table") or "incident")):
            raise HandoffError(400, "table must be a table name such as incident")
        for key in ("assignment_group_map", "priority_map"):
            if cfg.get(key) is not None and not isinstance(cfg.get(key), dict):
                raise HandoffError(400, f"{key} must be a JSON object")
        for sev, entry in (cfg.get("priority_map") or {}).items():
            try:
                ok = all(1 <= int(entry[k]) <= 3 for k in ("impact", "urgency"))
            except (KeyError, TypeError, ValueError):
                ok = False
            if not ok:
                raise HandoffError(400, f"priority_map.{sev} needs impact and urgency between 1 and 3")
        if not (cfg.get("token") or (cfg.get("username") and cfg.get("password"))):
            warnings.append("No credentials yet: set username and password, or token")
    elif target == "teams":
        if cfg.get("webhook_url"):
            _, _, host, known = check_webhook_url(cfg["webhook_url"])
            if not known:
                warnings.append(f"{host} is not a Teams or Power Automate webhook host; check the URL")
        else:
            warnings.append("webhook_url is empty (its environment variable is not set?)")
    return warnings


# ---------------------------------------------------------------------------
# Clients
# ---------------------------------------------------------------------------


class ServiceNowTickets:
    """Creates and reads tickets in one table. No update, no delete, no other table."""

    def __init__(self, cfg: dict[str, Any]):
        self.instance = instance_url(cfg.get("instance") or cfg.get("url"))
        if not self.instance:
            raise HandoffError(400, "ServiceNow hand-off: instance is not set")
        self.table = str(cfg.get("table") or "incident")
        if not _TABLE_RE.match(self.table):
            raise HandoffError(400, f"ServiceNow hand-off: invalid table name {self.table!r}")
        headers, auth = auth_from_config(cfg)
        if not headers and auth is None:
            raise HandoffError(400, "ServiceNow hand-off: set username and password, or token")
        try:
            # the only POST this session may send: create a record in the ticket table
            self.http = HttpSession(cfg, product="ServiceNow", base_url=self.instance, headers=headers, auth=auth,
                                    read_only_posts=(rf"/api/now/table/{self.table}",),
                                    auth_hint="check username/password or OAuth token")
        except ConnectorError as exc:
            raise HandoffError(400, str(exc)) from None

    def record_url(self, sys_id: str) -> str:
        return f"{self.instance}/{self.table}.do?sys_id={sys_id}"

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            data = self.http.get_json("/api/now/table/sys_user", params={"sysparm_limit": "1",
                                                                        "sysparm_fields": "sys_id"})
            if not isinstance(data, dict) or not isinstance(data.get("result"), list):
                raise ConnectorError("ServiceNow returned an unexpected response (no 'result' list)")
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        return ConnectionStatus(ok=True, latency_ms=(time.perf_counter() - t0) * 1000,
                                detail=f"ServiceNow {self.instance}: signed in (read sys_user). Tickets go to the "
                                       f"{self.table} table; the right to create them (itil) is checked on the "
                                       "first hand-off. Nothing was created.")

    def create(self, payload: dict[str, Any]) -> dict[str, Any]:
        params = {"sysparm_display_value": "true", "sysparm_exclude_reference_link": "true",
                  "sysparm_fields": ",".join(TICKET_FIELDS)}
        try:
            data = self.http.json(self.http.post(f"/api/now/table/{self.table}", params=params, json=payload))
        except ConnectorError as exc:
            raise HandoffError(502, str(exc)) from None
        row = data.get("result") if isinstance(data, dict) else None
        if not isinstance(row, dict) or not row.get("sys_id"):
            raise HandoffError(502, "ServiceNow did not return the new ticket")
        return row

    def get(self, sys_id: str) -> dict[str, Any] | None:
        if not _SYS_ID_RE.match(sys_id or ""):
            raise HandoffError(400, "invalid sys_id")
        params = {"sysparm_display_value": "true", "sysparm_exclude_reference_link": "true",
                  "sysparm_fields": ",".join(TICKET_FIELDS)}
        try:
            resp = self.http.get(f"/api/now/table/{self.table}/{sys_id}", params=params, check=False)
            if resp.status_code == 404:
                return None
            self.http.raise_for_status(resp)
            data = self.http.json(resp)
        except ConnectorError as exc:
            raise HandoffError(502, str(exc)) from None
        row = data.get("result") if isinstance(data, dict) else None
        return row if isinstance(row, dict) else None

    def close(self) -> None:
        self.http.close()


class TeamsWebhook:
    """Posts one message to one webhook URL. The URL is a secret: it never appears in messages."""

    def __init__(self, cfg: dict[str, Any]):
        url = str(cfg.get("webhook_url") or "").strip()
        if not url:
            raise HandoffError(400, "Teams hand-off: webhook_url is not set")
        self.origin, self.target, self.host, self.known = check_webhook_url(url)
        parts = urlsplit(url)
        secrets = {url, parts.path, parts.query, *[v for v in re.findall(r"=([^&]{8,})", parts.query)]}
        session_cfg = {k: v for k, v in cfg.items() if k in ("timeout_seconds", "proxy", "verify_tls", "ca_bundle",
                                                            "trust_env")}
        self.http = HttpSession(session_cfg, product="Teams webhook", base_url=self.origin, secrets=secrets,
                                read_only_posts=(re.escape(parts.path),), auth_hint="the webhook URL was refused")

    def test_connection(self) -> ConnectionStatus:
        note = ("" if self.known else f" {self.host} is not a known Teams or Power Automate webhook host; check it "
                                      "is the URL Teams gave you.")
        return ConnectionStatus(ok=True, detail=f"Webhook URL looks valid (https, host {self.host}).{note} Nothing "
                                                "was posted; the first hand-off posts the card.")

    def post(self, card: dict[str, Any]) -> int:
        try:
            resp = self.http.post(self.target, json=card)
        except ConnectorError as exc:
            raise HandoffError(502, str(exc)) from None
        return resp.status_code

    def close(self) -> None:
        self.http.close()


def test_target(target: str, cfg: dict[str, Any]) -> ConnectionStatus:
    """Read-only check of a hand-off target: ServiceNow reads one sys_user row; Teams only checks the URL."""
    try:
        client = ServiceNowTickets(cfg) if target == "servicenow" else TeamsWebhook(cfg)
    except HandoffError as exc:
        return ConnectionStatus(ok=False, detail=str(exc))
    try:
        return client.test_connection()
    finally:
        client.close()


# ---------------------------------------------------------------------------
# Content
# ---------------------------------------------------------------------------


def _first_sentence(text: str, limit: int = 200) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return re.split(r"(?<=[.!?])\s", text)[0].rstrip(".")[:limit]


def _cited(guide: dict[str, Any]) -> list[str]:
    ids: list[str] = []
    for h in guide.get("hypotheses") or []:
        ids += [str(e) for e in h.get("evidence") or []]
    ids += [str(s["source"]) for s in guide.get("resolution_steps") or [] if s.get("source")]
    for text in [guide.get("probable_root_cause") or "", *(guide.get("fix_rationale") or [])]:
        for bracket in re.findall(r"\[([^\]]+)\]", text):
            ids += [p.strip() for p in bracket.split(",") if _ID_RE.fullmatch(p.strip())]
        ids += re.findall(r"\blog:\d+\b", text)
    ids += [str(s) for s in guide.get("sources") or []]
    return list(dict.fromkeys(i for i in ids if i))


def build_content(engine: Any, cluster_id: str) -> dict[str, Any]:
    """Everything a hand-off says, from the cluster detail and its guide (already masked at ingest)."""
    d = engine.cluster_detail(cluster_id, ensure_guide=True)
    c = d["cluster"]
    g = d.get("guide") or {}
    service = str(c.get("service") or "unknown")
    sev = str(d.get("severity") or g.get("severity") or c.get("severity") or "P4")
    summary = str(g.get("summary") or c.get("template") or "")
    if summary.lower().startswith(f"{service.lower()}:"):
        summary = summary[len(service) + 1:]
    app = d.get("app") or {}
    client = app.get("client") or ""
    if not client and hasattr(engine, "service_client"):
        try:
            client = engine.service_client(service)
        except Exception:  # noqa: BLE001 - the client is a nice-to-have
            client = ""
    conf = g.get("confidence") or {}
    label = SEVERITY_LABELS.get(sev, "")
    ui = str(getattr(engine.settings, "ui_url", "") or "").rstrip("/")
    return {
        "cluster_id": cluster_id,
        "title": f"[{sev} {label}] {service}: {_first_sentence(summary)}".strip()[:SHORT_DESCRIPTION_MAX],
        "severity": sev, "severity_label": label,
        "category": str(g.get("category") or c.get("category") or ""),
        "service": service, "client": str(client or ""), "owner_team": str(app.get("owner_team") or ""),
        "root_cause": str(g.get("probable_root_cause") or ""),
        "confidence": {"band": conf.get("band"), "score": conf.get("score")},
        "impact": re.sub(r"^\s*if nothing is done:\s*", "",
                         str(g.get("impact_summary") or (d.get("impact") or {}).get("summary") or ""), flags=re.I),
        "fix_rationale": [str(r) for r in g.get("fix_rationale") or []],
        "steps": [{"step": s.get("step"), "type": s.get("type"), "action": s.get("action"), "source": s.get("source")}
                  for s in g.get("resolution_steps") or []],
        "verification": str(g.get("verification") or ""),
        "evidence": _cited(g),
        "handoff_note": str(g.get("handoff_note") or ""),
        "events": c.get("count"), "first_seen": c.get("first_seen_str"), "last_seen": c.get("last_seen_str"),
        "ui_url": f"{ui}/guide?cluster={cluster_id}" if ui else "",
    }


def _confidence_text(content: dict[str, Any]) -> str:
    conf = content["confidence"]
    if not conf.get("band"):
        return "not rated"
    score = conf.get("score")
    return f"{conf['band']} ({score:.2f})" if isinstance(score, (int, float)) else str(conf["band"])


def _step_lines(content: dict[str, Any]) -> list[str]:
    lines = []
    for i, s in enumerate(content["steps"], 1):
        src = f" (source: {s['source']})" if s.get("source") else ""
        lines.append(f"{s.get('step') or i}. [{s.get('type') or 'step'}] {s.get('action') or ''}{src}")
    return lines


def ticket_text(content: dict[str, Any], *, include_note: bool = True) -> str:
    """The plain-text body of a hand-off (the ticket description, and the preview)."""
    who = content["service"] + (f" (owner: {content['owner_team']})" if content["owner_team"] else "")
    parts = [
        f"Diagnosis hand-off from the {PRODUCT}.",
        DIAGNOSIS_ONLY,
        "",
        f"Severity:    {content['severity']} {content['severity_label']}",
        f"Category:    {content['category'] or '-'}",
        f"Service:     {who}",
        f"Client:      {content['client'] or '-'}",
        f"Confidence:  {_confidence_text(content)}",
    ]
    if content.get("events"):
        parts.append(f"Seen:        {content['events']} events, {content['first_seen']} to {content['last_seen']}")
    parts += ["", "PROBABLE ROOT CAUSE", content["root_cause"] or "-", "",
              "IMPACT IF NOTHING IS DONE", content["impact"] or "-"]
    if content["fix_rationale"]:
        parts += ["", "WHY THIS FIX"] + [f"- {r}" for r in content["fix_rationale"]]
    parts += ["", f"RESOLUTION STEPS — {HUMAN_ONLY}"] + (_step_lines(content) or ["-"])
    if content["verification"]:
        parts += ["", "VERIFICATION", content["verification"]]
    parts += ["", "CITED EVIDENCE", ", ".join(content["evidence"]) or "-"]
    if include_note and content["handoff_note"]:
        parts += ["", "HAND-OFF NOTE", content["handoff_note"]]
    if content["ui_url"]:
        parts += ["", f"Open in the analyzer: {content['ui_url']}"]
    return "\n".join(parts)


def servicenow_payload(content: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    impact, urgency = _priority(cfg, content["severity"])
    description = ticket_text(content, include_note=False)
    if len(description) > DESCRIPTION_MAX:
        description = description[: DESCRIPTION_MAX - 40].rstrip() + "\n... (shortened; see the analyzer)"
    payload: dict[str, Any] = {
        "short_description": content["title"],
        "description": description,
        "impact": str(impact),
        "urgency": str(urgency),
        "category": SN_CATEGORY.get(content["category"], "software"),
        "correlation_id": f"ela:{content['cluster_id']}",
        "correlation_display": "TCS Error Log Analyzer",
    }
    if content["handoff_note"]:
        payload["work_notes"] = (f"Hand-off note from the analyzer ({DIAGNOSIS_ONLY.lower()}):\n\n"
                                 f"{content['handoff_note']}")
    group_map = cfg.get("assignment_group_map") or {}
    group = (group_map.get(content["owner_team"]) if isinstance(group_map, dict) else None) \
        or cfg.get("assignment_group")
    if group:
        payload["assignment_group"] = str(group)
    if cfg.get("caller_id"):
        payload["caller_id"] = str(cfg["caller_id"])
    if cfg.get("set_cmdb_ci", True) and content["service"] not in ("", "unknown"):
        payload["cmdb_ci"] = content["service"]
    return payload


def _section(title: str, text: str) -> list[dict[str, Any]]:
    if not text:
        return []
    return [{"type": "TextBlock", "text": title, "weight": "Bolder", "wrap": True, "spacing": "Medium"},
            {"type": "TextBlock", "text": text[:3000], "wrap": True, "spacing": "Small"}]


def teams_card(content: dict[str, Any], ticket: dict[str, Any] | None = None) -> dict[str, Any]:
    """A Teams message with one Adaptive Card (works with Workflows and incoming webhooks)."""
    facts = [{"title": "Severity", "value": f"{content['severity']} {content['severity_label']}"},
             {"title": "Category", "value": content["category"] or "-"},
             {"title": "Service", "value": content["service"] + (f" (owner: {content['owner_team']})"
                                                                 if content["owner_team"] else "")},
             {"title": "Confidence", "value": _confidence_text(content)}]
    if content["client"]:
        facts.insert(3, {"title": "Client", "value": content["client"]})
    if ticket and ticket.get("ref"):
        facts.append({"title": "ServiceNow", "value": str(ticket["ref"])})
    body: list[dict[str, Any]] = [
        {"type": "TextBlock", "text": content["title"], "weight": "Bolder", "size": "Medium", "wrap": True},
        {"type": "TextBlock", "text": DIAGNOSIS_ONLY, "isSubtle": True, "wrap": True, "spacing": "None"},
        {"type": "FactSet", "facts": facts},
        *_section("Probable root cause", content["root_cause"]),
        *_section("If nothing is done", content["impact"]),
        *_section("Why this fix", "\n".join(f"- {r}" for r in content["fix_rationale"])),
        {"type": "TextBlock", "text": f"Resolution steps — {HUMAN_ONLY}", "weight": "Bolder", "color": "Attention",
         "wrap": True, "spacing": "Medium"},
        {"type": "TextBlock", "text": "\n".join(_step_lines(content)) or "-", "wrap": True, "spacing": "Small"},
        *_section("Cited evidence", ", ".join(content["evidence"])),
    ]
    actions: list[dict[str, Any]] = []
    if content["ui_url"]:
        actions.append({"type": "Action.OpenUrl", "title": "Open in the analyzer", "url": content["ui_url"]})
    if ticket and ticket.get("url"):
        actions.append({"type": "Action.OpenUrl", "title": f"Open {ticket.get('ref') or 'ticket'}",
                        "url": ticket["url"]})
    if content["handoff_note"]:
        actions.append({"type": "Action.ShowCard", "title": "Hand-off note", "card": {
            "type": "AdaptiveCard",
            "body": [{"type": "TextBlock", "text": content["handoff_note"][:6000], "wrap": True,
                      "fontType": "Monospace", "size": "Small"}]}})
    card = {"$schema": "http://adaptivecards.io/schemas/adaptive-card.json", "type": "AdaptiveCard",
            "version": "1.4", "msteams": {"width": "Full"}, "body": body, "actions": actions}
    return {"type": "message", "attachments": [{"contentType": "application/vnd.microsoft.card.adaptive",
                                                "contentUrl": None, "content": card}]}


# ---------------------------------------------------------------------------
# Preview, send, history
# ---------------------------------------------------------------------------


def _latest_ticket(engine: Any, cluster_id: str, open_only: bool = False) -> dict[str, Any] | None:
    ensure_table(engine.store)
    for row in engine.store.query("SELECT * FROM handoffs WHERE cluster_id = ? AND target = 'servicenow' "
                                  "ORDER BY ts DESC, id DESC", (cluster_id,)):
        if not open_only or _is_open(row["status"], json.loads(row.get("detail") or "{}").get("active")):
            return row
    return None


def preview(engine: Any, cluster_id: str, target: str) -> dict[str, Any]:
    """Exactly what ``send`` would send. Sends nothing."""
    cfg = target_config(engine.settings, target)
    content = build_content(engine, cluster_id)
    out: dict[str, Any] = {"target": target, "configured": is_configured(target, cfg), "title": content["title"],
                           "text": ticket_text(content), "content": content,
                           "notice": "Nothing is sent until a person presses Send. The analyzer only creates a "
                                     "ticket or posts a message; it never runs any of the steps."}
    if target == "servicenow":
        instance = instance_url(cfg.get("instance") or cfg.get("url")) or "https://<instance>.service-now.com"
        out["endpoint"] = f"POST {instance}/api/now/table/{cfg.get('table') or 'incident'}"
        out["payload"] = servicenow_payload(content, cfg)
        existing = _latest_ticket(engine, cluster_id, open_only=True)
        out["existing"] = _row_out(existing) if existing else None
    else:
        host = None
        if cfg.get("webhook_url"):
            try:
                host = check_webhook_url(cfg["webhook_url"])[2]
            except HandoffError:
                host = None
        out["endpoint"] = f"POST Teams webhook on {host}" if host else "POST Teams webhook (not configured)"
        latest = _latest_ticket(engine, cluster_id)
        out["payload"] = teams_card(content, latest)
        out["existing"] = None
    return out


def _ticket_detail(row: dict[str, Any]) -> dict[str, Any]:
    return {k: (row.get(k) if not isinstance(row.get(k), dict) else row[k].get("display_value"))
            for k in TICKET_FIELDS}


def send(engine: Any, cluster_id: str, target: str, user: str, force: bool = False) -> dict[str, Any]:
    """Create the ticket or post the message. Called only from the API, by a person."""
    ensure_table(engine.store)
    cfg = target_config(engine.settings, target)
    if not is_configured(target, cfg):
        raise HandoffError(400, f"The {target} hand-off is not configured; an admin adds it on the Integrations page")
    content = build_content(engine, cluster_id)
    secrets = collect_secrets(cfg) | ({str(cfg.get("webhook_url"))} if cfg.get("webhook_url") else set())
    try:
        if target == "servicenow":
            return _send_servicenow(engine, cluster_id, cfg, content, user, force)
        return _send_teams(engine, cluster_id, cfg, content, user)
    except HandoffError as exc:
        raise HandoffError(exc.status, scrub(str(exc), secrets)) from None


def _send_servicenow(engine: Any, cluster_id: str, cfg: dict[str, Any], content: dict[str, Any], user: str,
                     force: bool) -> dict[str, Any]:
    client = ServiceNowTickets(cfg)
    try:
        if not force:
            for row in engine.store.query("SELECT * FROM handoffs WHERE cluster_id = ? AND target = 'servicenow' "
                                          "ORDER BY ts DESC, id DESC", (cluster_id,)):
                detail = json.loads(row.get("detail") or "{}")
                if not _is_open(row["status"], detail.get("active")) or not detail.get("sys_id"):
                    continue
                live = client.get(str(detail["sys_id"]))
                if live is None:
                    _update_row(engine, row["id"], "deleted", {**detail, "active": "false"})
                    continue
                live_detail = _ticket_detail(live)
                _update_row(engine, row["id"], str(live_detail.get("state") or row["status"]), live_detail)
                if _is_open(live_detail.get("state"), live_detail.get("active")):
                    return {"target": "servicenow", "result": "existing", "created": False, "handoff_id": row["id"],
                            "number": live_detail.get("number") or row["ref"], "sys_id": detail["sys_id"],
                            "url": row["url"], "state": live_detail.get("state"),
                            "message": f"{row['ref']} is still open; it was not created again (send with "
                                       "force: true to create another ticket)."}
        payload = servicenow_payload(content, cfg)
        created = client.create(payload)
    finally:
        client.close()
    detail = _ticket_detail(created)
    sys_id, number = str(detail.get("sys_id")), str(detail.get("number") or "")
    url = client.record_url(sys_id)
    state = str(detail.get("state") or "New")
    hid = _record(engine, cluster_id, "servicenow", number, url, state, user, payload, detail)
    return {"target": "servicenow", "result": "created", "created": True, "handoff_id": hid, "number": number,
            "sys_id": sys_id, "url": url, "state": state}


def _send_teams(engine: Any, cluster_id: str, cfg: dict[str, Any], content: dict[str, Any],
                user: str) -> dict[str, Any]:
    card = teams_card(content, _latest_ticket(engine, cluster_id))
    client = TeamsWebhook(cfg)
    try:
        code = client.post(card)
    finally:
        client.close()
    hid = _record(engine, cluster_id, "teams", None, None, "posted", user, card, {"http_status": code})
    return {"target": "teams", "result": "posted", "created": True, "handoff_id": hid}


def _update_row(engine: Any, row_id: int, status: str, detail: dict[str, Any]) -> None:
    engine.store.execute("UPDATE handoffs SET status = ?, detail = ? WHERE id = ?",
                         (status, json.dumps(detail, default=str), row_id))


def history(engine: Any, cluster_id: str, refresh: bool = False) -> list[dict[str, Any]]:
    """Earlier hand-offs of a cluster; ``refresh`` reads ServiceNow tickets back (GET by sys_id)."""
    ensure_table(engine.store)
    rows = engine.store.query("SELECT * FROM handoffs WHERE cluster_id = ? ORDER BY ts DESC, id DESC", (cluster_id,))
    errors: dict[int, str] = {}
    sn_rows = [r for r in rows if r["target"] == "servicenow" and json.loads(r.get("detail") or "{}").get("sys_id")]
    if refresh and sn_rows:
        cfg = target_config(engine.settings, "servicenow")
        secrets = collect_secrets(cfg)
        client = None
        try:
            client = ServiceNowTickets(cfg) if is_configured("servicenow", cfg) else None
            for row in sn_rows:
                if client is None:
                    errors[row["id"]] = "The ServiceNow hand-off is not configured"
                    continue
                detail = json.loads(row.get("detail") or "{}")
                try:
                    live = client.get(str(detail["sys_id"]))
                except HandoffError as exc:
                    errors[row["id"]] = scrub(str(exc), secrets)
                    continue
                if live is None:
                    _update_row(engine, row["id"], "deleted", {**detail, "active": "false"})
                else:
                    live_detail = _ticket_detail(live)
                    _update_row(engine, row["id"], str(live_detail.get("state") or row["status"]), live_detail)
        except HandoffError as exc:
            for row in sn_rows:
                errors[row["id"]] = scrub(str(exc), secrets)
        finally:
            if client is not None:
                client.close()
        rows = engine.store.query("SELECT * FROM handoffs WHERE cluster_id = ? ORDER BY ts DESC, id DESC",
                                  (cluster_id,))
    out = []
    for row in rows:
        item = _row_out(row)
        if row["id"] in errors:
            item["refresh_error"] = errors[row["id"]]
        out.append(item)
    return out
