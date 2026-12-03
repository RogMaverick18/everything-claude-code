"""Unit tests for the custom autonomous multi-agent orchestration engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orchestration import (
    AgentResult,
    AgentRunner,
    AgentSpec,
    AutonomousOrchestrator,
    Finding,
    TaskNode,
    TaskStatus,
    VerificationResult,
    VerifyRunner,
    dedup_findings,
)


class ScriptedAgentRunner(AgentRunner):
    """Deterministic fake agent runner recording invocations."""

    def __init__(self, fail_roles: set[str] | None = None) -> None:
        self.fail_roles = fail_roles or set()
        self.calls: list[tuple[str, str]] = []

    def run(self, agent: AgentSpec, prompt: str, workspace_dir: str) -> AgentResult:
        self.calls.append((agent.role, agent.agent_name))
        if agent.role in self.fail_roles:
            return AgentResult(success=False, output="", exit_code=1, error=f"Simulated failure for {agent.role}")
        return AgentResult(success=True, output=f"Completed {agent.role}", exit_code=0)


class SequenceVerifyRunner(VerifyRunner):
    """Returns a scripted sequence of pass/fail verification outcomes per command."""

    def __init__(self, outcomes: dict[str, list[bool]]) -> None:
        self.outcomes = {k: list(v) for k, v in outcomes.items()}
        self.calls: list[str] = []

    def verify(self, command: str, workspace_dir: str, timeout_s: int = 180) -> VerificationResult:
        self.calls.append(command)
        queue = self.outcomes.get(command, [True])
        passed = queue.pop(0) if len(queue) > 1 else queue[0]
        return VerificationResult(
            command=command,
            passed=passed,
            exit_code=0 if passed else 1,
            stdout="ok" if passed else "",
            stderr="" if passed else f"Assertion failed in {command}",
        )


class TestAutonomousOrchestrator(unittest.TestCase):
    def test_dag_cycle_detection(self) -> None:
        spec = AgentSpec(role="Worker")
        nodes = [
            TaskNode(id="a", description="A", prompt="A", agent=spec, depends_on=("b",)),
            TaskNode(id="b", description="B", prompt="B", agent=spec, depends_on=("a",)),
        ]
        with self.assertRaises(ValueError):
            AutonomousOrchestrator.validate_dag(nodes)

    def test_parallel_fanout_and_recovery_success(self) -> None:
        agent_runner = ScriptedAgentRunner()
        verify_runner = SequenceVerifyRunner({"pytest tests/test_core.py": [False, True]})
        nodes = [
            TaskNode(
                id="plan",
                description="Plan architecture",
                prompt="Plan",
                agent=AgentSpec(role="Planner", agent_name="planner"),
            ),
            TaskNode(
                id="implement-a",
                description="Implement module A",
                prompt="Build A",
                agent=AgentSpec(role="ImplA", agent_name="coder"),
                depends_on=("plan",),
                verify_commands=("pytest tests/test_core.py",),
                max_retries=2,
            ),
            TaskNode(
                id="implement-b",
                description="Implement module B",
                prompt="Build B",
                agent=AgentSpec(role="ImplB", agent_name="coder"),
                depends_on=("plan",),
            ),
            TaskNode(
                id="review",
                description="Final review",
                prompt="Review",
                agent=AgentSpec(role="Reviewer", agent_name="code-reviewer"),
                depends_on=("implement-a", "implement-b"),
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            orch = AutonomousOrchestrator(
                agent_runner=agent_runner,
                verify_runner=verify_runner,
                state_dir=Path(tmp),
                max_concurrency=2,
                backoff_base_s=0.0,
            )
            report = orch.run(nodes, run_id="recovery-test")

            self.assertTrue(report.succeeded)
            self.assertFalse(report.circuit_tripped)
            self.assertEqual(report.total_recoveries, 1)
            self.assertEqual(set(report.completed_nodes), {"plan", "implement-a", "implement-b", "review"})
            self.assertIn(("Error Recovery", "pytorch-build-resolver"), agent_runner.calls)
            self.assertTrue((Path(tmp) / "recovery-test.checkpoint.json").is_file())
            self.assertTrue((Path(tmp) / "recovery-test.events.jsonl").is_file())

    def test_circuit_breaker_trips_and_skips_dependents(self) -> None:
        agent_runner = ScriptedAgentRunner()
        verify_runner = SequenceVerifyRunner({"pytest": [False, False, False]})
        nodes = [
            TaskNode(
                id="build",
                description="Build",
                prompt="Build",
                agent=AgentSpec(role="Builder"),
                verify_commands=("pytest",),
                max_retries=2,
            ),
            TaskNode(
                id="deploy",
                description="Deploy",
                prompt="Deploy",
                agent=AgentSpec(role="Deployer"),
                depends_on=("build",),
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            orch = AutonomousOrchestrator(
                agent_runner=agent_runner,
                verify_runner=verify_runner,
                state_dir=Path(tmp),
                circuit_breaker_threshold=2,
                backoff_base_s=0.0,
            )
            report = orch.run(nodes, run_id="breaker-test")

            self.assertFalse(report.succeeded)
            self.assertTrue(report.circuit_tripped)
            self.assertEqual(report.records["build"].status, TaskStatus.TRIPPED)
            self.assertEqual(report.records["deploy"].status, TaskStatus.FAILED)

    def test_checkpoint_resume_skips_completed_nodes(self) -> None:
        agent_runner = ScriptedAgentRunner()
        verify_runner = SequenceVerifyRunner({"check-b": [False]})
        nodes = [
            TaskNode(id="step-1", description="Step 1", prompt="1", agent=AgentSpec(role="S1")),
            TaskNode(
                id="step-2",
                description="Step 2",
                prompt="2",
                agent=AgentSpec(role="S2"),
                depends_on=("step-1",),
                verify_commands=("check-b",),
                max_retries=0,
            ),
        ]

        with tempfile.TemporaryDirectory() as tmp:
            orch = AutonomousOrchestrator(agent_runner, verify_runner, state_dir=tmp, backoff_base_s=0.0)
            first = orch.run(nodes, run_id="resume-run")
            self.assertFalse(first.succeeded)
            self.assertEqual(first.records["step-1"].status, TaskStatus.COMPLETED)

            # Fix verification for second attempt and resume
            agent_runner.calls.clear()
            orch2 = AutonomousOrchestrator(
                agent_runner,
                SequenceVerifyRunner({"check-b": [True]}),
                state_dir=tmp,
                backoff_base_s=0.0,
            )
            second = orch2.run(nodes, run_id="resume-run", resume=True)
            self.assertTrue(second.succeeded)
            self.assertEqual(agent_runner.calls, [("S2", "coder")])

    def test_dedup_findings_merges_evidence_and_fails_closed(self) -> None:
        findings = [
            Finding(
                title="Missing check",
                severity="MEDIUM",
                file="scheduler/webhook.py",
                evidence="if   ci > 0.8:   defer()",
                dimensions=("code-quality",),
            ),
            Finding(
                title="Carbon deferral starvation bug",
                severity="HIGH",
                file="scheduler/webhook.py",
                evidence="if ci > 0.8: defer()",
                proof="All regions rarely exceed 0.8 simultaneously.",
                dimensions=("domain-logic",),
            ),
        ]
        verdict = dedup_findings(findings)
        self.assertEqual(verdict.verdict, "CHANGES_REQUESTED")
        self.assertEqual(len(verdict.blocking), 1)
        self.assertEqual(verdict.blocking[0].severity, "HIGH")
        self.assertEqual(verdict.blocking[0].dimensions, ("code-quality", "domain-logic"))


if __name__ == "__main__":
    unittest.main()
