"""Pluggable agent and deterministic verification runners."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from abc import ABC, abstractmethod
from pathlib import Path

from .models import AgentResult, AgentSpec, VerificationResult


class AgentRunner(ABC):
    """Interface for invoking an AI coding agent on a task prompt."""

    @abstractmethod
    def run(self, agent: AgentSpec, prompt: str, workspace_dir: str) -> AgentResult:
        """Execute an agent turn and return a structured AgentResult."""


class VerifyRunner(ABC):
    """Interface for deterministic verification gates."""

    @abstractmethod
    def verify(self, command: str, workspace_dir: str, timeout_s: int = 180) -> VerificationResult:
        """Run a verification command and return its structured outcome."""


class ClaudeCodeRunner(AgentRunner):
    """Runs headless Claude Code CLI sessions (`claude -p`) with ECC agent context."""

    def __init__(self, claude_bin: str = "claude") -> None:
        self.claude_bin = claude_bin

    def run(self, agent: AgentSpec, prompt: str, workspace_dir: str) -> AgentResult:
        executable = shutil.which(self.claude_bin)
        if not executable:
            return AgentResult(
                success=False,
                output="",
                exit_code=127,
                error=f"Claude Code CLI binary '{self.claude_bin}' not found on PATH.",
            )

        cmd = [
            executable,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--model",
            agent.model,
            "--allowedTools",
            ",".join(agent.allowed_tools),
        ]
        if agent.system_prompt_path and Path(agent.system_prompt_path).is_file():
            cmd.extend(["--append-system-prompt", Path(agent.system_prompt_path).read_text(encoding="utf-8")])

        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=workspace_dir,
                capture_output=True,
                text=True,
                timeout=agent.timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return AgentResult(
                success=False,
                output="",
                exit_code=124,
                duration_s=time.monotonic() - start,
                error=f"Agent '{agent.agent_name}' timed out after {agent.timeout_s}s.",
            )

        duration = time.monotonic() - start
        raw_out = proc.stdout.strip()
        parsed_meta: dict[str, object] = {}
        display_out = raw_out
        if raw_out:
            try:
                payload = json.loads(raw_out)
                if isinstance(payload, dict):
                    parsed_meta = payload
                    display_out = str(payload.get("result", raw_out))
            except json.JSONDecodeError:
                pass

        return AgentResult(
            success=proc.returncode == 0,
            output=display_out,
            exit_code=proc.returncode,
            duration_s=duration,
            error=proc.stderr.strip() or None if proc.returncode != 0 else None,
            metadata=parsed_meta,
        )


class DryRunRunner(AgentRunner):
    """Non-destructive runner for DAG validation, CI dry-runs, and offline verification."""

    def run(self, agent: AgentSpec, prompt: str, workspace_dir: str) -> AgentResult:
        return AgentResult(
            success=True,
            output=f"[dry-run] agent={agent.agent_name} role={agent.role} cwd={workspace_dir}",
            exit_code=0,
            duration_s=0.01,
            metadata={"dry_run": True, "prompt_chars": len(prompt)},
        )


class SubprocessVerifyRunner(VerifyRunner):
    """Executes shell verification commands (tests, linters, compilers) with bounded output."""

    MAX_CAPTURE_CHARS = 4000

    def verify(self, command: str, workspace_dir: str, timeout_s: int = 180) -> VerificationResult:
        start = time.monotonic()
        try:
            proc = subprocess.run(
                command,
                cwd=workspace_dir,
                shell=True,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            return VerificationResult(
                command=command,
                passed=proc.returncode == 0,
                exit_code=proc.returncode,
                stdout=proc.stdout[-self.MAX_CAPTURE_CHARS :],
                stderr=proc.stderr[-self.MAX_CAPTURE_CHARS :],
                duration_s=time.monotonic() - start,
            )
        except subprocess.TimeoutExpired:
            return VerificationResult(
                command=command,
                passed=False,
                exit_code=124,
                stderr=f"Verification command timed out after {timeout_s}s: {command}",
                duration_s=time.monotonic() - start,
            )
