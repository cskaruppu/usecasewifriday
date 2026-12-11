"""Template mining with Drain3: thousands of lines collapse into a few hundred patterns.

One miner per service, so similar messages from different applications stay apart.
Drain cluster ids are mapped to stable, human-friendly ids (``tpl-0042``) kept in
the store, and the miner state is snapshotted to disk so ids survive restarts.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from drain3 import TemplateMiner
from drain3.file_persistence import FilePersistence
from drain3.masking import MaskingInstruction
from drain3.template_miner_config import TemplateMinerConfig

from error_log_analyzer.store import Store

# Variable parts Drain should treat as parameters. PII placeholders (<EMAIL>, <IP>...) are
# already in the text from the masking stage and stay as constant tokens.
MASKING = [
    MaskingInstruction(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b", "UUID"),
    MaskingInstruction(r"\b[0-9a-f]{16,64}\b", "HEX"),
    MaskingInstruction(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?Z?\b", "TIMESTAMP"),
    MaskingInstruction(r"(?<![\w.])[-+]?\d+(?:\.\d+)?(?=ms\b|s\b|MB\b|KB\b|GB\b|%)", "NUM"),
    MaskingInstruction(r"(?<![\w.<-])[-+]?\d+(?:\.\d+)?(?![\w.])", "NUM"),
]


def _config() -> TemplateMinerConfig:
    cfg = TemplateMinerConfig()
    cfg.drain_sim_th = 0.45
    cfg.drain_depth = 4
    cfg.drain_max_children = 100
    cfg.drain_max_clusters = 2000
    cfg.masking_instructions = MASKING
    cfg.mask_prefix = "<"
    cfg.mask_suffix = ">"
    cfg.parametrize_numeric_tokens = True
    cfg.snapshot_interval_minutes = 1
    cfg.snapshot_compress_state = True
    cfg.drain_extra_delimiters = []
    return cfg


@dataclass
class ClusterAssignment:
    cluster_id: str
    template: str
    change: str  # "cluster_created" | "cluster_template_changed" | "none"


class ClusterEngine:
    def __init__(self, store: Store, state_dir: Path):
        self.store = store
        self.state_dir = Path(state_dir) / "drain"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._miners: dict[str, TemplateMiner] = {}
        self._ids: dict[tuple[str, int], str] = {
            (r["service"], r["drain_id"]): r["cluster_id"] for r in store.query("SELECT * FROM template_ids")}
        self._next = 1 + max([int(cid.split("-")[1]) for cid in self._ids.values()] or [0])
        self._lock = threading.Lock()

    def _miner(self, service: str) -> TemplateMiner:
        miner = self._miners.get(service)
        if miner is None:
            safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in service) or "unknown"
            persistence = FilePersistence(str(self.state_dir / f"{safe}.drain"))
            miner = TemplateMiner(persistence, _config())
            self._miners[service] = miner
        return miner

    @staticmethod
    def text_for(message: str) -> str:
        first = message.strip().splitlines()[0] if message.strip() else message
        return first[:600]

    def add(self, service: str, message: str) -> ClusterAssignment:
        with self._lock:
            result = self._miner(service).add_log_message(self.text_for(message))
            key = (service, int(result["cluster_id"]))
            cluster_id = self._ids.get(key)
            if cluster_id is None:
                cluster_id = f"tpl-{self._next:04d}"
                self._next += 1
                self._ids[key] = cluster_id
                self.store.execute("INSERT OR REPLACE INTO template_ids(service, drain_id, cluster_id) VALUES (?,?,?)",
                                   (service, key[1], cluster_id))
            return ClusterAssignment(cluster_id, result["template_mined"], result["change_type"])

    def match(self, service: str, message: str) -> str | None:
        """Find the template for a message without learning from it."""
        with self._lock:
            cluster = self._miner(service).match(self.text_for(message), full_search_strategy="fallback")
            if cluster is None:
                return None
            return self._ids.get((service, cluster.cluster_id))

    def reset(self) -> None:
        with self._lock:
            self._miners.clear()
            self._ids.clear()
            self._next = 1
            for f in self.state_dir.glob("*.drain"):
                f.unlink(missing_ok=True)
