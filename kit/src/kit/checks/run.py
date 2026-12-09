"""Run the kit's checks from the Claude Code Stop hook, in the developer's repository.

Reads the hook input from stdin. Changed files and the patch come from git, against the merge-base with
the default branch, plus uncommitted and untracked files. The PR's title and body and the other open PRs
come from the GitHub CLI (`gh`) with the developer's own login; the kit holds no token. A check whose
input cannot be read (no `gh`, no PR yet, no git) is skipped, never failed.

Findings go to stderr and the exit code is 2, so Claude Code shows them to the agent, which fixes them
before stopping. No finding: exit 0. A check never edits code, comments on the PR or blocks a merge.
"""

import json
import logging
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from kit.checks import description_model
from kit.checks.description_model import DescriptionModel
from kit.checks.duplicates import Embedder, PullRequest, duplicate_open_pr
from kit.checks.findings import Finding
from kit.checks.tests_missing import code_without_tests, repository_has_tests

logger = logging.getLogger(__name__)

FINDINGS_EXIT = 2
"""Exit code that makes Claude Code feed stderr back to the agent instead of stopping."""
COMMAND_TIMEOUT_SECONDS = 30
OPEN_PR_LIMIT = 100
DEFAULT_BRANCH_REF = "origin/HEAD"
MAKE_TARGET_PREFIXES = ("test:", "tests:", "unit:")
NPM_NO_TEST = "no test specified"
"""Part of the `test` script `npm init` writes when a package has no tests; it is not a test command."""
MAX_UNTRACKED_BYTES = 1_000_000
"""Untracked files larger than this are left out of the patch text."""

Shell = Callable[[Sequence[str], Path], str | None]
"""Runs a command in a folder and returns its stdout, or None if it is missing or fails."""


@dataclass(frozen=True)
class CheckInputs:
    """Everything the checks look at, gathered from git and the GitHub CLI."""

    changed_files: list[str]
    patch: str = ""
    has_tests: bool = False
    pr: PullRequest | None = None
    open_prs: list[PullRequest] = field(default_factory=list)


def run_checks(
    inputs: CheckInputs, embed: Embedder | None = None, model: DescriptionModel | None = None
) -> list[Finding]:
    """The findings of every check that has its inputs (`model` defaults to the shipped one)."""
    findings = code_without_tests(inputs.changed_files, inputs.has_tests)
    if inputs.pr is not None:
        pr = inputs.pr
        findings += description_model.check(pr.title, pr.body, inputs.changed_files, inputs.patch, model)
        if inputs.open_prs and embed is not None:
            findings += duplicate_open_pr(inputs.pr, inputs.open_prs, embed)
    return findings


def shell(command: Sequence[str], folder: Path) -> str | None:
    """Run a command and return its stdout, or None if it is not installed, fails or times out."""
    try:
        done = subprocess.run(
            list(command),
            cwd=folder,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout if done.returncode == 0 else None


def _lines(output: str | None) -> list[str]:
    return [line.strip() for line in (output or "").splitlines() if line.strip()]


def test_commands(folder: Path) -> dict[str, str]:
    """Test commands declared in `package.json` scripts or as `Makefile` targets."""
    commands: dict[str, str] = {}
    package = folder / "package.json"
    if package.is_file():
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts", {})
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
            scripts = {}
        if isinstance(scripts, dict):
            commands.update(
                {
                    str(name): str(command)
                    for name, command in scripts.items()
                    if NPM_NO_TEST not in str(command)
                }
            )
    makefile = folder / "Makefile"
    if makefile.is_file():
        for line in makefile.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith(MAKE_TARGET_PREFIXES):
                name = line.split(":", 1)[0]
                commands[name] = f"make {name}"
    return commands


def gather(folder: Path, run: Shell = shell) -> CheckInputs:
    """Read the changed files, patch, test setup and PRs of the repository at `folder`."""
    base = (run(["git", "merge-base", "HEAD", DEFAULT_BRANCH_REF], folder) or "").strip() or "HEAD"
    changed = _lines(run(["git", "diff", "--name-only", base], folder))
    untracked = _lines(run(["git", "ls-files", "--others", "--exclude-standard"], folder))
    changed += untracked
    patch = "\n".join([run(["git", "diff", base], folder) or "", *_contents(folder, untracked)])
    has_tests = repository_has_tests(_lines(run(["git", "ls-files"], folder)), test_commands(folder))
    pr = _current_pr(folder, run)
    open_prs = _open_prs(folder, run) if pr is not None else []
    return CheckInputs(list(dict.fromkeys(changed)), patch, has_tests, pr, open_prs)


def _contents(folder: Path, paths: Sequence[str]) -> list[str]:
    """The text of new, untracked files, which `git diff` leaves out (large or unreadable ones skipped)."""
    texts = []
    for path in paths:
        file = folder / path
        try:
            if file.is_file() and file.stat().st_size <= MAX_UNTRACKED_BYTES:
                texts.append(file.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
    return texts


def _pull_request(raw: dict) -> PullRequest:
    return PullRequest(int(raw["number"]), raw.get("title") or "", raw.get("body") or "")


def _current_pr(folder: Path, run: Shell) -> PullRequest | None:
    output = run(["gh", "pr", "view", "--json", "number,title,body"], folder)
    try:
        return _pull_request(json.loads(output)) if output else None
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def _open_prs(folder: Path, run: Shell) -> list[PullRequest]:
    command = [
        "gh",
        "pr",
        "list",
        "--state",
        "open",
        "--limit",
        str(OPEN_PR_LIMIT),
        "--json",
        "number,title,body",
    ]
    output = run(command, folder)
    try:
        return [_pull_request(raw) for raw in json.loads(output)] if output else []
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []


def _embedder() -> Embedder:
    """`core.embeddings.embed` with its cache on the developer's machine, loaded only when needed."""
    from core.config import kit_embedding_cache
    from core.embeddings import embed

    cache = kit_embedding_cache()
    return lambda texts: embed(texts, cache_dir=cache)


def report(findings: Sequence[Finding]) -> str:
    """The findings as the message the agent reads."""
    lines = ["The repository's checks found problems to fix before stopping:"]
    lines += [f"- [{finding.check}] {finding.reason}" for finding in findings]
    return "\n".join(lines)


def main(stdin: str | None = None, run: Shell = shell, embed: Embedder | None = None) -> int:
    """Run the checks for the hook input and return the hook's exit code."""
    raw = sys.stdin.read() if stdin is None else stdin
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {}
    if payload.get("stop_hook_active"):
        return 0
    folder = Path(payload.get("cwd") or Path.cwd())
    inputs = gather(folder, run)
    if embed is None and inputs.open_prs:
        embed = _embedder()
    findings = run_checks(inputs, embed)
    if not findings:
        return 0
    print(report(findings), file=sys.stderr)
    return FINDINGS_EXIT


if __name__ == "__main__":
    sys.exit(main())
