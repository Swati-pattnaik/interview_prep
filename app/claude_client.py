"""Run `claude -p` as a subprocess and return schema-validated structured output."""
import json
import logging
import os
import subprocess
import time
from pathlib import Path

from . import config

log = logging.getLogger("prep.claude")


class ClaudeError(RuntimeError):
    pass


def run_json(
    prompt: str,
    *,
    task: str,
    schema: dict,
    model: str,
    tools: list[str] | None = None,
    retries: int = 2,
) -> dict:
    """Send `prompt` on stdin with the system prompt `prompts/<task>.md`; return structured_output."""
    if config.FAKE_CLAUDE:
        from . import fakes
        return fakes.respond(task, prompt)

    system_file = config.PROMPTS_DIR / f"{task}.md"
    cmd = [
        config.CLAUDE_BIN, "-p",
        "--model", model,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--system-prompt-file", str(system_file),
        "--no-session-persistence",
        "--tools", ",".join(tools) if tools else "",
    ]
    if tools:
        cmd += ["--allowedTools", *tools]

    # Run from an empty directory so no project CLAUDE.md or settings leak in.
    cwd = config.DATA_DIR / "claude_cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PATH"] = f"{Path(config.CLAUDE_BIN).parent}:/opt/homebrew/bin:/usr/bin:/bin:" + env.get("PATH", "")

    last_err = None
    for attempt in range(retries + 1):
        try:
            t0 = time.time()
            proc = subprocess.run(
                cmd, input=prompt, capture_output=True, text=True,
                timeout=config.CLAUDE_TIMEOUT_S, cwd=cwd, env=env,
            )
            log.info("claude %s attempt %d took %.0fs rc=%d", task, attempt, time.time() - t0, proc.returncode)
            if proc.returncode != 0:
                raise ClaudeError(f"exit {proc.returncode}: {proc.stderr[-1500:] or proc.stdout[-1500:]}")
            payload = json.loads(proc.stdout)
            if payload.get("is_error"):
                raise ClaudeError(f"claude error: {payload.get('result')}")
            out = payload.get("structured_output")
            if out is None:
                out = json.loads(payload.get("result") or "null")
            if not isinstance(out, dict):
                raise ClaudeError("no structured output returned")
            return out
        except (subprocess.TimeoutExpired, json.JSONDecodeError, ClaudeError) as e:
            last_err = e
            log.warning("claude %s attempt %d failed: %s", task, attempt, e)
            if attempt < retries:
                time.sleep(20 * (attempt + 1))
    raise ClaudeError(f"{task} failed after {retries + 1} attempts: {last_err}")
