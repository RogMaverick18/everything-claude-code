"""Autonomous DAG orchestrator with verification gates, error recovery, circuit breaking, and checkpointing."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import asdict
from pathlib import Path
from typing import Iterable

from .models import (
    AgentSpec,
    Finding,
    NodeExecutionRecord,
    RecoveryAttempt,
    ReviewVerdict,
    TaskNode,
    TaskStatus,
    VerificationResult,
    WorkflowReport,
)
from .runners import AgentRunner, VerifyRunner

SEVERITY_RANK = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}


def _normalize_evidence(snippet: str) -> str:
    return re.sub(r"\s+", " ", snippet.strip()).lower()


def dedup_findings(findings: Iterable[Finding]) -> ReviewVerdict:
    """Merge multi-reviewer findings on normalized evidence and fail closed on blockers."""
    merged: dict[str, Finding] = {}
    for item in findings:
        key = f"{item.file}:{_normalize_evidence(item.evidence)}"
        existing = merged.get(key)
        if existing is None:
            merged[key] = item
            continue
        strictest = (
            item.severity
            if SEVERITY_RANK.get(item.severity, 0) > SEVERITY_RANK.get(existing.severity, 0)
            else existing.severity
        )
        dims = tuple(dict.fromkeys((*existing.dimensions, *item.dimensions)))
        merged[key] = Finding(
            title=existing.title if len(existing.title) >= len(item.title) else item.title,
            severity=strictest,
            file=existing.file,
            evidence=existing.evidence,
            line=existing.line or item.line,
            proof=existing.proof or item.proof,
            fix=existing.fix or item.fix,
            dimensions=dims,
            verified=existing.verified and item.verified,
        )

    blocking: list[Finding] = []
    advisory: list[Finding] = []
    for f in merged.values():
        if f.severity in ("CRITICAL", "HIGH") or not f.verified:
            blocking.append(f)
        else:
            advisory.append(f)

    verdict = "CHANGES_REQUESTED" if blocking else "APPROVE"
    return ReviewVerdict(verdict=verdict, blocking=blocking, advisory=advisory)


class CircuitBreaker:
    """Halts autonomous retries when consecutive systemic failures cross threshold."""

    def __init__(self, failure_threshold: int = 3) -> None:
        self.failure_threshold = max(1, failure_threshold)
        self._consecutive_failures = 0
        self._tripped = False
        self._lock = threading.Lock()

    @property
    def tripped(self) -> bool:
        with self._lock:
            return self._tripped

    def record_success(self) -> None:
        with self._lock:
            self._consecutive_failures = 0

    def record_failure(self) -> bool:
        with self._lock:
            self._consecutive_failures += 1
            if self._consecutive_failures >= self.failure_threshold:
                self._tripped = True
            return self._tripped


class StateStore:
    """Persists DAG checkpoints and JSONL audit events for crash-safe resumption."""

    def __init__(self, state_dir: Path, run_id: str) -> None:
        self.state_dir = state_dir
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.state_dir / f"{run_id}.checkpoint.json"
        self.events_path = self.state_dir / f"{run_id}.events.jsonl"
        self._lock = threading.Lock()

    def load_completed(self) -> dict[str, NodeExecutionRecord]:
        if not self.checkpoint_path.is_file():
            return {}
        raw = json.loads(self.checkpoint_path.read_text(encoding="utf-8"))
        restored: dict[str, NodeExecutionRecord] = {}
        for node_id, rec in raw.get("records", {}).items():
            restored[node_id] = NodeExecutionRecord(
                node_id=node_id,
                status=TaskStatus(rec["status"]),
                attempts=rec.get("attempts", 0),
                verifications=rec.get("verifications", []),
                recoveries=rec.get("recoveries", []),
                last_error=rec.get("last_error"),
                output_preview=rec.get("output_preview", ""),
                duration_s=rec.get("duration_s", 0.0),
            )
        return restored

    def save_checkpoint(self, records: dict[str, NodeExecutionRecord]) -> None:
        payload = {"records": {k: v.to_dict() for k, v in records.items()}}
        with self._lock:
            self.checkpoint_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def log_event(self, event_type: str, node_id: str, detail: dict[str, object] | None = None) -> None:
        entry = {
            "ts": round(time.time(), 3),
            "event": event_type,
            "node_id": node_id,
            "detail": detail or {},
        }
        with self._lock:
            with self.events_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry) + "\n")


class AutonomousOrchestrator:
    """DAG workflow engine with bounded parallelism, verification gates, and self-healing recovery."""

    def __init__(
        self,
        agent_runner: AgentRunner,
        verify_runner: VerifyRunner,
        state_dir: str | Path = ".orch-state",
        max_concurrency: int = 3,
        circuit_breaker_threshold: int = 3,
        backoff_base_s: float = 0.5,
    ) -> None:
        self.agent_runner = agent_runner
        self.verify_runner = verify_runner
        self.state_dir = Path(state_dir)
        self.max_concurrency = max(1, max_concurrency)
        self.circuit_breaker = CircuitBreaker(failure_threshold=circuit_breaker_threshold)
        self.backoff_base_s = backoff_base_s

    @staticmethod
    def validate_dag(nodes: list[TaskNode]) -> dict[str, TaskNode]:
        by_id: dict[str, TaskNode] = {}
        for node in nodes:
            if node.id in by_id:
                raise ValueError(f"Duplicate task node id: '{node.id}'")
            by_id[node.id] = node

        for node in nodes:
            for dep in node.depends_on:
                if dep not in by_id:
                    raise ValueError(f"Task '{node.id}' depends on unknown task '{dep}'")

        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(nid: str) -> None:
            if nid in visited:
                return
            if nid in visiting:
                raise ValueError(f"Cycle detected in workflow DAG involving '{nid}'")
            visiting.add(nid)
            for dep in by_id[nid].depends_on:
                dfs(dep)
            visiting.remove(nid)
            visited.add(nid)

        for nid in by_id:
            dfs(nid)
        return by_id

    def _run_verifications(self, node: TaskNode) -> tuple[bool, list[VerificationResult]]:
        results: list[VerificationResult] = []
        for cmd in node.verify_commands:
            res = self.verify_runner.verify(cmd, node.workspace_dir)
            results.append(res)
            if not res.passed:
                return False, results
        return True, results

    def _build_recovery_prompt(self, node: TaskNode, failed: VerificationResult, attempt: int) -> str:
        return (
            f"Automated recovery attempt #{attempt} for task '{node.id}' ({node.description}).\n"
            f"Verification command failed with exit code {failed.exit_code}:\n"
            f"  {failed.command}\n\n"
            f"STDERR:\n{failed.stderr or '(empty)'}\n\n"
            f"STDOUT:\n{failed.stdout or '(empty)'}\n\n"
            "Diagnose the root cause, apply the minimal fix needed to pass verification, "
            "and avoid unrelated refactors."
        )

    def _execute_node(self, node: TaskNode, store: StateStore) -> NodeExecutionRecord:
        started = time.monotonic()
        record = NodeExecutionRecord(node_id=node.id, status=TaskStatus.RUNNING, attempts=1)
        store.log_event("node_started", node.id, {"role": node.agent.role, "agent": node.agent.agent_name})

        if self.circuit_breaker.tripped:
            record.status = TaskStatus.TRIPPED
            record.last_error = "Circuit breaker already tripped before node execution."
            record.duration_s = time.monotonic() - started
            return record

        agent_res = self.agent_runner.run(node.agent, node.prompt, node.workspace_dir)
        record.output_preview = agent_res.output[:500]
        if not agent_res.success:
            record.last_error = agent_res.error or f"Agent exited with code {agent_res.exit_code}"
            tripped = self.circuit_breaker.record_failure()
            record.status = TaskStatus.TRIPPED if tripped else TaskStatus.FAILED
            record.duration_s = time.monotonic() - started
            store.log_event("node_agent_failed", node.id, {"error": record.last_error, "tripped": tripped})
            return record

        # Verification + autonomous recovery loop
        record.status = TaskStatus.VERIFYING
        passed, ver_results = self._run_verifications(node)
        record.verifications.extend(asdict(v) for v in ver_results)

        attempt = 0
        while not passed and attempt < node.max_retries:
            if self.circuit_breaker.tripped:
                record.status = TaskStatus.TRIPPED
                record.last_error = "Circuit breaker tripped during recovery loop."
                record.duration_s = time.monotonic() - started
                return record

            attempt += 1
            record.attempts += 1
            record.status = TaskStatus.RECOVERING
            failed_ver = ver_results[-1]
            store.log_event(
                "recovery_started",
                node.id,
                {"attempt": attempt, "failed_command": failed_ver.command, "exit_code": failed_ver.exit_code},
            )

            if self.backoff_base_s > 0:
                time.sleep(self.backoff_base_s * (2 ** (attempt - 1)))

            recovery_spec = AgentSpec(
                role="Error Recovery",
                agent_name=node.recovery_agent,
                model=node.agent.model,
                allowed_tools=node.agent.allowed_tools,
                timeout_s=node.agent.timeout_s,
            )
            rec_prompt = self._build_recovery_prompt(node, failed_ver, attempt)
            rec_res = self.agent_runner.run(recovery_spec, rec_prompt, node.workspace_dir)

            verified_after = False
            if rec_res.success:
                passed, ver_results = self._run_verifications(node)
                record.verifications.extend(asdict(v) for v in ver_results)
                verified_after = passed

            rec_entry = RecoveryAttempt(
                attempt=attempt,
                failed_command=failed_ver.command,
                diagnostic_summary=(failed_ver.stderr or failed_ver.stdout)[:300],
                recovery_agent=node.recovery_agent,
                recovery_succeeded=rec_res.success,
                verified_after=verified_after,
            )
            record.recoveries.append(asdict(rec_entry))
            store.log_event(
                "recovery_finished",
                node.id,
                {"attempt": attempt, "verified_after": verified_after},
            )

            if not verified_after:
                tripped = self.circuit_breaker.record_failure()
                if tripped:
                    record.status = TaskStatus.TRIPPED
                    record.last_error = f"Circuit breaker tripped after failed recovery attempt #{attempt}."
                    record.duration_s = time.monotonic() - started
                    return record

        if passed:
            self.circuit_breaker.record_success()
            record.status = TaskStatus.COMPLETED
            store.log_event("node_completed", node.id, {"attempts": record.attempts})
        else:
            last_fail = ver_results[-1] if ver_results else None
            record.status = TaskStatus.FAILED
            record.last_error = (
                f"Verification failed after {attempt} recovery attempt(s): "
                f"{last_fail.command if last_fail else 'unknown'}"
            )
            store.log_event("node_failed", node.id, {"error": record.last_error})

        record.duration_s = time.monotonic() - started
        return record

    def run(self, nodes: list[TaskNode], run_id: str = "default", resume: bool = False) -> WorkflowReport:
        t0 = time.monotonic()
        by_id = self.validate_dag(nodes)
        store = StateStore(self.state_dir, run_id)

        records: dict[str, NodeExecutionRecord] = {}
        if resume:
            for nid, rec in store.load_completed().items():
                if nid in by_id and rec.status == TaskStatus.COMPLETED:
                    records[nid] = rec
                    store.log_event("node_resumed_skip", nid)

        pending = {nid for nid in by_id if nid not in records}
        in_flight: dict[Future[NodeExecutionRecord], str] = {}

        with ThreadPoolExecutor(max_workers=self.max_concurrency) as pool:
            while pending or in_flight:
                if not self.circuit_breaker.tripped:
                    ready = [
                        nid
                        for nid in sorted(pending)
                        if all(
                            dep in records and records[dep].status == TaskStatus.COMPLETED
                            for dep in by_id[nid].depends_on
                        )
                    ]
                    for nid in ready:
                        if len(in_flight) >= self.max_concurrency:
                            break
                        # Skip if any dependency failed
                        pending.remove(nid)
                        fut = pool.submit(self._execute_node, by_id[nid], store)
                        in_flight[fut] = nid

                # Check for blocked nodes whose dependencies failed or tripped
                blocked_failed = [
                    nid
                    for nid in list(pending)
                    if any(
                        dep in records and records[dep].status in (TaskStatus.FAILED, TaskStatus.TRIPPED)
                        for dep in by_id[nid].depends_on
                    )
                ]
                for nid in blocked_failed:
                    pending.remove(nid)
                    records[nid] = NodeExecutionRecord(
                        node_id=nid,
                        status=TaskStatus.FAILED,
                        last_error="Skipped because an upstream dependency failed.",
                    )
                    store.save_checkpoint(records)

                if not in_flight:
                    # Either circuit tripped or no runnable nodes left
                    for nid in list(pending):
                        pending.remove(nid)
                        records[nid] = NodeExecutionRecord(
                            node_id=nid,
                            status=TaskStatus.TRIPPED if self.circuit_breaker.tripped else TaskStatus.FAILED,
                            last_error="Halted before execution due to circuit breaker or unmet dependencies.",
                        )
                    store.save_checkpoint(records)
                    break

                done, _ = wait(in_flight.keys(), return_when=FIRST_COMPLETED)
                for fut in done:
                    nid = in_flight.pop(fut)
                    records[nid] = fut.result()
                    store.save_checkpoint(records)

        completed = [nid for nid, r in records.items() if r.status == TaskStatus.COMPLETED]
        failed = [nid for nid, r in records.items() if r.status != TaskStatus.COMPLETED]
        total_recoveries = sum(len(r.recoveries) for r in records.values())

        return WorkflowReport(
            run_id=run_id,
            succeeded=len(failed) == 0 and not self.circuit_breaker.tripped,
            circuit_tripped=self.circuit_breaker.tripped,
            completed_nodes=completed,
            failed_nodes=failed,
            total_recoveries=total_recoveries,
            duration_s=time.monotonic() - t0,
            records=records,
        )
