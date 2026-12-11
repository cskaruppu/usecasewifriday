"""Demo tooling: load the synthetic KB articles and incidents into a ServiceNow Personal Developer
Instance (PDI), so the demo can show the ServiceNow knowledge / incident path.

THIS SCRIPT WRITES TO SERVICENOW. It is separate from the TCS AI-Driven Application Error Log Analyzer
runtime, whose ServiceNow connector only reads (Table API GET). Run it only against your own
developer instance.

    # credentials come from the environment, never from the command line
    set SN_USERNAME=admin
    set SN_PASSWORD=...
    python -m error_log_analyzer.demo.seed_servicenow --instance https://dev12345.service-now.com          # dry run
    python -m error_log_analyzer.demo.seed_servicenow --instance https://dev12345.service-now.com --yes    # create

What it creates (and prints first):
* one ``kb_knowledge`` article per ``data/kb/*.md`` (published, in the knowledge base named by
  ``--knowledge-base``); signatures, apps, tags, category and the local id go in the ``meta`` field
  as ``" | "``-separated tokens (``app:``, ``tag:``, ``category:``, ``id:`` prefixes), which the
  connector reads back;
* one ``cmdb_ci_appl`` record per service named by an incident, if it does not exist yet;
* one resolved ``incident`` per entry in ``data/incidents.json``, with ``Service:``,
  ``Error signature:`` and ``Category:`` lines in the description.
Records that already exist (same title) are skipped, so the script can be re-run.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from error_log_analyzer.config import PROJECT_ROOT
from error_log_analyzer.knowledge.local import parse_kb_markdown
from error_log_analyzer.models import Incident, KBArticle
from error_log_analyzer.pipeline.parse import parse_timestamp

PRODUCT = "TCS AI-Driven Application Error Log Analyzer"
USER_AGENT = "tcs-error-log-analyzer-seed/0.1"
_PDI_RE = re.compile(r"^dev\d+\.service-now\.com$", re.I)
SN_CATEGORY = {"Database": "database", "Network / timeout": "network", "Resource": "hardware"}


# ---------------------------------------------------------------------------
# Markdown -> HTML (just what the KB format uses)
# ---------------------------------------------------------------------------


def _inline(text: str) -> str:
    out = html.escape(text, quote=False)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    return out


def markdown_to_html(md: str) -> str:
    """Headings, numbered/bulleted lists, code blocks and paragraphs."""
    out: list[str] = []
    para: list[str] = []
    list_kind: str | None = None
    in_code = False
    code: list[str] = []

    def flush_para() -> None:
        if para:
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            para.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind:
            out.append(f"</{list_kind}>")
            list_kind = None

    for line in md.splitlines():
        if line.strip().startswith("```"):
            if in_code:
                out.append("<pre>" + html.escape("\n".join(code)) + "</pre>")
                code.clear()
                in_code = False
            else:
                flush_para()
                close_list()
                in_code = True
            continue
        if in_code:
            code.append(line)
            continue
        m_head = re.match(r"^(#{1,6})\s+(.*)$", line)
        m_ol = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        m_ul = re.match(r"^\s*[-*]\s+(.*)$", line)
        if m_head:
            flush_para()
            close_list()
            level = min(6, max(2, len(m_head.group(1))))
            out.append(f"<h{level}>{_inline(m_head.group(2).strip())}</h{level}>")
        elif m_ol or m_ul:
            flush_para()
            kind = "ol" if m_ol else "ul"
            if list_kind != kind:
                close_list()
                out.append(f"<{kind}>")
                list_kind = kind
            out.append("<li>" + _inline((m_ol or m_ul).group(1).strip()) + "</li>")
        elif list_kind and line.startswith("   ") and line.strip() and out[-1].endswith("</li>"):
            out[-1] = out[-1][: -len("</li>")] + " " + _inline(line.strip()) + "</li>"
        elif not line.strip():
            flush_para()
            close_list()
        else:
            close_list()
            para.append(line.strip())
    if in_code:
        out.append("<pre>" + html.escape("\n".join(code)) + "</pre>")
    flush_para()
    close_list()
    return "\n".join(out)


def kb_meta(article: KBArticle) -> str:
    tokens = [f"id:{article.id}"] if article.id else []
    if article.category:
        tokens.append(f"category:{article.category}")
    tokens += [f"app:{a}" for a in article.apps] + [f"tag:{t}" for t in article.tags]
    tokens += [s.replace("|", "/") for s in article.signatures]
    return " | ".join(tokens)


def sn_time(dt: datetime | None) -> str | None:
    """Table API input value for a date/time field (internal format, UTC)."""
    if dt is None:
        return None
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Loading local demo data
# ---------------------------------------------------------------------------


def _resolve(path: str) -> Path:
    p = Path(path)
    return p if p.is_absolute() else (Path.cwd() / p if (Path.cwd() / p).exists() else PROJECT_ROOT / p)


def load_articles(kb_dir: str) -> list[KBArticle]:
    directory = _resolve(kb_dir)
    if not directory.is_dir():
        return []
    out = []
    for path in sorted(directory.glob("*.md")):
        article = parse_kb_markdown(path.read_text(encoding="utf-8"), source="seed")
        if article.id and article.title:
            out.append(article)
    return out


def load_incidents(path: str) -> list[Incident]:
    p = _resolve(path)
    if not p.is_file():
        return []
    rows = json.loads(p.read_text(encoding="utf-8"))
    out = []
    for row in rows:
        for key in ("opened_at", "resolved_at"):
            if row.get(key):
                row[key] = parse_timestamp(row[key])
        out.append(Incident.model_validate(row))
    return out


def article_body_html(article: KBArticle) -> str:
    return markdown_to_html(article.body)


def incident_payload(inc: Incident, *, close_code: str, kb_numbers: dict[str, str],
                     ci_sys_id: str | None) -> dict[str, Any]:
    trailer = [f"Service: {inc.service}"] if inc.service else []
    if inc.error_signature:
        trailer.append(f"Error signature: {inc.error_signature}")
    if inc.category:
        trailer.append(f"Category: {inc.category}")
    trailer.append(f"Local id: {inc.id}")
    refs = [f"{kb_numbers[r]} ({r})" if r in kb_numbers else r for r in inc.kb_refs]
    notes = inc.resolution or "Resolved."
    if refs:
        notes += "\n\nRelated KB: " + ", ".join(refs)
    payload: dict[str, Any] = {
        "short_description": inc.title,
        "description": (inc.description + "\n\n" if inc.description else "") + "\n".join(trailer),
        "category": SN_CATEGORY.get(inc.category, "software"),
        "state": "6",
        "close_code": close_code,
        "close_notes": notes,
    }
    if ci_sys_id:
        payload["cmdb_ci"] = ci_sys_id
    if inc.opened_at:
        payload["opened_at"] = sn_time(inc.opened_at)
    if inc.resolved_at:
        payload["resolved_at"] = sn_time(inc.resolved_at)
    return payload


# ---------------------------------------------------------------------------
# ServiceNow writes (demo only)
# ---------------------------------------------------------------------------


class Seeder:
    def __init__(self, instance: str, client: httpx.Client):
        self.instance = instance
        self.client = client

    def _check(self, resp: httpx.Response, what: str) -> dict[str, Any]:
        if resp.status_code >= 400:
            hint = {401: "check SN_USERNAME / SN_PASSWORD or SN_TOKEN", 403: "the user lacks the role to do this"}
            raise SystemExit(f"ServiceNow returned {resp.status_code} while {what}: "
                             f"{hint.get(resp.status_code, resp.text[:200])}")
        return resp.json().get("result") or {}

    def find(self, table: str, query: str) -> dict[str, Any] | None:
        resp = self.client.get(f"/api/now/table/{table}", params={
            "sysparm_query": query, "sysparm_limit": "1", "sysparm_fields": "sys_id,number,name"})
        rows = self._check(resp, f"reading {table}")
        return rows[0] if isinstance(rows, list) and rows else None

    def create(self, table: str, payload: dict[str, Any]) -> dict[str, Any]:
        resp = self.client.post(f"/api/now/table/{table}", json=payload,
                                params={"sysparm_fields": "sys_id,number,name"})
        return self._check(resp, f"creating a {table} record")


def _q(value: str) -> str:
    return re.sub(r"[\^\r\n]", " ", value)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=f"Seed a ServiceNow developer instance with the {PRODUCT} "
                                             "demo KB articles and incidents (WRITES to ServiceNow).")
    ap.add_argument("--instance", default=os.environ.get("SN_INSTANCE", ""),
                    help="https://devNNNNN.service-now.com (or env SN_INSTANCE)")
    ap.add_argument("--kb-dir", default="data/kb")
    ap.add_argument("--incidents", default="data/incidents.json")
    ap.add_argument("--knowledge-base", default="IT", help="title of the target knowledge base (default IT)")
    ap.add_argument("--close-code", default="Solution provided",
                    help="incident close code valid on your instance (older releases: 'Solved (Permanently)')")
    ap.add_argument("--no-cis", action="store_true", help="do not create cmdb_ci_appl records for services")
    ap.add_argument("--allow-non-pdi", action="store_true",
                    help="allow an instance that is not devNNNNN.service-now.com (not recommended)")
    ap.add_argument("--insecure", action="store_true", help="do not verify TLS (lab proxies only)")
    ap.add_argument("--yes", action="store_true", help="actually create the records (default: dry run)")
    args = ap.parse_args(argv)

    instance = args.instance.strip().rstrip("/")
    if instance and not instance.startswith(("http://", "https://")):
        instance = f"https://{instance}" + ("" if "." in instance else ".service-now.com")
    host = httpx.URL(instance).host if instance else ""
    if not host:
        ap.error("--instance (or SN_INSTANCE) is required")
    if not _PDI_RE.match(host) and not args.allow_non_pdi:
        ap.error(f"{host} does not look like a Personal Developer Instance (devNNNNN.service-now.com); "
                 "pass --allow-non-pdi if you are sure")

    articles = load_articles(args.kb_dir)
    incidents = load_incidents(args.incidents)
    services = sorted({i.service for i in incidents if i.service}) if not args.no_cis else []

    print(f"Target: {instance}  (knowledge base '{args.knowledge_base}')")
    print(f"KB articles to create ({len(articles)}) from {args.kb_dir}:")
    for a in articles:
        print(f"  - {a.id}: {a.title}")
    print(f"Applications (cmdb_ci_appl) to create if missing ({len(services)}): {', '.join(services) or '-'}")
    print(f"Resolved incidents to create ({len(incidents)}) from {args.incidents}:")
    for i in incidents:
        print(f"  - {i.id}: {i.title} [{i.service or 'no service'}]")
    if not args.yes:
        print("\nDry run: nothing was created. Re-run with --yes to create these records.")
        return 0

    user, password, token = os.environ.get("SN_USERNAME"), os.environ.get("SN_PASSWORD"), os.environ.get("SN_TOKEN")
    headers = {"Accept": "application/json", "Content-Type": "application/json", "User-Agent": USER_AGENT}
    auth = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif user and password:
        auth = httpx.BasicAuth(user, password)
    else:
        print("Set SN_USERNAME and SN_PASSWORD (or SN_TOKEN) in the environment.", file=sys.stderr)
        return 2

    with httpx.Client(base_url=instance, headers=headers, auth=auth, timeout=30.0,
                      verify=not args.insecure) as client:
        seeder = Seeder(instance, client)
        kb = seeder.find("kb_knowledge_base", f"title={_q(args.knowledge_base)}")
        if not kb:
            print(f"Knowledge base '{args.knowledge_base}' not found on {host}.", file=sys.stderr)
            return 2
        kb_numbers: dict[str, str] = {}
        created = {"kb": 0, "ci": 0, "incident": 0}
        for a in articles:
            existing = seeder.find("kb_knowledge", f"short_description={_q(a.title)}^kb_knowledge_base={kb['sys_id']}")
            if existing:
                kb_numbers[a.id] = existing.get("number", "")
                print(f"  = KB exists: {existing.get('number')} {a.title}")
                continue
            row = seeder.create("kb_knowledge", {
                "short_description": a.title, "text": article_body_html(a), "meta": kb_meta(a),
                "kb_knowledge_base": kb["sys_id"], "workflow_state": "published"})
            kb_numbers[a.id] = row.get("number", "")
            created["kb"] += 1
            print(f"  + KB {row.get('number')} {a.title}")
        ci_ids: dict[str, str] = {}
        for svc in services:
            existing = seeder.find("cmdb_ci_appl", f"name={_q(svc)}")
            if existing:
                ci_ids[svc] = existing["sys_id"]
                continue
            ci_ids[svc] = seeder.create("cmdb_ci_appl", {"name": svc}).get("sys_id", "")
            created["ci"] += 1
            print(f"  + CI {svc}")
        for inc in incidents:
            if seeder.find("incident", f"short_description={_q(inc.title)}^descriptionLIKELocal id: {_q(inc.id)}"):
                print(f"  = incident exists: {inc.title}")
                continue
            row = seeder.create("incident", incident_payload(inc, close_code=args.close_code, kb_numbers=kb_numbers,
                                                             ci_sys_id=ci_ids.get(inc.service)))
            created["incident"] += 1
            print(f"  + {row.get('number')} {inc.title}")
    print(f"\nCreated {created['kb']} KB articles, {created['ci']} applications, {created['incident']} incidents.")
    print("Note: business rules on some releases overwrite resolved_at with the current time.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
