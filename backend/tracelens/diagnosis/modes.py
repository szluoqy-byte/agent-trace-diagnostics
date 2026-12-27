"""Workbench diagnosis modes and their ordered engine membership."""

from typing import Literal

DiagnosisMode = Literal["fast", "standard", "deep", "trajdebug", "agentdebugx", "chief", "dual", "dual_chief"]
DEFAULT_MODE: DiagnosisMode = "standard"
LEGACY_DEFAULT_MODE: DiagnosisMode = "trajdebug"
ENGINE_LABELS = {"trajdebug": "TrajDebug-S", "agentdebugx": "AgentDebugX-S", "chief": "CHIEF-S"}
MODE_ENGINES: dict[DiagnosisMode, tuple[str, ...]] = {
    "fast": ("agentdebugx",),
    "standard": ("agentdebugx", "chief"),
    "deep": ("trajdebug", "agentdebugx", "chief"),
    "trajdebug": ("trajdebug",),
    "agentdebugx": ("agentdebugx",),
    "chief": ("chief",),
    "dual": ("trajdebug", "agentdebugx"),
    "dual_chief": ("trajdebug", "agentdebugx", "chief"),
}
