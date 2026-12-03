"""Core data models for the autonomous multi-agent orchestration engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class TaskStatus(str, Enum):
    """Lifecycle states of a DAG task node."""

    PENDING = "pending"
    RUNNING = "running"
    VERIFYING = "verifying"
    RECOVERING = "recovering"
    COMPLETED = "completed"
    FAILED = "failed"
    TRIPPED = "tripped"


@dataclass(frozen=True)
class AgentSpec:
    """Configuration for a specialized ECC subagent invocation."""

    role: str
    agent_name: str = "coder"
    model: str = "sonnet"
    allowed_tools: tuple[str, ...] = ("Read", "Edit", "Write", "Bash", "Grep", "Glob")
    timeout_s: int = 300
    system_prompt_path: str | None = None


@dataclass
class TaskNode:
    """Single unit of work in an orchestration DAG."""

    id: str
    description: str
    prompt: str
    agent: AgentSpec
    depends_on: tuple[str, ...] = ()
    verify_commands: tuple[str, ...] = ()
    recovery_agent: str = "pytorch-build-resolver"
    max_retries: int = 2
    workspace_dir: str = "."
    require_review: bool = False


@dataclass
class AgentResult:
    """Structured output returned by an AgentRunner."""

    success: bool
    output: str
    exit_code: int = 0
    duration_s: float = 0.0
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class VerificationResult:
    """Outcome of a deterministic verification command."""

    command: str
    passed: bool
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    duration_s: float = 0.0


@dataclass
class RecoveryAttempt:
    """Record of an automated error-recovery cycle."""

    attempt: int
    failed_command: str
    diagnostic_summary: str
    recovery_agent: str
    recovery_succeeded: bool
    verified_after: bool


@dataclass
class Finding:
    """Adversarial review finding across code/security/domain dimensions."""

    title: str
    severity: str  # CRITICAL | HIGH | MEDIUM | LOW
    file: str
    evidence: str
    line: int | None = None
    proof: str = ""
    fix: str = ""
    dimensions: tuple[str, ...] = ()
    verified: bool = True


@dataclass
class ReviewVerdict:
    """Aggregated multi-dimension review gate result."""

    verdict: str  # APPROVE | CHANGES_REQUESTED
    blocking: list[Finding] = field(default_factory=list)
    advisory: list[Finding] = field(default_factory=list)
    failed_dimensions: list[str] = field(default_factory=list)


@dataclass
class NodeExecutionRecord:
    """Serializable execution trace for a single TaskNode."""

    node_id: str
    status: TaskStatus
    attempts: int = 0
    verifications: list[dict[str, Any]] = field(default_factory=list)
    recoveries: list[dict[str, Any]] = field(default_factory=list)
    last_error: str | None = None
    output_preview: str = ""
    duration_s: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        return data


@dataclass
class WorkflowReport:
    """Final orchestration summary across the DAG."""

    run_id: str
    succeeded: bool
    circuit_tripped: bool
    completed_nodes: list[str]
    failed_nodes: list[str]
    total_recoveries: int
    duration_s: float
    records: dict[str, NodeExecutionRecord]
    review: ReviewVerdict | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "succeeded": self.succeeded,
            "circuit_tripped": self.circuit_tripped,
            "completed_nodes": self.completed_nodes,
            "failed_nodes": self.failed_nodes,
            "total_recoveries": self.total_recoveries,
            "duration_s": round(self.duration_s, 3),
            "records": {k: v.to_dict() for k, v in self.records.items()},
            "review": asdict(self.review) if self.review else None,
        }
