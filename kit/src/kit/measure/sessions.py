"""The usage coach's data: an anonymous summary of each Claude Code session on this project.

Reads the session logs Claude Code keeps on this machine (`~/.claude/projects/<this project>/*.jsonl`)
and keeps one row per session with counts only: a hashed session id, start and end time, the main model,
user turns, tool calls per tool name, subagent calls, compactions, tokens in and out per turn, errors and
whether the kit's hooks ran. Prompts, replies, file paths, file contents and command text are never read
into the output: only the fields counted below are taken from each record, and every kept string is a
model or tool name checked against `SECRET_PATTERNS` and `NAME_PATTERN`.

Each teammate runs it on their own machine: `uv run python -m kit.measure.sessions --person <label>`.
The output stays in `DATA_DIR/interim/sessions/` (gitignored) and is never uploaded.
"""

import argparse
import hashlib
import json
import logging
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import duckdb
from core.config import REPO_ROOT, interim_paths, load_settings

logger = logging.getLogger(__name__)

SUBAGENT_TOOLS = frozenset({"Agent", "Task"})
"""Tool names that start a subagent."""
COMPACTION_SUBTYPE = "compact_boundary"
"""`system` record subtype written when a conversation is compacted."""
API_ERROR_SUBTYPE = "api_error"
"""`system` record subtype written when an API call fails."""
SYNTHETIC_MODEL = "<synthetic>"
"""Model name of messages Claude Code writes itself (not an API reply)."""
NOT_PROMPT_PREFIXES = (
    "<local-command-stdout>",
    "<local-command-stderr>",
    "<task-notification>",
    "[Request interrupted",
)
"""Starts of user records that Claude Code writes itself (command output, background-task notices,
interruptions), so they are not turns."""
KIT_HOOK_SCRIPTS = ("prf_checks.py", "usage_log.py")
"""The kit's hook scripts; a session ran with the kit installed if one of them ran as a hook."""

SECRET_PATTERNS = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"hf_[A-Za-z0-9]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"xox[abprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)
"""Token shapes of GitHub, Anthropic/OpenAI, Hugging Face, AWS, Slack and private keys."""
NAME_PATTERN = re.compile(r"[A-Za-z0-9_.:<>-]{1,100}")
"""What a kept model or tool name may look like: no spaces, slashes or other path characters."""
REDACTED = "[redacted]"
"""Kept in place of a model or tool name that looks like a secret or a path."""

PERSON_PATTERN = re.compile(r"[a-z0-9_-]{1,32}")
"""A person label: it names the output file, so it must not be a path."""
SESSION_HASH_LENGTH = 16
"""Hex characters kept from the SHA-256 of the session id."""

SCHEMA = """
    person VARCHAR,
    session VARCHAR,
    start_time TIMESTAMPTZ,
    end_time TIMESTAMPTZ,
    model VARCHAR,
    turns INTEGER,
    tool_calls STRUCT(tool VARCHAR, calls INTEGER)[],
    subagent_calls INTEGER,
    compactions INTEGER,
    turn_input_tokens BIGINT[],
    turn_output_tokens BIGINT[],
    tool_errors INTEGER,
    api_errors INTEGER,
    kit_installed BOOLEAN
"""


@dataclass
class Session:
    """Counts for one session, filled record by record."""

    session_id: str
    start: datetime | None = None
    end: datetime | None = None
    models: Counter[str] = field(default_factory=Counter)
    tool_calls: Counter[str] = field(default_factory=Counter)
    compactions: int = 0
    tool_errors: int = 0
    api_errors: int = 0
    kit_installed: bool = False
    turn_tokens: list[dict[str, tuple[int, int]]] = field(default_factory=list)
    """Per user turn: tokens in and out of each API message, keyed by message id (one message is
    written once per content block, so the id removes the repeats)."""


def project_log_folder(repo_root: Path = REPO_ROOT, home: Path | None = None) -> Path:
    """The folder where Claude Code keeps this project's session logs."""
    encoded = re.sub(r"[^A-Za-z0-9]", "-", str(repo_root))
    return (home or Path.home()) / ".claude" / "projects" / encoded


def safe_name(name: object) -> str:
    """A model or tool name, or `REDACTED` if it looks like a secret or a path."""
    if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
        return REDACTED
    if any(pattern.search(name) for pattern in SECRET_PATTERNS):
        return REDACTED
    return name


def hash_session(session_id: str) -> str:
    """A short, stable stand-in for a session id."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:SESSION_HASH_LENGTH]


def read_records(paths: Iterable[Path]) -> Iterator[dict]:
    """Every JSON record of the logs, in file order; unreadable lines are counted and skipped."""
    skipped = 0
    for path in paths:
        with path.open(encoding="utf-8") as lines:
            for line in lines:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    skipped += 1
                    continue
                if isinstance(record, dict):
                    yield record
    if skipped:
        logger.info("Skipped %d unreadable log lines", skipped)


def summarise(records: Iterable[dict]) -> list[Session]:
    """One `Session` per session id, from records in file order."""
    sessions: dict[str, Session] = {}
    for record in records:
        session_id = record.get("sessionId")
        if not isinstance(session_id, str) or record.get("isSidechain"):
            continue
        session = sessions.setdefault(session_id, Session(session_id))
        _add_time(session, record.get("timestamp"))
        _add_record(session, record)
    return list(sessions.values())


def _add_time(session: Session, timestamp: object) -> None:
    """Widen the session's start and end to include one record's time."""
    if not isinstance(timestamp, str):
        return
    try:
        moment = datetime.fromisoformat(timestamp)
    except ValueError:
        return
    if moment.tzinfo is None:
        return
    session.start = moment if session.start is None else min(session.start, moment)
    session.end = moment if session.end is None else max(session.end, moment)


def _add_record(session: Session, record: dict) -> None:
    """Count what one record adds to its session."""
    kind = record.get("type")
    message = record.get("message") if isinstance(record.get("message"), dict) else {}
    if kind == "user" and _is_prompt(record, message):
        session.turn_tokens.append({})
    elif kind == "user":
        session.tool_errors += sum(1 for block in _blocks(message) if block.get("is_error") is True)
    elif kind == "assistant":
        _add_assistant(session, record, message)
    elif kind == "system" and record.get("subtype") == COMPACTION_SUBTYPE:
        session.compactions += 1
    elif kind == "system" and record.get("subtype") == API_ERROR_SUBTYPE:
        session.api_errors += 1
    elif kind == "attachment" and _is_kit_hook(record.get("attachment")):
        session.kit_installed = True


def _add_assistant(session: Session, record: dict, message: dict) -> None:
    """Count the model, tool calls and tokens of one assistant record."""
    model = message.get("model")
    if model == SYNTHETIC_MODEL:
        return
    message_id = message.get("id")
    if not isinstance(message_id, str):
        return
    if not session.turn_tokens:
        session.turn_tokens.append({})
    turn = session.turn_tokens[-1]
    if message_id not in turn and model is not None:
        session.models[safe_name(model)] += 1
    turn[message_id] = _tokens(message.get("usage"))
    for block in _blocks(message):
        if block.get("type") == "tool_use":
            session.tool_calls[safe_name(block.get("name"))] += 1


def _is_prompt(record: dict, message: dict) -> bool:
    """Whether a user record is a prompt typed by the person (a new turn), not a tool result or a note
    Claude Code adds itself."""
    if record.get("isMeta") or record.get("isCompactSummary"):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return not content.lstrip().startswith(NOT_PROMPT_PREFIXES)
    blocks = _blocks(message)
    if not isinstance(content, list) or any(block.get("type") == "tool_result" for block in blocks):
        return False
    texts = [block.get("text") for block in blocks if block.get("type") == "text"]
    first = texts[0] if texts and isinstance(texts[0], str) else ""
    return not first.lstrip().startswith(NOT_PROMPT_PREFIXES)


def _blocks(message: dict) -> list[dict]:
    """The content blocks of a message (none when the content is plain text)."""
    content = message.get("content")
    return [block for block in content if isinstance(block, dict)] if isinstance(content, list) else []


def _tokens(usage: object) -> tuple[int, int]:
    """Tokens in (fresh, cache-written and cache-read) and out of one API message."""
    if not isinstance(usage, dict):
        return 0, 0
    keys_in = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
    tokens_in = sum(value for key in keys_in if isinstance(value := usage.get(key), int))
    tokens_out = usage.get("output_tokens")
    return tokens_in, tokens_out if isinstance(tokens_out, int) else 0


def _is_kit_hook(attachment: object) -> bool:
    """Whether an attachment records one of the kit's hook scripts running."""
    if not isinstance(attachment, dict) or not str(attachment.get("type", "")).startswith("hook"):
        return False
    command = attachment.get("command")
    return isinstance(command, str) and any(script in command for script in KIT_HOOK_SCRIPTS)


def to_row(person: str, session: Session) -> tuple:
    """The kept columns of one session, in `SCHEMA` order."""
    turns = session.turn_tokens
    tool_calls = [{"tool": tool, "calls": calls} for tool, calls in sorted(session.tool_calls.items())]
    return (
        person,
        hash_session(session.session_id),
        session.start,
        session.end,
        session.models.most_common(1)[0][0] if session.models else None,
        len(turns),
        tool_calls,
        sum(calls for tool, calls in session.tool_calls.items() if tool in SUBAGENT_TOOLS),
        session.compactions,
        [sum(tokens_in for tokens_in, _ in turn.values()) for turn in turns],
        [sum(tokens_out for _, tokens_out in turn.values()) for turn in turns],
        session.tool_errors,
        session.api_errors,
        session.kit_installed,
    )


def collect(person: str, log_folder: Path, output_folder: Path) -> Path:
    """Summarise every session log in `log_folder` and save `<person>.parquet` in `output_folder`."""
    if not PERSON_PATTERN.fullmatch(person):
        raise ValueError("--person must be 1 to 32 lowercase letters, digits, '-' or '_' (e.g. initials).")
    logs = sorted(log_folder.glob("*.jsonl"))
    if not logs:
        raise FileNotFoundError(f"No session logs (*.jsonl) in {log_folder}.")
    rows = [to_row(person, session) for session in summarise(read_records(logs))]
    output_folder.mkdir(parents=True, exist_ok=True)
    output = output_folder / f"{person}.parquet"
    with duckdb.connect() as con:
        con.execute(f"CREATE TABLE sessions ({SCHEMA})")
        if rows:
            placeholders = ", ".join("?" * len(rows[0]))
            con.executemany(f"INSERT INTO sessions VALUES ({placeholders})", rows)
        target = str(output).replace("'", "''")
        con.execute(f"COPY (SELECT * FROM sessions ORDER BY start_time) TO '{target}' (FORMAT parquet)")
    logger.info("Read %d log files: %d sessions saved to %s", len(logs), len(rows), output)
    return output


def main() -> None:
    """Command line: summarise this machine's session logs for this project."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--person", required=True, help="your label, e.g. initials; names the output file")
    parser.add_argument("--logs", type=Path, help="log folder (default: this project's Claude Code logs)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    output_folder = interim_paths(load_settings().data_dir).sessions
    collect(args.person, args.logs or project_log_folder(), output_folder)


if __name__ == "__main__":
    main()
