"""MCP log source (``type: mcp``): use any MCP server tool as a read-only log source, so products
that ship an MCP server (Splunk MCP Server, Elastic Agent Builder, Grafana MCP for Loki, Datadog, ...)
plug in by configuration.

Config::

    transport: stdio                     # stdio | http (streamable HTTP)
    command: python                      # stdio: server command, args, env, cwd
    args: [-m, my_log_mcp_server]
    env: {LOG_API_TOKEN: ${LOG_API_TOKEN}}
    url: https://mcp.example.com/mcp     # http: endpoint, headers (+ auth block), verify_tls, ca_bundle
    headers: {Authorization: "Bearer ${MCP_TOKEN}"}
    tool: search_logs                    # the tool to call
    arguments: {query: "{query}", start: "{start_iso}", end: "{end_iso}", limit: "{max_rows}"}
    results_path: results                # where the list is in the tool result
    field_map: {timestamp: ts, level: severity, service: app, message: msg}
    line_field: null                     # or parse a raw line field
    default_query: ""                    # / query_parts: same as the http source

The tool result is read from ``structuredContent``, else from text content parsed as JSON, else
from text lines parsed as log lines. Each call opens a short-lived session (a fresh ``asyncio`` loop
in the calling thread, or in a helper thread if that thread already runs a loop), so it is safe to
call from worker threads. Only ``tools/list`` and ``tools/call`` of the configured tool are used;
choosing a read-only tool is part of the configuration.
"""

from __future__ import annotations

import asyncio
import copy
import json
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable, TypeVar

from error_log_analyzer.connectors._common import (
    SafeDescribeMixin, build_query_string, collect_secrets, display_url, iso_ms, render_template, scrub,
    template_context,
)
from error_log_analyzer.connectors._http import register_secrets, tls_verify
from error_log_analyzer.connectors.base import ConnectorError, LogSource
from error_log_analyzer.connectors.generic_http import ResultMapper, auth_block
from error_log_analyzer.connectors.registry import register
from error_log_analyzer.models import ConnectionStatus, LogEvent, LogQuery

T = TypeVar("T")
CLIENT_NAME = "tcs-error-log-analyzer"
CLIENT_VERSION = "0.1"


def _leaf(exc: BaseException) -> BaseException:
    """First non-group exception inside (nested) exception groups raised by anyio task groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def run_sync(factory: Callable[[], Awaitable[T]]) -> T:
    """Run a coroutine to completion from synchronous code, in any thread."""
    async def runner() -> T:
        return await factory()

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(runner())
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix="mcp-source") as pool:
        return pool.submit(asyncio.run, runner()).result()


@register("mcp")
class McpSource(SafeDescribeMixin, LogSource):
    def __init__(self, name: str, config: dict[str, Any]):
        super().__init__(name, config)
        self.transport = str(config.get("transport") or ("stdio" if config.get("command") else "http")).lower()
        if self.transport in ("streamable-http", "streamable_http", "https"):
            self.transport = "http"
        if self.transport not in ("stdio", "http"):
            raise ConnectorError(f"MCP source '{name}': transport must be stdio or http")
        self.tool = str(config.get("tool") or "")
        if not self.tool:
            raise ConnectorError(f"MCP source '{name}': 'tool' is required")
        if self.transport == "stdio" and not config.get("command"):
            raise ConnectorError(f"MCP source '{name}': stdio transport needs 'command'")
        if self.transport == "http" and not str(config.get("url") or "").startswith(("http://", "https://")):
            raise ConnectorError(f"MCP source '{name}': http transport needs an http(s) 'url'")
        self.arguments = config.get("arguments") or {}
        self.mapper = ResultMapper(config, "mcp")
        self.query_parts = config.get("query_parts") or None
        self.default_query = str(config.get("default_query") or "")
        self.secrets = collect_secrets(config)
        if self.transport == "http":
            headers, _auth = auth_block(config)
            self.headers = {**{str(k): str(v) for k, v in (config.get("headers") or {}).items()}, **headers}
            for v in self.headers.values():
                parts = v.split(None, 1)
                if len(parts) == 2:
                    self.secrets.add(parts[1])
            if _auth is not None:
                raise ConnectorError(f"MCP source '{name}': use a bearer/header token for http transport")
        else:
            self.headers = {}
        self.secrets = {s for s in self.secrets if len(s) >= 4}
        register_secrets(self.secrets)

    # -- arguments ------------------------------------------------------------

    def build_arguments(self, query: LogQuery) -> dict[str, Any]:
        ctx = template_context(query, build_query_string(query, self.query_parts, self.default_query))
        args = render_template(copy.deepcopy(self.arguments), ctx)
        if not isinstance(args, dict):
            raise ConnectorError(f"MCP source '{self.name}': arguments must be a mapping")
        return args

    def _server_label(self) -> str:
        if self.transport == "http":
            return display_url(str(self.config.get("url")))
        return Path(str(self.config.get("command"))).name

    def render_query(self, query: LogQuery) -> str:
        args = self.build_arguments(query)
        text = (f"MCP tool {self.tool} via {self.transport} ({self._server_label()})\n"
                f"{json.dumps(args, indent=2, default=str)}\n"
                f"-- time range: {iso_ms(query.start)} to {iso_ms(query.end)}, max_rows={query.max_rows}")
        return scrub(text, self.secrets)

    # -- session --------------------------------------------------------------

    @asynccontextmanager
    async def _client(self) -> AsyncIterator[Any]:
        from mcp import Client, Implementation

        info = Implementation(name=CLIENT_NAME, version=CLIENT_VERSION)
        if self.transport == "stdio":
            from mcp import StdioServerParameters

            params = StdioServerParameters(
                command=str(self.config["command"]),
                args=[str(a) for a in self.config.get("args") or []],
                env={str(k): str(v) for k, v in (self.config.get("env") or {}).items()} or None,
                cwd=self.config.get("cwd") or None,
            )
            async with Client(params, read_timeout_seconds=self.timeout, client_info=info, cache=None) as client:
                yield client
        else:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client

            async with httpx2.AsyncClient(headers=self.headers, verify=tls_verify(self.config),
                                          timeout=httpx2.Timeout(self.timeout),
                                          trust_env=bool(self.config.get("trust_env", True))) as http_client:
                transport = streamable_http_client(str(self.config["url"]), http_client=http_client)
                async with Client(transport, read_timeout_seconds=self.timeout, client_info=info,
                                  cache=None) as client:
                    yield client

    def _run(self, work: Callable[[Any], Awaitable[T]]) -> T:
        async def job() -> T:
            import anyio
            with anyio.fail_after(self.timeout):
                async with self._client() as client:
                    return await work(client)

        try:
            return run_sync(job)
        except ConnectorError:
            raise
        except BaseException as exc:  # noqa: BLE001 - map every failure (incl. exception groups) to ConnectorError
            leaf = _leaf(exc)
            if isinstance(leaf, ConnectorError):
                raise leaf from None
            if isinstance(leaf, KeyboardInterrupt):
                raise
            if isinstance(leaf, TimeoutError):
                msg = f"MCP server timed out after {self.timeout:g}s ({self._server_label()})"
            elif isinstance(leaf, FileNotFoundError):
                msg = f"MCP server command not found: {self._server_label()}"
            else:
                msg = f"MCP source '{self.name}' failed: {type(leaf).__name__}: {str(leaf)[:200]}"
            raise ConnectorError(scrub(msg, self.secrets)) from None

    # -- fetching -------------------------------------------------------------

    def _fetch(self, query: LogQuery) -> list[LogEvent]:
        args = self.build_arguments(query)

        async def call(client: Any) -> Any:
            return await client.call_tool(self.tool, args)

        result = self._run(call)
        data = self._result_data(result)
        pairs = self.mapper.events(self.mapper.items(data))
        return self.mapper.finish(pairs, query)

    def _result_data(self, result: Any) -> Any:
        texts = [getattr(c, "text", "") for c in (getattr(result, "content", None) or [])
                 if getattr(c, "type", "") == "text"]
        if getattr(result, "is_error", False):
            reason = " ".join(texts).strip()[:200] or "no details"
            raise ConnectorError(scrub(f"MCP tool '{self.tool}' returned an error: {reason}", self.secrets))
        structured = getattr(result, "structured_content", None)
        if structured is not None:
            return structured
        if len(texts) > 1:
            parsed = []
            for t in texts:
                try:
                    parsed.append(json.loads(t))
                except ValueError:
                    parsed.append(t)
            if all(isinstance(p, dict) for p in parsed):
                return parsed
            texts = ["\n".join(t if isinstance(t, str) else json.dumps(t) for t in parsed)]
        text = texts[0] if texts else ""
        try:
            return json.loads(text)
        except ValueError:
            return text

    # -- status ---------------------------------------------------------------

    def list_tools(self) -> tuple[list[str], str]:
        async def work(client: Any) -> tuple[list[str], str]:
            names: list[str] = []
            cursor = None
            for _ in range(20):
                page = await client.list_tools(cursor=cursor)
                names.extend(t.name for t in page.tools)
                cursor = page.next_cursor
                if not cursor:
                    break
            server = client.server_info
            label = f"{server.name} {server.version or ''}".strip() if server is not None else "MCP server"
            return names, label

        return self._run(work)

    def test_connection(self) -> ConnectionStatus:
        t0 = time.perf_counter()
        try:
            names, label = self.list_tools()
        except ConnectorError as exc:
            return ConnectionStatus(ok=False, detail=str(exc), latency_ms=(time.perf_counter() - t0) * 1000)
        latency = (time.perf_counter() - t0) * 1000
        if self.tool not in names:
            shown = ", ".join(sorted(names)[:15]) or "none"
            return ConnectionStatus(ok=False, latency_ms=latency,
                                    detail=f"{label}: tool '{self.tool}' not found (tools: {shown})")
        return ConnectionStatus(ok=True, latency_ms=latency,
                                detail=f"{label}: {len(names)} tool(s); '{self.tool}' available")
