"""The session-log reader keeps counts only: no prompt, reply, path, command, file content or secret."""

import json
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pytest
from kit.measure import sessions

FIXTURE = Path(__file__).parent / "fixtures" / "session_log.jsonl"

# Built at run time so no secret-shaped string is ever committed.
GITHUB_TOKEN = "ghp" + "_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
ANTHROPIC_KEY = "sk" + "-ant-" + "api03-" + "Zz9Yy8Xx7Ww6Vv5Uu4Tt3"
MARKERS = (
    "PROMPT_MARKER",
    "SECOND_PROMPT_MARKER",
    "THIRD_PROMPT_MARKER",
    "REPLY_MARKER",
    "FILE_CONTENT_MARKER",
    "COMMAND_MARKER",
    "SUBAGENT_PROMPT_MARKER",
    "ERROR_OUTPUT_MARKER",
    "SIDECHAIN_MARKER",
    "SUMMARY_MARKER",
    "META_MARKER",
    "API_ERROR_MARKER",
    "SYNTHETIC_MARKER",
    "LAST_PROMPT_MARKER",
    "HOOK_OUTPUT_MARKER",
    "LOCAL_OUTPUT_MARKER",
    "TASK_NOTICE_MARKER",
    "alice",
    "splits.py",
    "secret.txt",
    "prf_checks",
    "sess-one",
    "sess-two",
    "PRF-77",
    GITHUB_TOKEN,
    ANTHROPIC_KEY,
)


def _secret_records() -> list[dict]:
    """A session whose prompt, tool input, tool result and tool name carry secrets."""
    base = {"sessionId": "sess-secret", "isSidechain": False}
    return [
        {
            **base,
            "type": "user",
            "timestamp": "2026-11-03T08:00:00.000Z",
            "message": {"role": "user", "content": f"use token {GITHUB_TOKEN} for /home/alice/.env"},
        },
        {
            **base,
            "type": "assistant",
            "timestamp": "2026-11-03T08:00:02.000Z",
            "message": {
                "id": "msg_s",
                "model": "claude-opus-5-5",
                "content": [
                    {
                        "type": "tool_use",
                        "id": "a",
                        "name": "Bash",
                        "input": {"command": f"echo {ANTHROPIC_KEY}"},
                    },
                    {"type": "tool_use", "id": "b", "name": f"mcp__x__{GITHUB_TOKEN}", "input": {}},
                    {"type": "tool_use", "id": "c", "name": "C:\\Users\\alice\\tool.exe", "input": {}},
                ],
                "usage": {"input_tokens": 1, "output_tokens": 1},
            },
        },
        {
            **base,
            "type": "user",
            "timestamp": "2026-11-03T08:00:03.000Z",
            "message": {
                "role": "user",
                "content": [{"type": "tool_result", "tool_use_id": "a", "content": ANTHROPIC_KEY}],
            },
        },
    ]


@pytest.fixture
def output(tmp_path: Path) -> Path:
    """Run the reader on the fixture log plus a session full of secrets."""
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "one.jsonl").write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")
    (logs / "secret.jsonl").write_text("\n".join(json.dumps(r) for r in _secret_records()), encoding="utf-8")
    return sessions.collect("ja", logs, tmp_path / "sessions")


def _rows(path: Path) -> dict[str, dict]:
    """The saved rows, keyed by session hash."""
    with duckdb.connect() as con:
        frame = con.execute("SELECT * FROM read_parquet(?)", [str(path)]).fetchdf()
    return {row["session"]: row for row in frame.to_dict("records")}


def test_no_prompt_path_command_or_secret_survives(output: Path) -> None:
    raw = output.read_bytes()
    with duckdb.connect() as con:
        text = str(con.execute("SELECT * FROM read_parquet(?)", [str(output)]).fetchall())
    for marker in MARKERS:
        assert marker not in text, marker
        assert marker.encode() not in raw, marker


def test_counts_of_a_session(output: Path) -> None:
    row = _rows(output)[sessions.hash_session("sess-one")]
    assert row["person"] == "ja"
    assert row["model"] == "claude-opus-5-5"
    assert row["turns"] == 2
    assert {item["tool"]: item["calls"] for item in row["tool_calls"]} == {
        "Read": 1,
        "Bash": 1,
        "Agent": 1,
        "mcp__atlassian__getJiraIssue": 1,
    }
    assert row["subagent_calls"] == 1
    assert row["compactions"] == 1
    assert list(row["turn_input_tokens"]) == [1110 + 2020, 5]
    assert list(row["turn_output_tokens"]) == [40 + 60, 7]
    assert row["tool_errors"] == 1
    assert row["api_errors"] == 1
    assert not row["kit_installed"]
    assert row["start_time"] == datetime(2026, 11, 1, 10, 0, tzinfo=UTC)
    assert row["end_time"] == datetime(2026, 11, 1, 10, 8, 30, tzinfo=UTC)


def test_kit_installed_when_a_kit_hook_ran(output: Path) -> None:
    assert _rows(output)[sessions.hash_session("sess-two")]["kit_installed"]


def test_secret_or_path_tool_names_are_redacted(output: Path) -> None:
    row = _rows(output)[sessions.hash_session("sess-secret")]
    assert {item["tool"]: item["calls"] for item in row["tool_calls"]} == {"Bash": 1, sessions.REDACTED: 2}


def test_person_label_cannot_be_a_path(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        sessions.collect("../alice", FIXTURE.parent, tmp_path)


def test_log_folder_follows_claude_code_naming() -> None:
    folder = sessions.project_log_folder(
        Path("C:/Users/JOHN AZIZ/Desktop/GP/agent-pr-forecasting"), Path("/h")
    )
    assert folder == Path("/h/.claude/projects/C--Users-JOHN-AZIZ-Desktop-GP-agent-pr-forecasting")
