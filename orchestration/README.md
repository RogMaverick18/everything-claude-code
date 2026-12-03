# Autonomous Multi-Agent Orchestration Layer

Custom DAG orchestration engine extending [Everything Claude Code (ECC)](https://github.com/affaan-m/ecc) with:

- **DAG Dependency & Bounded Parallel Fan-Out** (`orchestration/orchestrator.py`)
- **Deterministic Verification Gates** (`SubprocessVerifyRunner`)
- **Autonomous Self-Healing Recovery Loops** (routes failing `exit_code` + `stderr` traces to ECC recovery agents with exponential backoff)
- **Fail-Closed Circuit Breaker** (`CircuitBreaker`)
- **Adversarial Multi-Dimension Review Deduplication** (`dedup_findings`)
- **Crash-Safe Checkpointing & JSONL Audit Telemetry** (`StateStore`)

## Quick Start

```bash
# Run unit & integration tests
python -m unittest tests/test_autonomous_orchestrator.py -v

# Validate and dry-run the built-in Python CI pipeline
python -m orchestration.cli --preset python-ci --workspace . --dry-run
```
