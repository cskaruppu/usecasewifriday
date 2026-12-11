"""Command line for the TCS AI-Driven Application Error Log Analyzer.

    python -m logsage demo            live demo: generator writes logs, analyzer polls them, UI on :8501
    python -m logsage demo --docker   same, but logs go to Splunk, Elasticsearch and Loki (docker compose up first)
    python -m logsage sample          sample-data demo: analyze a fixed 90-minute batch, no generator
    python -m logsage api | ui | mcp  run one component
    python -m logsage check           test every configured source and knowledge provider
    python -m logsage set-password USER
"""

from __future__ import annotations

import argparse
import getpass
import os
import signal
import subprocess
import sys
import time
import webbrowser
from pathlib import Path

from logsage import PRODUCT_NAME

PKG_ROOT = Path(__file__).resolve().parent.parent
CONFIGS = {"demo": "config/demo-files.yaml", "docker": "config/demo-docker.yaml", "sample": "config/sample.yaml"}
DEMO_USERS = [("viewer", "viewer"), ("engineer", "engineer"), ("sre", "sre"), ("km", "knowledge_manager"),
              ("admin", "admin")]


def _env(config: str) -> dict[str, str]:
    env = dict(os.environ)
    env["LOGSAGE_CONFIG"] = str((PKG_ROOT / config).resolve()) if not Path(config).is_absolute() else config
    env.setdefault("PYTHONUTF8", "1")  # Windows consoles
    return env


def _wait_http(url: str, seconds: float = 60) -> bool:
    import httpx

    deadline = time.time() + seconds
    while time.time() < deadline:
        try:
            if httpx.get(url, timeout=2).status_code < 500:
                return True
        except Exception:  # noqa: BLE001
            pass
        time.sleep(0.5)
    return False


def _run_stack(config: str, *, generator_args: list[str] | None, open_browser: bool, api_port: int, ui_port: int,
               reset: bool) -> int:
    from logsage.config import load_settings

    env = _env(config)
    settings = load_settings(env["LOGSAGE_CONFIG"])
    if reset:
        import shutil

        shutil.rmtree(settings.state_path, ignore_errors=True)
        settings.state_path.mkdir(parents=True, exist_ok=True)
    env["LOGSAGE_API"] = f"http://127.0.0.1:{api_port}"
    py = sys.executable
    procs: list[tuple[str, subprocess.Popen]] = []
    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        if generator_args is not None:
            procs.append(("generator", subprocess.Popen([py, "-m", "logsage.demo.generator", *generator_args],
                                                        cwd=PKG_ROOT, env=env, creationflags=flags)))
            _wait_http("http://127.0.0.1:8765/status", 30)
        procs.append(("api", subprocess.Popen([py, "-m", "uvicorn", "logsage.api.main:app_factory", "--factory",
                                               "--host", "127.0.0.1", "--port", str(api_port), "--log-level", "warning"],
                                              cwd=PKG_ROOT, env=env, creationflags=flags)))
        if not _wait_http(f"http://127.0.0.1:{api_port}/health", 90):
            print("The API did not start; see the messages above.", file=sys.stderr)
            return 1
        procs.append(("ui", subprocess.Popen([py, "-m", "streamlit", "run", str(PKG_ROOT / "logsage" / "ui" / "app.py"),
                                              "--server.port", str(ui_port), "--server.headless", "true",
                                              "--browser.gatherUsageStats", "false"],
                                             cwd=PKG_ROOT, env=env, creationflags=flags)))
        _wait_http(f"http://127.0.0.1:{ui_port}/_stcore/health", 60)
        url = f"http://localhost:{ui_port}"
        print(f"\n  {PRODUCT_NAME} is running\n")
        print(f"  UI      {url}")
        print(f"  API     http://127.0.0.1:{api_port}/docs")
        if generator_args is not None:
            print("  Demo    generator control on http://127.0.0.1:8765/status")
        print(f"  Config  {env['LOGSAGE_CONFIG']}")
        print(f"  LLM     {settings.llm.model if settings.llm.enabled else 'none (evidence mode, fully offline)'}")
        print("\n  Demo sign-ins (user / password): " + ", ".join(f"{u} / {u}-demo" for u, _ in DEMO_USERS))
        print("  Press Ctrl+C to stop.\n")
        if open_browser:
            webbrowser.open(url)
        while True:
            for name, p in procs:
                if p.poll() is not None:
                    print(f"{name} exited with code {p.returncode}; stopping.", file=sys.stderr)
                    return p.returncode or 1
            time.sleep(1)
    except KeyboardInterrupt:
        return 0
    finally:
        for _, p in reversed(procs):
            if p.poll() is None:
                if os.name == "nt":
                    p.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    p.terminate()
        for _, p in procs:
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()


def cmd_check(config: str | None) -> int:
    from logsage.engine import Engine
    from logsage.config import load_settings

    settings = load_settings(config)
    print(f"{PRODUCT_NAME}: checking {settings.config_path}")
    engine = Engine(settings)
    ok = True
    for name, err in engine.source_errors.items():
        ok = False
        print(f"  [FAIL] {name}: could not be built: {err}")
    for name, src in engine.sources.items():
        st = src.test_connection()
        ok &= st.ok
        print(f"  [{'ok' if st.ok else 'FAIL'}] {src.type}:{name}  {st.detail}")
    for p in engine.providers:
        st = p.test_connection()
        ok &= st.ok
        print(f"  [{'ok' if st.ok else 'FAIL'}] knowledge {p.type}:{p.name}  {st.detail}")
    print(f"  Knowledge loaded: {len(engine.articles)} KB articles, {len(engine.incidents)} incidents, "
          f"{len(engine.apps)} apps")
    print(f"  LLM: {engine.llm.label}")
    if settings.llm.enabled:
        try:
            r = engine.llm.complete([{"role": "user", "content": "Reply with OK."}], purpose="check", max_tokens=5)
            print(f"  [ok] LLM replied: {r.text.strip()[:40]}")
        except Exception as exc:  # noqa: BLE001
            ok = False
            print(f"  [FAIL] LLM: {exc}")
    engine.store.close()
    return 0 if ok else 1


def cmd_set_password(username: str, users_file: Path, role: str | None) -> int:
    import yaml

    from logsage.api.auth import ROLES, hash_password

    data = yaml.safe_load(users_file.read_text(encoding="utf-8")) if users_file.exists() else {"users": []}
    users = data.setdefault("users", [])
    entry = next((u for u in users if u["username"] == username), None)
    if entry is None:
        if role not in ROLES:
            print(f"New user: pass --role ({', '.join(ROLES)})", file=sys.stderr)
            return 2
        entry = {"username": username, "role": role, "display_name": username}
        users.append(entry)
    elif role:
        entry["role"] = role
    pw = getpass.getpass(f"New password for {username}: ")
    if len(pw) < 8 or pw != getpass.getpass("Repeat: "):
        print("Passwords must match and be at least 8 characters.", file=sys.stderr)
        return 2
    entry["password_hash"] = hash_password(pw)
    users_file.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    print(f"Saved {username} to {users_file}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="logsage", description=PRODUCT_NAME)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, help_ in (("demo", "live demo with the log generator"), ("sample", "sample-data demo (fixed batch)")):
        p = sub.add_parser(name, help=help_)
        p.add_argument("--config", help="override the config file")
        p.add_argument("--api-port", type=int, default=8100)
        p.add_argument("--ui-port", type=int, default=8501)
        p.add_argument("--no-browser", action="store_true")
        p.add_argument("--keep", action="store_true", help="keep previous state instead of starting clean")
        if name == "demo":
            p.add_argument("--docker", action="store_true", help="send logs to Splunk, Elasticsearch and Loki")
            p.add_argument("--rate", type=float, default=None, help="simulated client requests per second")
    p = sub.add_parser("api", help="run the REST API")
    p.add_argument("--config")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8100)
    p = sub.add_parser("ui", help="run the web UI")
    p.add_argument("--config")
    p.add_argument("--port", type=int, default=8501)
    p = sub.add_parser("mcp", help="run the MCP server (stdio) for AI assistants")
    p = sub.add_parser("check", help="test sources, knowledge providers and the LLM")
    p.add_argument("--config")
    p = sub.add_parser("set-password", help="add a user or change a password in config/users.yaml")
    p.add_argument("username")
    p.add_argument("--role")
    p.add_argument("--users-file", default=str(PKG_ROOT / "config" / "users.yaml"))
    p = sub.add_parser("generate", help="run the demo log generator on its own (pass its options after --)")
    p.add_argument("rest", nargs=argparse.REMAINDER)
    args = ap.parse_args(argv)

    if args.cmd in ("demo", "sample"):
        if args.cmd == "sample":
            config, gen = args.config or CONFIGS["sample"], None
        else:
            config = args.config or CONFIGS["docker" if args.docker else "demo"]
            gen = ["stream", "--control-port", "8765"]
            if args.docker:
                gen += ["--route", "payments-api=elasticsearch", "--route", "order-service=splunk",
                        "--route", "auth-gateway=loki"]
                # same demo defaults as deploy/local/docker-compose.yml; a .env or real variables win
                for key, value in (("SPLUNK_HEC_TOKEN", "11111111-2222-3333-4444-555555555555"),
                                   ("SPLUNK_HEC_URL", "https://127.0.0.1:8088"), ("ELASTIC_USER", "elastic"),
                                   ("ELASTIC_PASSWORD", "Changeme123"), ("ELASTIC_URL", "http://127.0.0.1:9200"),
                                   ("LOKI_URL", "http://127.0.0.1:3100")):
                    os.environ.setdefault(key, value)
            else:
                gen += ["--file-dir", "data/live"]
            if args.rate:
                gen += ["--rate", str(args.rate)]
        return _run_stack(config, generator_args=gen, open_browser=not args.no_browser, api_port=args.api_port,
                          ui_port=args.ui_port, reset=not args.keep)
    if args.cmd == "api":
        import uvicorn

        if args.config:
            os.environ["LOGSAGE_CONFIG"] = args.config
        uvicorn.run("logsage.api.main:app_factory", factory=True, host=args.host, port=args.port)
        return 0
    if args.cmd == "ui":
        env = _env(args.config) if args.config else dict(os.environ)
        return subprocess.call([sys.executable, "-m", "streamlit", "run", str(PKG_ROOT / "logsage" / "ui" / "app.py"),
                                "--server.port", str(args.port)], cwd=PKG_ROOT, env=env)
    if args.cmd == "mcp":
        from logsage.mcp_server import main as mcp_main

        mcp_main()
        return 0
    if args.cmd == "check":
        return cmd_check(args.config)
    if args.cmd == "set-password":
        return cmd_set_password(args.username, Path(args.users_file), args.role)
    if args.cmd == "generate":
        rest = [a for a in args.rest if a != "--"]
        return subprocess.call([sys.executable, "-m", "logsage.demo.generator", *rest], cwd=PKG_ROOT)
    return 2


if __name__ == "__main__":
    sys.exit(main())
