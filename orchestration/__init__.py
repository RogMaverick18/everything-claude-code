"""Autonomous multi-agent orchestration engine extending Everything Claude Code (ECC)."""

from .models import (
    AgentResult,
    AgentSpec,
    Finding,
    RecoveryAttempt,
    ReviewVerdict,
    TaskNode,
    TaskStatus,
    VerificationResult,
    WorkflowReport,
)
from .orchestrator import AutonomousOrchestrator, CircuitBreaker, StateStore, dedup_findings
from .runners import AgentRunner, ClaudeCodeRunner, DryRunRunner, SubprocessVerifyRunner, VerifyRunner

__all__ = [
    "AgentResult",
    "AgentRunner",
    "AgentSpec",
    "AutonomousOrchestrator",
    "CircuitBreaker",
    "ClaudeCodeRunner",
    "DryRunRunner",
    "Finding",
    "RecoveryAttempt",
    "ReviewVerdict",
    "StateStore",
    "SubprocessVerifyRunner",
    "TaskNode",
    "TaskStatus",
    "VerificationResult",
    "VerifyRunner",
    "WorkflowReport",
    "dedup_findings",
]
