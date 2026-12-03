---
name: autonomous-orch
description: Multi-agent DAG orchestration with deterministic verification gates, automated error recovery, circuit breaking, and checkpoint resumption around Claude Code and ECC.
---

# Autonomous Multi-Agent Orchestration

Use this skill when a task decomposes into parallelizable subtasks that require deterministic build/test verification and automated error recovery.

## Architecture

- **DAG Scheduler (`orchestration/orchestrator.py`)**: Topologically validates dependencies, fans out ready tasks via `ThreadPoolExecutor`, and propagates upstream failures cleanly.
- **Pluggable Runners (`orchestration/runners.py`)**: `ClaudeCodeRunner` invokes headless `claude -p --output-format json` sessions with ECC agent context; `SubprocessVerifyRunner` executes deterministic verification gates.
- **Self-Healing Recovery**: Failed verification output (`exit_code`, `stderr`, `stdout`) is packaged into a targeted diagnostic prompt for `pytorch-build-resolver` / `recovery-verifier` with exponential backoff and a fail-closed `CircuitBreaker`.
- **Adversarial Review Dedup (`dedup_findings`)**: Merges multi-dimension review findings on normalized code evidence and blocks on unverified `CRITICAL`/`HIGH` issues.
- **Checkpointing (`StateStore`)**: Writes per-node checkpoints and JSONL audit trails to `.orch-state/` so runs can resume via `--resume`.

## Example

```bash
python -m orchestration.cli --workflow orchestration/examples/carbonsched_workflow.json --dry-run
```
