"""Instruction, CI workflow and build files of the evaluation repositories, as they were at the split dates.

AIDev has no file contents, so this small mining step reads them from GitHub. Repositories: those with at
least `MIN_HUMAN_INLINE_COMMENTS` human inline review comments (`core.accounts`), the stand-in for the rules
learner's evaluation sample until the corpus (PRF-34) gives the exact list. The list is saved once to
`repositories.parquet` and reused, so every run fetches the same repositories.

Per repository and snapshot in `SNAPSHOTS` (before the validation start, before the test start and at the
AIDev cutoff, so a model or baseline with cutoff T reads files that existed before T), at the last commit
of the default branch until that time:
- 1 API call for that commit and 1 for its recursive tree (none when two snapshots share a commit);
- each wanted file from `raw.githubusercontent.com` (not counted against the API limit), each blob once per
  repository: instruction files (`core.instruction_files.INSTRUCTION_FILES`, text files only),
  `.github/workflows/*.yml`, and the root build files in `BUILD_FILES`. A symbolic link (often `CLAUDE.md`
  to `AGENTS.md`) is saved with the content of the file it points to, and `link_to` names that file.
Files are saved raw under `data/mined/github_files/<owner>__<name>/<snapshot>/`, with a `manifest.json`
written last; `index.parquet` lists every file of every snapshot of every manifest.

Resumable: a repository whose manifest is final (fetched, or a permanent failure such as a deleted
repository) is skipped; transient failures are logged with their reason and retried on the next run. Rate
limits: the limit headers are read on every call; a token at its limit rests until its reset, the next
token is used, and the run sleeps only when all tokens are spent. Tokens come only from `core.config` and
are sent only in the `Authorization` header of API calls: never printed, logged or written.

`uv run python -m core.github_files --limit 100` (dry run), then without `--limit`. Counts: `core/README.md`.
"""

import argparse
import http.client
import json
import logging
import posixpath
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote, urlencode

import duckdb
import pandas as pd

from core import accounts, aidev
from core.config import (
    AIDEV_CUTOFF,
    TIME_SPLIT_TEST_START,
    TIME_SPLIT_VALIDATION_START,
    github_files_paths,
    github_tokens,
    load_settings,
)
from core.instruction_files import INSTRUCTION_FILES, INSTRUCTION_TEXT_PATTERN

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "pr_reviews", "pr_review_comments", "repository")
MIN_HUMAN_INLINE_COMMENTS = 20
"""Repositories with at least this many human inline review comments are fetched."""

API_URL = "https://api.github.com"
RAW_URL = "https://raw.githubusercontent.com"
USER_AGENT = "github-files-fetcher"
REQUEST_TIMEOUT_SECONDS = 30
MAX_ATTEMPTS = 3
"""Tries per request on server errors and network errors before the repository counts as failed."""
RETRY_PAUSE_SECONDS = 5
RATE_LIMIT_PAUSE_SECONDS = 60
"""Wait after a rate-limit answer that gives no reset time (GitHub's advice for secondary limits)."""
MIN_REST_SECONDS = 5
"""Shortest rest of a spent token, so a local clock ahead of GitHub's never makes a tight retry loop."""
MAX_FILE_BYTES = 1_000_000
"""Larger files are listed in the manifest but not downloaded."""
SNAPSHOTS = {
    "before_validation": f"{TIME_SPLIT_VALIDATION_START - timedelta(days=1)}T23:59:59Z",
    "before_test": f"{TIME_SPLIT_TEST_START - timedelta(days=1)}T23:59:59Z",
    "cutoff": f"{AIDEV_CUTOFF}T23:59:59Z",
}
"""Snapshot name -> last commit time it includes. The split dates are first days, so their snapshots end the
day before; the AIDev cutoff is inclusive."""
CUTOFF = "cutoff"
SYMLINK_MODE = "120000"
MAX_LINK_HOPS = 5

INSTRUCTION = "instruction"
WORKFLOW = "workflow"
BUILD = "build"
WORKFLOW_PATTERN = re.compile(r"^\.github/workflows/[^/]+\.ya?ml$")
BUILD_FILES = ("package.json", "pyproject.toml", "Makefile", "tox.ini", ".pre-commit-config.yaml")
"""Build files that define commands, read at the repository root only."""
KEY_FOLDERS = frozenset({".github", ".claude", ".cursor"})
"""Root folders read in full when the recursive tree of a repository is truncated."""
UNSAFE_PATH = re.compile(
    r'(^|/)\.\.?(/|$)|[<>:"\\|?*\x00-\x1f]|[. ](/|$)|(^|/)(con|prn|aux|nul|com\d|lpt\d)(\.[^/]*)?(/|$)',
    re.IGNORECASE,
)
"""Paths that could leave the repository folder or that Windows cannot store (reserved names, segments
ending in a dot or space). Paths that differ only in case from an earlier one are skipped as well."""

FETCHED = "fetched"
NOT_FOUND = "not_found"
NO_COMMIT = "no_commit_before_cutoff"
NO_ACCESS = "no_access"
EMPTY = "empty_repository"
FAILED = "failed"
FINAL_STATUSES = frozenset({FETCHED, NOT_FOUND, NO_ACCESS, EMPTY, NO_COMMIT})
"""Manifests with these statuses are not fetched again."""
MANIFEST = "manifest.json"

TOO_LARGE = "too_large"
UNSAFE = "unsafe_path"
MISSING = "missing_at_commit"
BROKEN_LINK = "broken_link"


@dataclass(frozen=True)
class Response:
    """One HTTP answer."""

    status: int
    headers: Mapping[str, str]
    body: bytes


Transport = Callable[[str, Mapping[str, str]], Response]
"""Sends one GET request (URL, headers) and returns the answer; tests replace it."""


class PermanentError(Exception):
    """The repository cannot be fetched now or later; `status` says why."""

    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status


class TokenRejectedError(RuntimeError):
    """GitHub refused a token (HTTP 401): the run stops, since every repository would fail."""


class TransientError(Exception):
    """The request failed after every retry; the repository is tried again on the next run."""


def urllib_transport(url: str, headers: Mapping[str, str]) -> Response:
    """Send a GET request with the standard library; HTTP errors come back as answers, not exceptions."""
    request = urllib.request.Request(url, headers=dict(headers))
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as answer:
            return Response(answer.status, {k.lower(): v for k, v in answer.headers.items()}, answer.read())
    except urllib.error.HTTPError as error:
        return Response(error.code, {k.lower(): v for k, v in error.headers.items()}, error.read())
    except (OSError, http.client.HTTPException) as error:
        raise TransientError(f"network error: {type(error).__name__}") from None


@dataclass
class GitHub:
    """GitHub API and raw-file client that rotates tokens and respects rate limits."""

    tokens: Sequence[str] = field(repr=False)
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    api_calls: int = 0
    raw_calls: int = 0
    rate_limit_waits: int = 0
    _resting_until: dict[int, float] = field(default_factory=dict, repr=False)
    _current: int = field(default=0, repr=False)

    def api(self, path: str, params: Mapping[str, str] | None = None) -> Any:
        """The JSON answer of one API GET."""
        url = f"{API_URL}{path}" + (f"?{urlencode(params)}" if params else "")
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            token = self._token()
            headers = {
                "Accept": "application/vnd.github+json",
                "User-Agent": USER_AGENT,
                "Authorization": f"Bearer {self.tokens[token]}",
            }
            self.api_calls += 1
            answer = self.transport(url, headers)
            if self._rate_limited(answer, token):
                continue
            if answer.status == 200:
                return json.loads(answer.body)
            _raise_permanent(answer, path)
            attempt += 1
            if attempt < MAX_ATTEMPTS:
                self.sleep(RETRY_PAUSE_SECONDS * attempt)
        raise TransientError(f"HTTP {answer.status} on {path} after {MAX_ATTEMPTS} tries")

    def raw(self, full_name: str, sha: str, path: str) -> bytes | None:
        """One file at a commit, or None if it is not there."""
        url = f"{RAW_URL}/{full_name}/{sha}/{quote(path)}"
        attempt = 0
        while attempt < MAX_ATTEMPTS:
            self.raw_calls += 1
            answer = self.transport(url, {"User-Agent": USER_AGENT})
            if answer.status == 200:
                return answer.body
            if answer.status == 404:
                return None
            attempt += 1
            if answer.status == 429:
                self.rate_limit_waits += 1
                self.sleep(_retry_after(answer) or RATE_LIMIT_PAUSE_SECONDS)
            elif attempt < MAX_ATTEMPTS:
                self.sleep(RETRY_PAUSE_SECONDS * attempt)
        raise TransientError(f"HTTP {answer.status} on raw file {path} after {MAX_ATTEMPTS} tries")

    def _token(self) -> int:
        """The index of a token that is not resting, sleeping until one is free if all are."""
        now = self.clock()
        for offset in range(len(self.tokens)):
            index = (self._current + offset) % len(self.tokens)
            if self._resting_until.get(index, 0) <= now:
                self._current = index
                return index
        index = min(self._resting_until, key=self._resting_until.__getitem__)
        wake = self._resting_until.pop(index)
        self.rate_limit_waits += 1
        logger.info("All tokens at their rate limit; waiting %.0f s", wake - now)
        self.sleep(max(wake - now, 0) + 1)
        self._current = index
        return index

    def _rate_limited(self, answer: Response, token: int) -> bool:
        """Note when a token must rest; true if this answer was a rate-limit refusal to retry."""
        headers = answer.headers
        spent = headers.get("x-ratelimit-remaining") == "0"
        secondary = answer.status == 403 and b"rate limit" in answer.body.lower()
        refused = answer.status == 429 or (
            answer.status == 403 and (spent or secondary or "retry-after" in headers)
        )
        if spent or refused:
            now = self.clock()
            wait = _retry_after(answer)
            reset = float(headers["x-ratelimit-reset"]) if "x-ratelimit-reset" in headers else None
            if wait:
                until = now + wait
            elif reset:
                until = max(reset, now + MIN_REST_SECONDS)
            else:
                until = now + RATE_LIMIT_PAUSE_SECONDS
            self._resting_until[token] = until
        return refused


def _retry_after(answer: Response) -> float | None:
    """The `Retry-After` wait in seconds, if the answer gives one."""
    value = answer.headers.get("retry-after")
    return float(value) if value and value.isdigit() else None


def _raise_permanent(answer: Response, path: str) -> None:
    """Raise `PermanentError` for answers that will not change on a retry."""
    if answer.status == 404:
        raise PermanentError(NOT_FOUND, f"HTTP 404 on {path}")
    if answer.status == 451:
        raise PermanentError(NO_ACCESS, f"HTTP 451 on {path} (blocked for legal reasons)")
    if answer.status == 409:
        raise PermanentError(EMPTY, f"HTTP 409 on {path} (empty repository)")
    if answer.status == 401:
        raise TokenRejectedError(
            "GitHub rejected a token in GITHUB_TOKENS (HTTP 401); check the tokens in .env"
        )
    if answer.status == 403:
        raise PermanentError(NO_ACCESS, f"HTTP 403 on {path} (no access)")


def file_group(path: str) -> tuple[str, str] | None:
    """(group, kind) of a repository path we want, or None."""
    if WORKFLOW_PATTERN.match(path):
        return WORKFLOW, "workflow"
    if path in BUILD_FILES:
        return BUILD, path
    if re.search(INSTRUCTION_TEXT_PATTERN, path):
        for kind, pattern in INSTRUCTION_FILES.items():
            if re.search(pattern, path):
                return INSTRUCTION, kind
    return None


def repository_folder(folder: Path, full_name: str) -> Path:
    """The folder of one repository: `<owner>__<name>`."""
    return folder / full_name.replace("/", "__")


def fetch_repository(client: GitHub, full_name: str, target: Path) -> dict:
    """Fetch one repository's wanted files at every snapshot into `target`; return its manifest."""
    snapshots: dict[str, dict] = {}
    current_name = full_name
    trees: dict[str, tuple[list[dict], bool]] = {}
    blobs: dict[str, bytes | None] = {}
    for name, until in SNAPSHOTS.items():
        commits = client.api(f"/repos/{full_name}/commits", {"until": until, "per_page": "1"})
        if not commits:
            snapshots[name] = {"until": until, "commit_sha": None, "files": []}
            continue
        sha = commits[0]["sha"]
        current_name = current_name_of(commits[0], current_name)
        if sha not in trees:
            tree = client.api(f"/repos/{full_name}/git/trees/{sha}", {"recursive": "1"})
            items = tree.get("tree", [])
            if tree.get("truncated"):
                items = complete_truncated_tree(client, full_name, sha, items)
            trees[sha] = (items, bool(tree.get("truncated")))
        items, truncated = trees[sha]
        snapshots[name] = {
            "until": until,
            "commit_sha": sha,
            "commit_date": commits[0]["commit"]["committer"]["date"],
            "tree_truncated": truncated,
            "files": fetch_files(client, current_name, sha, items, target / name, blobs),
        }
    if not any(snapshot["commit_sha"] for snapshot in snapshots.values()):
        return {"status": NO_COMMIT, "reason": f"no commit on the default branch until {SNAPSHOTS[CUTOFF]}"}
    return {"status": FETCHED, "reason": None, "current_name": current_name, "snapshots": snapshots}


def current_name_of(commit: Mapping[str, Any], full_name: str) -> str:
    """The repository's current name, from a commit's `html_url`: raw file URLs do not follow renames."""
    match = re.match(r"https://github\.com/([^/]+/[^/]+)/commit/", commit.get("html_url") or "")
    return match.group(1) if match else full_name


def fetch_files(
    client: GitHub, full_name: str, sha: str, items: list[dict], target: Path, blobs: dict[str, bytes | None]
) -> list[dict]:
    """Download the wanted files of one tree into `target` (each blob once, through `blobs`); list them."""
    by_path = {item["path"]: item for item in items}

    def content(item: dict) -> bytes | None:
        key = item.get("sha") or f"{sha}:{item['path']}"
        if key not in blobs:
            blobs[key] = client.raw(full_name, sha, item["path"])
        return blobs[key]

    files = []
    seen: set[str] = set()
    for item in items:
        path = item["path"]
        group = file_group(path) if item.get("type") == "blob" else None
        if group is None:
            continue
        collides = path.lower() in seen
        seen.add(path.lower())
        entry = {"path": path, "group": group[0], "kind": group[1], "size": item.get("size")}
        entry |= {"link_to": None, "skipped": None}
        source = item
        if item.get("mode") == SYMLINK_MODE:
            source = follow_link(item, by_path, content)
            entry["link_to"] = source["path"] if source else None
        if collides or UNSAFE_PATH.search(path):
            entry["skipped"] = UNSAFE
        elif source is None:
            entry["skipped"] = BROKEN_LINK
        elif (source.get("size") or 0) > MAX_FILE_BYTES:
            entry["skipped"] = TOO_LARGE
        else:
            body = content(source)
            if body is None:
                entry["skipped"] = MISSING
            else:
                entry["size"] = len(body)
                local = target / PurePosixPath(path)
                local.parent.mkdir(parents=True, exist_ok=True)
                local.write_bytes(body)
        files.append(entry)
    return files


def follow_link(
    item: dict, by_path: Mapping[str, dict], content: Callable[[dict], bytes | None]
) -> dict | None:
    """The tree item a symbolic link finally points to, or None if it leaves the tree or loops."""
    for _ in range(MAX_LINK_HOPS):
        if item.get("mode") != SYMLINK_MODE:
            return item if item.get("type") == "blob" else None
        body = content(item)
        if body is None:
            return None
        link = body.decode("utf-8", errors="replace").strip()
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(item["path"]), link))
        if resolved.startswith("../") or resolved == ".." or link.startswith("/") or resolved not in by_path:
            return None
        item = by_path[resolved]
    return None


def complete_truncated_tree(client: GitHub, full_name: str, sha: str, items: list[dict]) -> list[dict]:
    """Add the root files and every file under `KEY_FOLDERS`, which a truncated recursive tree may miss.

    Nested instruction files elsewhere in a truncated tree can still be missing; the manifest keeps the flag.
    """
    root = client.api(f"/repos/{full_name}/git/trees/{sha}")["tree"]
    found = {item["path"]: item for item in items}
    found |= {item["path"]: item for item in root if item.get("type") == "blob"}
    for folder in (item for item in root if item.get("type") == "tree" and item["path"] in KEY_FOLDERS):
        subtree = client.api(f"/repos/{full_name}/git/trees/{folder['sha']}", {"recursive": "1"})["tree"]
        found |= {
            f"{folder['path']}/{item['path']}": item | {"path": f"{folder['path']}/{item['path']}"}
            for item in subtree
        }
    return list(found.values())


def read_manifest(target: Path) -> dict | None:
    """The saved manifest of one repository, if any."""
    path = target / MANIFEST
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def write_manifest(target: Path, manifest: dict) -> None:
    """Save a manifest; written to a temporary name first, so a crash never leaves half a manifest."""
    target.mkdir(parents=True, exist_ok=True)
    temporary = target / f"{MANIFEST}.tmp"
    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    temporary.replace(target / MANIFEST)


def run(client: GitHub, repositories: pd.DataFrame, folder: Path, limit: int | None = None) -> dict:
    """Fetch every repository in the list (or the first `limit`), skipping final manifests; count the run."""
    selected = repositories.head(limit) if limit is not None else repositories
    outcome = {"repositories": len(selected), "skipped_already_final": 0}
    outcome |= dict.fromkeys((FETCHED, NOT_FOUND, NO_ACCESS, EMPTY, NO_COMMIT, FAILED), 0)
    for done, (repo_id, full_name) in enumerate(zip(selected.repo_id, selected.full_name, strict=True), 1):
        target = repository_folder(folder, full_name)
        previous = read_manifest(target)
        if (
            previous
            and previous["status"] in FINAL_STATUSES
            and ("snapshots" in previous or previous["status"] != FETCHED)
        ):
            outcome["skipped_already_final"] += 1
            continue
        try:
            manifest = fetch_repository(client, full_name, target)
        except PermanentError as error:
            manifest = {"status": error.status, "reason": str(error)}
        except TransientError as error:
            manifest = {"status": FAILED, "reason": str(error)}
        except (OSError, ValueError, KeyError, TypeError) as error:
            manifest = {"status": FAILED, "reason": f"{type(error).__name__}: {error}"}
        manifest = {"repo_id": int(repo_id), "full_name": full_name} | manifest
        write_manifest(target, manifest)
        outcome[manifest["status"]] += 1
        if manifest["status"] != FETCHED:
            logger.warning("%s: %s (%s)", full_name, manifest["status"], manifest["reason"])
        if done % 25 == 0:
            logger.info("%d of %d repositories, %d API calls", done, len(selected), client.api_calls)
    return outcome | {
        "api_calls": client.api_calls,
        "raw_calls": client.raw_calls,
        "rate_limit_waits": client.rate_limit_waits,
    }


def index(folder: Path) -> pd.DataFrame:
    """One row per repository, snapshot and wanted file (a repository or snapshot with no file: one row)."""
    rows = []
    for path in sorted(folder.glob(f"*/{MANIFEST}")):
        manifest = json.loads(path.read_text(encoding="utf-8"))
        repository = {
            "repo_id": manifest["repo_id"],
            "full_name": manifest["full_name"],
            "status": manifest["status"],
            "reason": manifest.get("reason"),
        }
        snapshots = manifest.get("snapshots") or {None: {}}
        for name, snapshot in snapshots.items():
            base = repository | {
                "snapshot": name,
                "until": snapshot.get("until"),
                "commit_sha": snapshot.get("commit_sha"),
                "commit_date": snapshot.get("commit_date"),
                "tree_truncated": snapshot.get("tree_truncated"),
            }
            for entry in snapshot.get("files") or [{}]:
                local = None
                if "path" in entry and not entry["skipped"]:
                    local = (path.parent / name / entry["path"]).relative_to(folder).as_posix()
                rows.append(
                    base
                    | {key: entry.get(key) for key in ("path", "group", "kind", "size", "link_to", "skipped")}
                    | {"local_path": local}
                )
    return pd.DataFrame(rows)


def counts(files: pd.DataFrame) -> dict:
    """Repositories per status; per snapshot, repositories with a commit and with each kind of file."""
    if files.empty:
        return {"repositories": 0}
    repos = files.groupby("full_name")
    summary = {
        "repositories": int(repos.ngroups),
        "by_status": {k: int(v) for k, v in repos.status.first().value_counts().items()},
        "fetched": int(files[files.status == FETCHED].full_name.nunique()),
    }
    for name in SNAPSHOTS:
        snapshot = files[(files.snapshot == name) & files.commit_sha.notna()]
        kept = snapshot[snapshot.path.notna() & snapshot.skipped.isna()]

        def with_group(group: str, kept: pd.DataFrame = kept) -> int:
            return int(kept[kept.group == group].full_name.nunique())

        summary[name] = {
            "until": SNAPSHOTS[name],
            "with_commit": int(snapshot.full_name.nunique()),
            "commit_after_until": int(
                snapshot[
                    pd.to_datetime(snapshot.commit_date) > pd.Timestamp(SNAPSHOTS[name])
                ].full_name.nunique()
            ),
            "with_instruction_file": with_group(INSTRUCTION),
            "with_workflow": with_group(WORKFLOW),
            "with_build_file": with_group(BUILD),
            "tree_truncated": int(snapshot.groupby("full_name").tree_truncated.first().fillna(False).sum()),
            "files": int(len(kept)),
            "links_followed": int(kept.link_to.notna().sum()),
            "files_skipped": {k: int(v) for k, v in snapshot.skipped.value_counts().items()},
            "repositories_by_instruction_kind": {
                k: int(v)
                for k, v in kept[kept.group == INSTRUCTION].groupby("kind").full_name.nunique().items()
            },
            "repositories_by_build_file": {
                k: int(v) for k, v in kept[kept.group == BUILD].groupby("kind").full_name.nunique().items()
            },
        }
    return summary


def build_repositories(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Repositories with at least `MIN_HUMAN_INLINE_COMMENTS` human inline comments, most comments first."""
    accounts.register(con)
    return con.execute(
        f"""
        SELECT p.repo_id, r.full_name, count(*) AS human_inline_comments
        FROM pr_review_comments c
        JOIN pr_reviews v ON v.id = c.pull_request_review_id
        JOIN pull_request p ON p.id = v.pr_id
        JOIN repository r ON r.id = p.repo_id
        WHERE account_group(c."user", p."user", p.agent, c.in_reply_to_id IS NULL) = '{accounts.Group.HUMAN}'
        GROUP BY p.repo_id, r.full_name
        HAVING count(*) >= {MIN_HUMAN_INLINE_COMMENTS}
        ORDER BY human_inline_comments DESC, p.repo_id
        """
    ).df()


def main(argv: Sequence[str] | None = None) -> None:
    """Fetch the files of the evaluation repositories (`--limit N` for a dry run on the first N)."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, default=None, help="fetch only the first N repositories")
    limit = parser.parse_args(argv).limit
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = github_files_paths(settings.data_dir)
    if not paths.repositories.is_file():
        paths.folder.mkdir(parents=True, exist_ok=True)
        con = aidev.connect(base=settings.aidev_base, tables=TABLES)
        build_repositories(con).to_parquet(paths.repositories, index=False)
        logger.info("Saved the repository list to %s", paths.repositories)
    repositories = pd.read_parquet(paths.repositories)
    started = time.time()
    outcome = run(GitHub(github_tokens()), repositories, paths.folder, limit)
    files = index(paths.folder)
    files.to_parquet(paths.index, index=False)
    summary = {"last_run": outcome | {"limit": limit, "seconds": round(time.time() - started)}} | counts(
        files
    )
    paths.steps.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    logger.info("%s", json.dumps(summary, indent=2))
    logger.info("Saved %s and %s", paths.index, paths.steps)


if __name__ == "__main__":
    main()
