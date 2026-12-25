"""Experiment registry — register, enable/disable, persist experiment definitions."""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

import config

_REPO = Path(__file__).resolve().parents[2]
REGISTRY_PATH = _REPO / "data" / "experiments" / "registry.json"


class ExperimentStatus(str, Enum):
    DRAFT = "DRAFT"
    SHADOW = "SHADOW"
    CANDIDATE = "CANDIDATE"
    LIVE = "LIVE"
    DEPRECATED = "DEPRECATED"


@dataclass
class Experiment:
    id: str
    name: str
    description: str
    version: str = "1.0.0"
    author: str = "system"
    enabled: bool = True
    shadow_only: bool = True
    created_at: float = field(default_factory=time.time)
    promoted: bool = False
    hypothesis: str = ""
    target_metrics: dict[str, Any] = field(default_factory=dict)
    status: str = ExperimentStatus.SHADOW.value
    evaluator_key: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> Experiment:
        return cls(
            id=str(raw.get("id") or ""),
            name=str(raw.get("name") or ""),
            description=str(raw.get("description") or ""),
            version=str(raw.get("version") or "1.0.0"),
            author=str(raw.get("author") or "system"),
            enabled=bool(raw.get("enabled", True)),
            shadow_only=bool(raw.get("shadow_only", True)),
            created_at=float(raw.get("created_at") or time.time()),
            promoted=bool(raw.get("promoted", False)),
            hypothesis=str(raw.get("hypothesis") or ""),
            target_metrics=dict(raw.get("target_metrics") or {}),
            status=str(raw.get("status") or ExperimentStatus.SHADOW.value),
            evaluator_key=str(raw.get("evaluator_key") or raw.get("id") or ""),
        )


def _default_experiments() -> list[Experiment]:
    return [
        Experiment(
            id="EXP-001",
            name="Hard Gate RR>=1.5",
            description="Reject candidates when planned RR below 1.5",
            hypothesis="Structural RR gate reduces hard stops without killing winners",
            evaluator_key="EXP-001",
            target_metrics={"min_pf_gain": 0.15, "max_hs_rate": 0.20},
        ),
        Experiment(
            id="EXP-002",
            name="Adaptive Exec Gate",
            description="Strategy-adaptive exec_quality thresholds",
            hypothesis="Adaptive exec gate improves PF vs flat 0.70",
            evaluator_key="EXP-002",
            target_metrics={"min_pf_gain": 0.10},
        ),
        Experiment(
            id="EXP-003",
            name="Breakout Router",
            description="Only allow breakout-classified setups (ema_sep, cont, adx)",
            hypothesis="Breakout alpha from discovery audit generalizes",
            evaluator_key="EXP-003",
            target_metrics={"min_pf_gain": 0.15, "min_expectancy": 0.0},
        ),
        Experiment(
            id="EXP-004",
            name="Remove Consensus",
            description="Block CONSENSUS strategy lane entirely",
            hypothesis="Consensus adds complexity without PF lift",
            evaluator_key="EXP-004",
            target_metrics={"min_pf_gain": 0.05},
        ),
        Experiment(
            id="EXP-005",
            name="Conservative Position Sizing",
            description="Shadow sizing multiplier 0.75 vs baseline 1.0",
            hypothesis="Lower exposure reduces drawdown with acceptable opportunity cost",
            evaluator_key="EXP-005",
            target_metrics={"max_dd_reduction": 0.10},
        ),
    ]


class ExperimentRegistry:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or REGISTRY_PATH
        self._experiments: dict[str, Experiment] = {}
        self.load()

    def load(self) -> None:
        if self.path.is_file():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                items = raw.get("experiments") if isinstance(raw, dict) else raw
                if isinstance(items, list):
                    for item in items:
                        if isinstance(item, dict) and item.get("id"):
                            exp = Experiment.from_dict(item)
                            self._experiments[exp.id] = exp
                    return
            except Exception:
                pass
        for exp in _default_experiments():
            self._experiments[exp.id] = exp
        self.save()

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "updated_at": time.time(),
            "experiments": [e.to_dict() for e in sorted(self._experiments.values(), key=lambda x: x.id)],
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def list_all(self) -> list[Experiment]:
        return sorted(self._experiments.values(), key=lambda x: x.id)

    def list_enabled(self) -> list[Experiment]:
        if not bool(getattr(config, "ENABLE_EXPERIMENT_ENGINE", False)):
            return []
        return [e for e in self.list_all() if e.enabled and e.status != ExperimentStatus.DEPRECATED.value]

    def get(self, exp_id: str) -> Experiment | None:
        return self._experiments.get(exp_id)

    def register(self, experiment: Experiment) -> None:
        self._experiments[experiment.id] = experiment
        self.save()

    def enable(self, exp_id: str, enabled: bool = True) -> bool:
        exp = self._experiments.get(exp_id)
        if not exp:
            return False
        exp.enabled = enabled
        self.save()
        return True

    def set_status(self, exp_id: str, status: ExperimentStatus | str) -> bool:
        exp = self._experiments.get(exp_id)
        if not exp:
            return False
        exp.status = status.value if isinstance(status, ExperimentStatus) else str(status)
        if exp.status == ExperimentStatus.LIVE.value:
            exp.promoted = True
            exp.shadow_only = False
        self.save()
        return True


_registry: ExperimentRegistry | None = None


def get_registry() -> ExperimentRegistry:
    global _registry
    if _registry is None:
        _registry = ExperimentRegistry()
    return _registry
