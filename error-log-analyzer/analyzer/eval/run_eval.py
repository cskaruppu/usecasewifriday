"""Scenario evaluation: does each injected fault get the right category, runbook, incident and confidence?

    python eval/run_eval.py                 # all scenarios, evidence mode, writes eval/report.md
    python eval/run_eval.py --llm           # use the LLM from LLM_* environment variables

Each scenario runs alone in a fresh engine over a 60-minute synthetic batch (seeded, so the
run is repeatable). Caveat, stated in the report too: the scenarios, runbooks and labelled
templates were written by the same team, so this checks the pipeline end to end; it does not
prove accuracy on a client's real logs. Run the same harness on a labelled sample of real
incidents before relying on the numbers.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from error_log_analyzer.agent.evidence import cited_ids  # noqa: E402
from error_log_analyzer.config import LLMConfig, Settings  # noqa: E402
from error_log_analyzer.demo.generator import generate_batch  # noqa: E402
from error_log_analyzer.demo.scenarios import SCENARIOS  # noqa: E402
from error_log_analyzer.engine import Engine  # noqa: E402
from error_log_analyzer.pipeline.parse import parse_lines  # noqa: E402

END = datetime(2026, 12, 11, 14, 32, tzinfo=timezone.utc)


def _scenarios():
    return list(SCENARIOS.values()) if isinstance(SCENARIOS, dict) else list(SCENARIOS)


def run_one(sc, llm: bool) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="ela-eval-"))
    try:
        settings = Settings.model_validate({
            "state_dir": str(tmp / "state"),
            "engine": {"clock": "data", "guide_delay_seconds": 0,
                       "labelled_templates": str(ROOT / "data" / "labelled_templates.csv")},
            "knowledge": [{"name": "local", "type": "local", "kb_dir": str(ROOT / "data" / "kb"),
                           "incidents_file": str(ROOT / "data" / "incidents.json"),
                           "apps_file": str(ROOT / "data" / "apps.yaml")}],
            "llm": LLMConfig(provider=os.environ.get("LLM_PROVIDER", "none"), model=os.environ.get("LLM_MODEL", ""),
                             api_base=os.environ.get("LLM_API_BASE") or None,
                             api_key=os.environ.get("LLM_API_KEY") or None).model_dump() if llm else {},
        })
        engine = Engine(settings)
        lines = generate_batch(60, END, [(sc.id, None)], deploy_at_minute=30, immediate_at_minute=30, seed=11, rate=2.0)
        events = []
        for service, items in lines.items():
            text = [ln for item in items for ln in item.render().splitlines()]
            events += parse_lines(text, default_service=service, source=f"eval:{service}", source_type="file")
        t0 = time.perf_counter()
        engine.ingest(events, guide_delay=0)
        engine.drain_queue(timeout=600)
        # the scenario's headline template: in its service, matching one of its signatures, most events
        rows = [r for r in engine.list_clusters(window_minutes=24 * 60) if r["service"] == sc.service]
        sigs = [s.lower() for s in sc.signatures]
        matching = [r for r in rows if any(s[:40] in r["template"].lower() for s in sigs)] if sigs else []
        target = max(matching or rows, key=lambda r: r["count"], default=None)
        if target is None:
            return {"id": sc.id, "error": "no error template found"}
        d = engine.cluster_detail(target["cluster_id"])
        g = d["guide"]
        pack, _ = engine.build_evidence(target["cluster_id"])
        valid = pack.citation_ids()
        why = g.get("fix_rationale") or []
        expected_kb = set(sc.kb_ids)
        cited = set(g["sources"]) | {s["source"] for s in g["resolution_steps"] if s.get("source")}
        out = {
            "id": sc.id, "service": sc.service, "template": target["template"][:70],
            "category_expected": sc.category, "category": g["category"],
            "category_ok": g["category"] == sc.category,
            "kb_expected": ", ".join(sorted(expected_kb)) or "none",
            "kb_ok": bool(expected_kb & cited) if expected_kb else not any(c.startswith("KB-") for c in g["sources"]),
            "incident_ok": (bool(set(sc.incident_ids) & {i["id"] for i in d["incidents"]})
                            if sc.incident_ids else None),
            "score": g["confidence"]["score"], "band": g["confidence"]["band"],
            "band_ok": (g["confidence"]["band"] == "low") if not expected_kb else g["confidence"]["band"] != "low",
            "new_since_deploy": d["new_since_deploy"], "deploy_expected": sc.trigger == "deploy",
            "why_ok": bool(why) and all(cited_ids(r, valid) for r in why), "why_n": len(why),
            "impact_ok": bool(d.get("impact") and g.get("impact_summary") == d["impact"]["summary"]),
            "seconds": round(time.perf_counter() - t0, 2), "generated_by": g["generated_by"],
        }
        engine.store.close()
        return out
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated scenario ids")
    ap.add_argument("--out", default=str(ROOT / "eval" / "report.md"))
    args = ap.parse_args()
    wanted = {s for s in args.only.split(",") if s}
    results = [run_one(sc, args.llm) for sc in _scenarios() if not wanted or sc.id in wanted]
    ok = [r for r in results if "error" not in r]

    def rate(key):
        vals = [r[key] for r in ok if r[key] is not None]
        return f"{sum(vals)}/{len(vals)}" if vals else "n/a"

    lines = ["# Scenario evaluation", "",
             f"Mode: {'LLM' if args.llm else 'evidence (no LLM)'} · {len(results)} scenarios · "
             f"generated {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC", "",
             "> The scenarios, runbooks and labelled templates come from the same synthetic corpus, so this checks "
             "the pipeline end to end. It is not a measure of accuracy on real client logs: run it on a labelled "
             "sample of real incidents for that.", "",
             f"* Category correct: **{rate('category_ok')}**",
             f"* Expected runbook cited (or, with no runbook, none cited): **{rate('kb_ok')}**",
             f"* Expected past incident retrieved: **{rate('incident_ok')}**",
             f"* Confidence band appropriate (low when no runbook exists, otherwise medium or high): "
             f"**{rate('band_ok')}**",
             f"* Every \"why this fix\" reason cites a real log line, KB article, incident or deployment: "
             f"**{rate('why_ok')}**",
             f"* Impact if not fixed computed and attached to the guide: **{rate('impact_ok')}**", "",
             "| Scenario | Expected category | Got | Runbook | Cited | Incident | Confidence | New since deploy "
             "| Reasons cited |",
             "|---|---|---|---|---|---|---|---|---|"]
    yes = {True: "yes", False: "**no**", None: "n/a"}
    for r in results:
        if "error" in r:
            lines.append(f"| {r['id']} | | | | **{r['error']}** | | | | |")
            continue
        lines.append(f"| {r['id']} | {r['category_expected']} | {r['category']}{'' if r['category_ok'] else ' ✗'} | "
                     f"{r['kb_expected']} | {yes[r['kb_ok']]} | {yes[r['incident_ok']]} | "
                     f"{r['score']:.2f} {r['band']}{'' if r['band_ok'] else ' ✗'} | "
                     f"{yes[r['new_since_deploy']] if r['deploy_expected'] else 'n/a'} | "
                     f"{yes[r['why_ok']]} ({r['why_n']}) |")
    Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
