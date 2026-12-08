"""core.github_files fetches the wanted files at the cutoff commit, resumes, respects rate limits and never
leaks a token. The HTTP layer is a fake: no test touches the network.

Fake repositories: `octo/app` has instruction, workflow and build files among others; `gone/repo` is deleted
(404); `flaky/repo` always answers 500; `empty/repo` has no commit before the cutoff. Every snapshot of
`octo/app` is the same commit unless a test says otherwise.
"""

import json
import logging
from collections.abc import Mapping
from pathlib import Path

import duckdb
import pandas as pd
import pytest
from core.github_files import GitHub, Response

from core import github_files

TOKEN = "ghp_FAKE_TOKEN_0123456789"
OTHER_TOKEN = "ghp_FAKE_TOKEN_ABCDEFGHIJ"
COMMITS = "commits?until="
SHA = "abc123"
TREE = [
    {"path": "AGENTS.md", "type": "blob", "size": 10},
    {"path": ".claude", "type": "tree"},
    {"path": ".claude/skills/deploy/SKILL.md", "type": "blob", "size": 10},
    {"path": ".claude/skills/deploy/run.py", "type": "blob", "size": 10},
    {"path": ".github/workflows/ci.yml", "type": "blob", "size": 10},
    {"path": ".github/workflows/README.md", "type": "blob", "size": 10},
    {"path": "package.json", "type": "blob", "size": 10},
    {"path": "web/package.json", "type": "blob", "size": 10},
    {"path": "Makefile", "type": "blob", "size": 10},
    {"path": "README.md", "type": "blob", "size": 10},
    {"path": "docs/CLAUDE.md", "type": "blob", "size": 2_000_000},
]
FETCHED_PATHS = ["AGENTS.md", ".github/workflows/ci.yml", "package.json", "Makefile"]


def ok(body: object) -> Response:
    """A 200 JSON answer with plenty of rate limit left."""
    return Response(200, {"x-ratelimit-remaining": "4000"}, json.dumps(body).encode())


class FakeGitHub:
    """Answers by the longest matching URL part and records every request; a list is used in turn, its
    last answer repeating."""

    def __init__(self, answers: dict[str, Response | list[Response]]) -> None:
        self.answers = answers
        self.requests: list[tuple[str, dict[str, str]]] = []

    def __call__(self, url: str, headers: Mapping[str, str]) -> Response:
        self.requests.append((url, dict(headers)))
        matches = sorted((key for key in self.answers if key in url), key=len, reverse=True)
        if not matches:
            return Response(404, {}, b"")
        answer = self.answers[matches[0]]
        if isinstance(answer, list):
            return answer.pop(0) if len(answer) > 1 else answer[0]
        return answer


def answers() -> dict[str, Response | list[Response]]:
    """The fake GitHub of the four repositories."""
    return {
        f"/repos/octo/app/{COMMITS}": ok(
            [{"sha": SHA, "commit": {"committer": {"date": "2026-03-30T10:00:00Z"}}}]
        ),
        f"/repos/octo/app/git/trees/{SHA}": ok({"tree": TREE, "truncated": False}),
        f"octo/app/{SHA}/AGENTS.md": Response(200, {}, b"# Agents\n- Use uv.\n"),
        f"octo/app/{SHA}/.github/workflows/ci.yml": Response(200, {}, b"on: push\n"),
        f"octo/app/{SHA}/package.json": Response(200, {}, b'{"scripts": {"test": "jest"}}'),
        f"octo/app/{SHA}/Makefile": Response(200, {}, b"test:\n\tpytest\n"),
        f"/repos/gone/repo/{COMMITS}": Response(404, {"x-ratelimit-remaining": "4000"}, b"{}"),
        f"/repos/flaky/repo/{COMMITS}": Response(500, {"x-ratelimit-remaining": "4000"}, b""),
        f"/repos/empty/repo/{COMMITS}": ok([]),
    }


REPOSITORIES = pd.DataFrame(
    {"repo_id": [1, 2, 3, 4], "full_name": ["octo/app", "gone/repo", "flaky/repo", "empty/repo"]}
)


def client(transport: FakeGitHub, tokens: tuple[str, ...] = (TOKEN,), sleeps: list | None = None) -> GitHub:
    """A client over the fake, with a fixed clock and recorded sleeps."""
    record = sleeps if sleeps is not None else []
    return GitHub(tokens, transport=transport, sleep=record.append, clock=lambda: 1000.0)


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("AGENTS.md", ("instruction", "agents_md")),
        ("api/CLAUDE.md", ("instruction", "claude_md")),
        (".cursor/rules/style.mdc", ("instruction", "cursor_rules")),
        (".claude/skills/deploy/run.py", None),
        (".github/workflows/ci.yaml", ("workflow", "workflow")),
        (".github/workflows/sub/ci.yml", None),
        ("pyproject.toml", ("build", "pyproject.toml")),
        ("web/package.json", None),
        ("README.md", None),
    ],
)
def test_wanted_files(path: str, expected: tuple[str, str] | None) -> None:
    assert github_files.file_group(path) == expected


def test_run_fetches_the_wanted_files_and_records_failures(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeGitHub(answers())
    with caplog.at_level(logging.WARNING):
        outcome = github_files.run(client(fake), REPOSITORIES, tmp_path)
    assert {k: outcome[k] for k in ("fetched", "not_found", "failed", "no_commit_before_cutoff")} == {
        "fetched": 1,
        "not_found": 1,
        "failed": 1,
        "no_commit_before_cutoff": 1,
    }
    files = tmp_path / "octo__app" / "cutoff"
    assert sorted(p.relative_to(files).as_posix() for p in files.rglob("*") if p.is_file()) == sorted(
        FETCHED_PATHS
    )
    assert (files / "Makefile").read_bytes() == b"test:\n\tpytest\n"
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert manifest is not None and manifest["snapshots"]["cutoff"]["commit_sha"] == SHA
    assert set(manifest["snapshots"]) == set(github_files.SNAPSHOTS)
    cutoff = manifest["snapshots"]["cutoff"]["files"]
    skipped = {entry["path"]: entry["skipped"] for entry in cutoff if entry["skipped"]}
    assert skipped == {".claude/skills/deploy/SKILL.md": "missing_at_commit", "docs/CLAUDE.md": "too_large"}
    assert "gone/repo: not_found (HTTP 404" in caplog.text
    assert "flaky/repo: failed (HTTP 500" in caplog.text


def test_counts_from_the_index(tmp_path: Path) -> None:
    github_files.run(client(FakeGitHub(answers())), REPOSITORIES, tmp_path)
    summary = github_files.counts(github_files.index(tmp_path))
    assert (summary["repositories"], summary["fetched"]) == (4, 1)
    cutoff = summary["cutoff"]
    assert (cutoff["with_instruction_file"], cutoff["with_workflow"], cutoff["with_build_file"]) == (1, 1, 1)
    assert (cutoff["with_commit"], cutoff["files"]) == (1, 4)
    assert summary["by_status"] == {"fetched": 1, "not_found": 1, "failed": 1, "no_commit_before_cutoff": 1}


def test_a_second_run_skips_final_repositories_and_retries_failures(tmp_path: Path) -> None:
    github_files.run(client(FakeGitHub(answers())), REPOSITORIES, tmp_path)
    again = FakeGitHub(answers())
    outcome = github_files.run(client(again), REPOSITORIES, tmp_path)
    assert outcome["skipped_already_final"] == 3
    assert {url.split("/repos/")[1].split("/commits")[0] for url, _ in again.requests} == {"flaky/repo"}


def test_limit_fetches_only_the_first_repositories(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    outcome = github_files.run(client(fake), REPOSITORIES, tmp_path, limit=1)
    assert outcome["repositories"] == 1
    assert (outcome["api_calls"], outcome["raw_calls"]) == (len(github_files.SNAPSHOTS) + 1, 5)


def test_a_spent_token_waits_until_its_reset(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commits = f"/repos/octo/app/{COMMITS}"
    spent = Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1030"}, b"")
    fake.answers[commits] = [spent, fake.answers[commits]]
    sleeps: list[float] = []
    outcome = github_files.run(client(fake, sleeps=sleeps), REPOSITORIES.head(1), tmp_path)
    assert outcome["fetched"] == 1
    assert sleeps == [31.0]


def test_a_spent_token_hands_over_to_the_next_one(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commits = f"/repos/octo/app/{COMMITS}"
    spent = Response(429, {"retry-after": "60"}, b"")
    fake.answers[commits] = [spent, fake.answers[commits]]
    sleeps: list[float] = []
    github_files.run(client(fake, (TOKEN, OTHER_TOKEN), sleeps), REPOSITORIES.head(1), tmp_path)
    assert sleeps == []
    assert [headers["Authorization"] for _, headers in fake.requests[:2]] == [
        f"Bearer {TOKEN}",
        f"Bearer {OTHER_TOKEN}",
    ]


def test_a_rejected_token_stops_the_run(tmp_path: Path) -> None:
    fake = FakeGitHub({f"/repos/octo/app/{COMMITS}": Response(401, {}, b"")})
    with pytest.raises(github_files.TokenRejectedError) as error:
        github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    assert TOKEN not in str(error.value)


def test_no_token_is_logged_written_or_sent_to_raw_files(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeGitHub(answers())
    github_client = client(fake)
    with caplog.at_level(logging.DEBUG):
        github_files.run(github_client, REPOSITORIES, tmp_path)
    github_files.index(tmp_path).to_parquet(tmp_path / "index.parquet")
    assert TOKEN not in caplog.text
    assert TOKEN not in repr(github_client)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes()
    raw = [headers for url, headers in fake.requests if url.startswith(github_files.RAW_URL)]
    assert raw and all("Authorization" not in headers for headers in raw)


def test_repository_list_keeps_repositories_with_enough_human_inline_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(github_files, "MIN_HUMAN_INLINE_COMMENTS", 2)
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE pull_request AS SELECT * FROM (VALUES (10, 1, 'Copilot', 'Copilot'), "
        "(20, 2, 'alice', 'Claude_Code')) t(id, repo_id, \"user\", agent)"
    )
    con.execute("CREATE TABLE pr_reviews AS SELECT * FROM (VALUES (100, 10), (200, 20)) t(id, pr_id)")
    con.execute(
        "CREATE TABLE pr_review_comments AS SELECT * FROM (VALUES "
        "(100, 'bob', NULL), (100, 'carol', 5), (200, 'bob', NULL), (200, 'coderabbitai[bot]', NULL)) "
        't(pull_request_review_id, "user", in_reply_to_id)'
    )
    con.execute(
        "CREATE TABLE repository AS SELECT * FROM (VALUES (1, 'octo/app'), (2, 'octo/lib')) t(id, full_name)"
    )
    assert github_files.build_repositories(con).values.tolist() == [[1, "octo/app", 2]]


def test_a_truncated_tree_is_completed_from_the_root_and_key_folders(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    partial = [{"path": "AGENTS.md", "type": "blob", "size": 10}]
    root = [
        {"path": "AGENTS.md", "type": "blob", "size": 10},
        {"path": "Makefile", "type": "blob", "size": 10},
        {"path": ".github", "type": "tree", "sha": "gh1"},
        {"path": "src", "type": "tree", "sha": "src1"},
    ]
    fake.answers |= {
        f"/repos/octo/app/git/trees/{SHA}?recursive=1": ok({"tree": partial, "truncated": True}),
        f"/repos/octo/app/git/trees/{SHA}": ok({"tree": root, "truncated": False}),
        "/repos/octo/app/git/trees/gh1?recursive=1": ok(
            {"tree": [{"path": "workflows/ci.yml", "type": "blob"}]}
        ),
    }
    github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert manifest is not None and manifest["snapshots"]["cutoff"]["tree_truncated"] is True
    assert sorted(entry["path"] for entry in manifest["snapshots"]["cutoff"]["files"]) == [
        ".github/workflows/ci.yml",
        "AGENTS.md",
        "Makefile",
    ]
    assert not any("src1" in url for url, _ in fake.requests)


def test_each_snapshot_uses_its_own_commit_and_downloads_a_blob_once(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    old, new = "old111", "new222"
    commit = {"commit": {"committer": {"date": "2026-02-01T00:00:00Z"}}}
    agents = {"path": "AGENTS.md", "type": "blob", "size": 10, "sha": "blobA"}
    claude = {"path": "CLAUDE.md", "type": "blob", "size": 10, "sha": "blobC"}
    fake.answers = {
        "commits?until=2026-02-25T23%3A59%3A59Z": ok([]),
        "commits?until=2026-03-14T23%3A59%3A59Z": ok([{"sha": old} | commit]),
        "commits?until=2026-03-31T23%3A59%3A59Z": ok([{"sha": new} | commit]),
        f"git/trees/{old}": ok({"tree": [agents]}),
        f"git/trees/{new}": ok({"tree": [agents, claude]}),
        f"{old}/AGENTS.md": Response(200, {}, b"- Use uv.\n"),
        f"{new}/CLAUDE.md": Response(200, {}, b"- Run make test.\n"),
    }
    outcome = github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    assert (outcome["api_calls"], outcome["raw_calls"]) == (5, 2)
    files = github_files.index(tmp_path)
    kept = files[files.local_path.notna()]
    assert sorted(zip(kept.snapshot, kept.path, strict=True)) == [
        ("before_test", "AGENTS.md"),
        ("cutoff", "AGENTS.md"),
        ("cutoff", "CLAUDE.md"),
    ]
    assert files[files.snapshot == "before_validation"].commit_sha.isna().all()
    assert (tmp_path / "octo__app" / "cutoff" / "AGENTS.md").read_bytes() == b"- Use uv.\n"


def test_a_symbolic_link_is_saved_with_the_content_it_points_to(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    tree = [
        {"path": "AGENTS.md", "type": "blob", "size": 10, "sha": "blobA"},
        {"path": "CLAUDE.md", "type": "blob", "mode": "120000", "size": 9, "sha": "linkC"},
        {"path": "api/CLAUDE.md", "type": "blob", "mode": "120000", "size": 12, "sha": "linkD"},
        {"path": ".github/copilot-instructions.md", "type": "blob", "mode": "120000", "sha": "linkE"},
    ]
    fake.answers |= {
        f"/repos/octo/app/git/trees/{SHA}": ok({"tree": tree}),
        f"octo/app/{SHA}/AGENTS.md": Response(200, {}, b"- Use uv.\n"),
        f"octo/app/{SHA}/CLAUDE.md": Response(200, {}, b"AGENTS.md"),
        f"octo/app/{SHA}/api/CLAUDE.md": Response(200, {}, b"../CLAUDE.md"),
        f"octo/app/{SHA}/.github/copilot-instructions.md": Response(200, {}, b"../../x.md"),
    }
    github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    files = github_files.index(tmp_path)
    cutoff = files[files.snapshot == "cutoff"].set_index("path")
    assert cutoff.link_to.dropna().to_dict() == {"CLAUDE.md": "AGENTS.md", "api/CLAUDE.md": "AGENTS.md"}
    assert cutoff.skipped[".github/copilot-instructions.md"] == "broken_link"
    saved = tmp_path / "octo__app" / "cutoff"
    assert (saved / "CLAUDE.md").read_bytes() == (saved / "api" / "CLAUDE.md").read_bytes() == b"- Use uv.\n"


@pytest.mark.parametrize(
    ("status", "expected"),
    [(403, "no_access"), (409, "empty_repository"), (451, "no_access")],
)
def test_permanent_answers_get_their_own_status(tmp_path: Path, status: int, expected: str) -> None:
    fake = FakeGitHub({f"/repos/octo/app/{COMMITS}": Response(status, {}, b"{}")})
    outcome = github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    assert outcome[expected] == 1


def test_a_secondary_rate_limit_403_is_waited_out_not_recorded(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commits = f"/repos/octo/app/{COMMITS}"
    secondary = Response(403, {}, b'{"message": "You have exceeded a secondary rate limit."}')
    fake.answers[commits] = [secondary, fake.answers[commits]]
    sleeps: list[float] = []
    outcome = github_files.run(client(fake, sleeps=sleeps), REPOSITORIES.head(1), tmp_path)
    assert outcome["fetched"] == 1
    assert sleeps == [github_files.RATE_LIMIT_PAUSE_SECONDS + 1]


def test_a_reset_in_the_past_still_rests_the_token(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commits = f"/repos/octo/app/{COMMITS}"
    spent = Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "900"}, b"")
    fake.answers[commits] = [spent, fake.answers[commits]]
    sleeps: list[float] = []
    github_files.run(client(fake, sleeps=sleeps), REPOSITORIES.head(1), tmp_path)
    assert sleeps == [github_files.MIN_REST_SECONDS + 1]


def test_all_tokens_spent_waits_for_the_first_to_reset(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commits = f"/repos/octo/app/{COMMITS}"
    late = Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1100"}, b"")
    early = Response(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1050"}, b"")
    fake.answers[commits] = [late, early, fake.answers[commits]]
    sleeps: list[float] = []
    github_files.run(client(fake, (TOKEN, OTHER_TOKEN), sleeps), REPOSITORIES.head(1), tmp_path)
    assert sleeps == [51.0]
    assert fake.requests[2][1]["Authorization"] == f"Bearer {OTHER_TOKEN}"


def test_a_raw_429_is_retried_a_bounded_number_of_times(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    fake.answers[f"octo/app/{SHA}/AGENTS.md"] = Response(429, {"retry-after": "2"}, b"")
    outcome = github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    assert outcome["failed"] == 1
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert manifest is not None and "HTTP 429 on raw file AGENTS.md" in manifest["reason"]


def test_an_unexpected_error_is_recorded_as_a_failure_with_its_type(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    fake.answers[f"/repos/octo/app/{COMMITS}"] = ok([{"no_sha": True}])
    outcome = github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    assert outcome["failed"] == 1
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert manifest is not None and manifest["reason"].startswith("KeyError")


def test_a_network_error_is_a_failure_whose_message_carries_no_token(tmp_path: Path) -> None:
    def broken(url: str, headers: Mapping[str, str]) -> Response:
        raise github_files.TransientError("network error: URLError")

    github_client = GitHub((TOKEN,), transport=broken, sleep=lambda _: None, clock=lambda: 1000.0)
    outcome = github_files.run(github_client, REPOSITORIES.head(1), tmp_path)
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert outcome["failed"] == 1 and manifest is not None and TOKEN not in json.dumps(manifest)


def test_an_old_manifest_or_a_half_fetched_repository_is_fetched_again(tmp_path: Path) -> None:
    old = tmp_path / "octo__app"
    github_files.write_manifest(
        old, {"repo_id": 1, "full_name": "octo/app", "status": "fetched", "files": []}
    )
    (tmp_path / "gone__repo" / "cutoff").mkdir(parents=True)
    outcome = github_files.run(client(FakeGitHub(answers())), REPOSITORIES.head(2), tmp_path)
    assert (outcome["skipped_already_final"], outcome["fetched"], outcome["not_found"]) == (0, 1, 1)


@pytest.mark.parametrize(
    "path",
    [
        "docs/../AGENTS.md",
        "con/AGENTS.md",
        "docs./CLAUDE.md",
        "a /CLAUDE.md",
        "x/NUL.txt/AGENTS.md",
        "a:b/AGENTS.md",
    ],
)
def test_unsafe_paths(path: str) -> None:
    assert github_files.UNSAFE_PATH.search(path)


@pytest.mark.parametrize(
    "path", [".github/workflows/ci.yml", "AGENTS.md", ".claude/skills/a/SKILL.md", "console/CLAUDE.md"]
)
def test_safe_paths(path: str) -> None:
    assert not github_files.UNSAFE_PATH.search(path)


def test_a_path_differing_only_in_case_is_skipped(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    tree = [
        {"path": "docs/CLAUDE.md", "type": "blob", "size": 10, "sha": "b1"},
        {"path": "Docs/CLAUDE.md", "type": "blob", "size": 10, "sha": "b2"},
    ]
    fake.answers |= {
        f"/repos/octo/app/git/trees/{SHA}": ok({"tree": tree}),
        f"octo/app/{SHA}/docs/CLAUDE.md": Response(200, {}, b"- one"),
        f"octo/app/{SHA}/Docs/CLAUDE.md": Response(200, {}, b"- two"),
    }
    github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    files = github_files.index(tmp_path)
    cutoff = files[files.snapshot == "cutoff"].set_index("path")
    assert cutoff.skipped.dropna().to_dict() == {"Docs/CLAUDE.md": "unsafe_path"}
    assert (tmp_path / "octo__app" / "cutoff" / "docs" / "CLAUDE.md").read_bytes() == b"- one"


def test_counts_report_snapshot_commits_later_than_their_snapshot(tmp_path: Path) -> None:
    github_files.run(client(FakeGitHub(answers())), REPOSITORIES.head(1), tmp_path)
    summary = github_files.counts(github_files.index(tmp_path))
    assert [summary[name]["commit_after_until"] for name in github_files.SNAPSHOTS] == [1, 1, 0]


def test_a_renamed_repository_downloads_files_under_its_current_name(tmp_path: Path) -> None:
    fake = FakeGitHub(answers())
    commit = {"sha": SHA, "html_url": f"https://github.com/octo/app-renamed/commit/{SHA}"}
    fake.answers[f"/repos/octo/app/{COMMITS}"] = ok(
        [commit | {"commit": {"committer": {"date": "2026-03-30"}}}]
    )
    fake.answers[f"octo/app-renamed/{SHA}/AGENTS.md"] = Response(200, {}, b"- Use uv.")
    github_files.run(client(fake), REPOSITORIES.head(1), tmp_path)
    manifest = github_files.read_manifest(tmp_path / "octo__app")
    assert manifest is not None and manifest["current_name"] == "octo/app-renamed"
    assert (tmp_path / "octo__app" / "cutoff" / "AGENTS.md").read_bytes() == b"- Use uv."
