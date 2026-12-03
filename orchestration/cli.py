"""CLI entrypoint for the autonomous multi-agent ECC orchestrator."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .models import AgentSpec, TaskNode
from .orchestrator import AutonomousOrchestrator
from .runners import ClaudeCodeRunner, DryRunRunner, SubprocessVerifyRunner


def load_workflow_from_json(path: Path, default_workspace: str = ".") -> list[TaskNode]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    nodes: list[TaskNode] = []
    for item in raw.get("nodes", []):
        agent_raw = item.get("agent", {})
        spec = AgentSpec(
            role=agent_raw.get("role", "Engineer"),
            agent_name=agent_raw.get("agent_name", "coder"),
            model=agent_raw.get("model", "sonnet"),
            allowed_tools=tuple(agent_raw.get("allowed_tools", ("Read", "Edit", "Write", "Bash", "Grep", "Glob"))),
            timeout_s=int(agent_raw.get("timeout_s", 300)),
            system_prompt_path=agent_raw.get("system_prompt_path"),
        )
        node_ws = item.get("workspace_dir")
        resolved_ws = default_workspace if (not node_ws or node_ws == ".") else node_ws
        nodes.append(
            TaskNode(
                id=item["id"],
                description=item["description"],
                prompt=item["prompt"],
                agent=spec,
                depends_on=tuple(item.get("depends_on", ())),
                verify_commands=tuple(item.get("verify_commands", ())),
                recovery_agent=item.get("recovery_agent", "pytorch-build-resolver"),
                max_retries=int(item.get("max_retries", 2)),
                workspace_dir=resolved_ws,
            )
        )
    return nodes


def build_python_ci_preset(workspace_dir: str) -> list[TaskNode]:
    """Built-in multi-stage verification & review DAG for Python ML/systems projects."""
    return [
        TaskNode(
            id="syntax-and-imports",
            description="Compile-check all Python modules in workspace",
            prompt="Inspect Python modules and verify syntax/import integrity.",
            agent=AgentSpec(role="Build Verifier", agent_name="pytorch-build-resolver", model="sonnet"),
            verify_commands=(
                f'python -c "import compileall, sys; sys.exit(0 if compileall.compile_dir(\'.\', quiet=1) else 1)"',
            ),
            workspace_dir=workspace_dir,
        ),
        TaskNode(
            id="architecture-review",
            description="Review architecture and module boundaries",
            prompt="Review core modules for correctness, determinism, and failure handling.",
            agent=AgentSpec(role="Code Reviewer", agent_name="python-reviewer", model="sonnet"),
            depends_on=("syntax-and-imports",),
            workspace_dir=workspace_dir,
        ),
        TaskNode(
            id="security-audit",
            description="Audit dependencies, subprocess usage, and secret hygiene",
            prompt="Audit configuration and scripts for exposed credentials or unsafe shell patterns.",
            agent=AgentSpec(role="Security Auditor", agent_name="security-reviewer", model="sonnet"),
            depends_on=("syntax-and-imports",),
            workspace_dir=workspace_dir,
        ),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Autonomous multi-agent orchestrator for ECC / Claude Code")
    parser.add_argument("--workflow", type=Path, help="Path to workflow DAG JSON specification")
    parser.add_argument("--preset", choices=["python-ci"], help="Run a built-in orchestration preset")
    parser.add_argument("--workspace", default=".", help="Target project workspace directory")
    parser.add_argument("--run-id", default="orch-run", help="Checkpoint and audit run identifier")
    parser.add_argument("--resume", action="store_true", help="Resume from saved checkpoint if present")
    parser.add_argument("--dry-run", action="store_true", help="Use DryRunRunner instead of invoking Claude CLI")
    parser.add_argument("--max-concurrency", type=int, default=3, help="Max parallel agent tasks")
    parser.add_argument("--state-dir", default=".orch-state", help="Directory for checkpoints and JSONL event logs")
    args = parser.parse_args(argv)

    if not args.workflow and not args.preset:
        parser.error("Provide either --workflow <file.json> or --preset <name>")

    nodes = (
        load_workflow_from_json(args.workflow, default_workspace=args.workspace)
        if args.workflow
        else build_python_ci_preset(args.workspace)
    )
    agent_runner = DryRunRunner() if args.dry_run else ClaudeCodeRunner()
    verify_runner = SubprocessVerifyRunner()

    orch = AutonomousOrchestrator(
        agent_runner=agent_runner,
        verify_runner=verify_runner,
        state_dir=args.state_dir,
        max_concurrency=args.max_concurrency,
    )
    report = orch.run(nodes, run_id=args.run_id, resume=args.resume)
    print(json.dumps(report.to_dict(), indent=2))
    return 0 if report.succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
