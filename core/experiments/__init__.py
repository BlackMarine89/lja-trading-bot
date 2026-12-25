"""Jarvis Experiment Framework — shadow-mode strategy evolution."""

from core.experiments.experiment_manager import on_candidate_evaluated, on_position_closed
from core.experiments.experiment_registry import Experiment, ExperimentStatus, get_registry

__all__ = [
    "Experiment",
    "ExperimentStatus",
    "get_registry",
    "on_candidate_evaluated",
    "on_position_closed",
]
