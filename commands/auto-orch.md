---
description: Execute an autonomous multi-agent DAG workflow with bounded parallelism, deterministic verification gates, automated error recovery, and checkpoint resumability.
argument-hint: "[workflow.json | --preset python-ci] [--resume]"
---

# /auto-orch

Runs the custom Python multi-agent DAG orchestrator (`orchestration/cli.py`) around ECC subagents.

**Input**: $ARGUMENTS

## Execution

```bash
python -m orchestration.cli --preset python-ci --workspace . --run-id local-check
```

Or with a custom workflow DAG JSON:

```bash
python -m orchestration.cli --workflow path/to/workflow.json --max-concurrency 3 --resume
```

## Guarantees
1. Validates the task DAG for cycles and missing dependencies before launching agents.
2. Executes independent branches in parallel while preserving dependency barriers.
3. Runs deterministic verification commands after each node and routes failures to a recovery agent with exponential backoff.
4. Persists `.orch-state/<run_id>.checkpoint.json` and `.events.jsonl` and trips a circuit breaker on consecutive systemic failures.
