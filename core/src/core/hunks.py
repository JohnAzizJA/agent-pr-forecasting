"""A PR's cumulative diff (base to head) at any commit, and each inline review comment matched to its hunk.

AIDev only has per-commit patches (`pr_commit_details.patch`, each against its parent commit). A reviewer
sees the PR's cumulative diff at the head when they comment, so this module stacks a file's patches in
commit order (`core.commits`) to rebuild that diff:
- the file is kept as a list of lines, each either an unchanged base line (by its number in the base file)
  or a line the PR added (with its text). Each patch is applied to that list; every context and removed
  line is checked against the text the list expects, so a wrong order or a missing commit fails loudly;
- the cumulative diff compares that list with the base and cuts it into hunks the way `git diff` does
  (`CONTEXT_LINES` unchanged lines around each change, hunks merged when closer than twice that).

Review comments have no line columns. Each `diff_hunk` is one hunk of the PR diff at the comment's
`original_commit_id` (the head when it was written; `commit_id` moves to later commits), cut off at the
commented line, so the line comes from the `@@ -a,b +c,d @@` header plus the lines below it. A comment is
matched to the rebuilt hunk of its file that contains that line, at its `original_commit_id`.

Diffs that cannot be rebuilt are dropped and counted with their reason (`Reason`). Run it with
`uv run python -m core.hunks` after `core.commits` and `core.commit_details`. Rates and caveats are in
`core/README.md`.
"""

import csv
import json
import logging
import re
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Protocol

import duckdb

from core import aidev, commit_details
from core import commits as commit_order
from core.config import SEED, interim_paths, load_settings

logger = logging.getLogger(__name__)

TABLES = ("pull_request", "repository", "pr_reviews", "pr_review_comments")
CONTEXT_LINES = 3
"""Unchanged lines `git diff` and GitHub show around each change."""
FILE_LIST_LIMIT = 300
"""GitHub lists at most this many files per commit; a commit at the limit may be missing files."""
DETAILS_COMMIT_LIMIT = 30
"""AIDev has file details for at most this many commits per PR (the first ones)."""
CHECK_SAMPLE_PRS = 50
"""PRs in the hand-check sheet."""

HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
NO_NEWLINE_MARK = "\\"
NO_NEWLINE = "\n\\ No newline at end of file"
"""Appended to a line's text when the diff marks it as having no final newline, so `b` without a
newline and `b` with one count as different lines, as git counts them."""
RENAMED_STATUSES = frozenset({"renamed", "copied"})
CONFLICTING = "conflicting"
"""Status given to a file that has two different rows in one commit of the cut."""

ADDED, REMOVED, CONTEXT = "+", "-", " "
OLD_SIDE, NEW_SIDE = "LEFT", "RIGHT"


class Reason(StrEnum):
    """Why a diff or a comment could not be rebuilt or matched."""

    NOT_IN_COMMIT_ORDER = "PR not in core.commits (force-pushed or no commits)"
    COMMIT_NOT_IN_PR = "the comment's original_commit_id is not one of the PR's commits"
    COMMIT_WITHOUT_DETAILS = (
        f"a commit up to it has no file details (beyond the first {DETAILS_COMMIT_LIMIT}, or missing)"
    )
    CONFLICTING_ROWS = "a file has two different rows in one commit, so its patch is unknown"
    MERGE_FROM_MAIN = "a merge-from-main commit up to it mixes the base branch into the patches"
    FILE_LIST_CUT = f"a commit up to it lists {FILE_LIST_LIMIT} files, so its file list may be cut"
    MISSING_PATCH = "a file changed lines but has no patch (very large or license-masked)"
    RENAMED = "a file was renamed or copied (its old name is not in AIDev)"
    PATCH_DOES_NOT_FIT = "a patch does not fit the file rebuilt from the earlier patches"
    NO_DIFF_HUNK = "the comment has no diff_hunk"
    BAD_DIFF_HUNK = "the comment's diff_hunk has no @@ header"
    FILE_NOT_IN_DIFF = "the comment's file is not in the rebuilt diff"
    LINE_NOT_IN_HUNK = "the commented line is in no rebuilt hunk"


class RebuildError(Exception):
    """A file's diff cannot be rebuilt from its patches."""

    def __init__(self, reason: Reason, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else str(reason))
        self.reason = reason


@dataclass(frozen=True)
class Line:
    """One line of a hunk: its kind (`+`, `-` or space) and text (None for a base line never seen)."""

    kind: str
    text: str | None


@dataclass(frozen=True)
class Hunk:
    """One hunk of a file's cumulative diff, with its `@@ -old_start,old_lines +new_start,new_lines @@`."""

    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    lines: tuple[Line, ...]

    @property
    def added(self) -> int:
        """Lines the hunk adds."""
        return sum(line.kind == ADDED for line in self.lines)

    @property
    def removed(self) -> int:
        """Lines the hunk removes."""
        return sum(line.kind == REMOVED for line in self.lines)

    def covers(self, side: str, line: int) -> bool:
        """Whether `line` of the old (`LEFT`) or new (`RIGHT`) file falls inside this hunk."""
        start, count = (
            (self.old_start, self.old_lines) if side == OLD_SIDE else (self.new_start, self.new_lines)
        )
        return start <= line < start + max(count, 1)


@dataclass(frozen=True)
class FilePatch:
    """One file's row of one commit in `pr_commit_details`."""

    filename: str
    status: str | None
    patch: str | None
    additions: int | None
    deletions: int | None


@dataclass(frozen=True)
class CommitPatches:
    """One commit of a PR in order, with its file patches (None when AIDev has no details for it)."""

    sha: str
    merge_from_main: bool
    files: tuple[FilePatch, ...] | None


@dataclass(frozen=True)
class CommentLine:
    """Where a review comment points, read from its `diff_hunk`."""

    side: str
    line: int
    old_start: int
    new_start: int
    lines: tuple[Line, ...]


@dataclass
class _FileState:
    """A file as rebuilt so far: base line numbers (int) and added lines (str), plus base text seen.

    `ended` is True once the base file's last line is known: for a new file (no base lines), or when a
    patch reached the end of the file. Until then, more base lines may follow the last one seen.
    """

    ended: bool
    lines: list[int | str] = field(default_factory=list)
    next_base: int = 1
    base_text: dict[int, str] = field(default_factory=dict)

    def extend_to(self, length: int) -> None:
        """Make the list at least `length` lines long with the base lines that follow."""
        while len(self.lines) < length:
            if self.ended:
                raise RebuildError(Reason.PATCH_DOES_NOT_FIT, "patch reaches past the end of the file")
            self.lines.append(self.next_base)
            self.next_base += 1

    def end_at(self, length: int) -> None:
        """Record that the file, as rebuilt so far, is exactly `length` lines long."""
        self.extend_to(length)
        if len(self.lines) != length:
            raise RebuildError(Reason.PATCH_DOES_NOT_FIT, "file end differs from an earlier patch")
        self.ended = True

    def check_text(self, item: int | str, text: str) -> None:
        """Fail if a context or removed line does not match what the file holds there."""
        if isinstance(item, str):
            if item != text:
                raise RebuildError(Reason.PATCH_DOES_NOT_FIT, "line text differs from an earlier added line")
        elif self.base_text.setdefault(item, text) != text:
            raise RebuildError(Reason.PATCH_DOES_NOT_FIT, f"base line {item} differs from an earlier patch")


@dataclass
class PatchHunk:
    """One hunk of a per-commit patch, and whether it reaches the end of the old file."""

    old_start: int
    old_lines: int
    lines: list[tuple[str, str]]
    ends_file: bool = False


def parse_patch(patch: str) -> list[PatchHunk]:
    """The hunks of a unified-diff patch, with "No newline at end of file" kept on the line it marks.

    A hunk reaches the end of the old file when fewer than `CONTEXT_LINES` unchanged lines follow its
    last change (diffs show that many unless the file ends), or when an old line has no final newline.
    """
    hunks: list[PatchHunk] = []
    for raw in patch.split("\n"):
        header = HEADER.match(raw)
        if header:
            hunks.append(PatchHunk(int(header[1]), int(header[2] if header[2] is not None else 1), []))
        elif hunks and raw and raw[0] in (ADDED, REMOVED, CONTEXT):
            hunks[-1].lines.append((raw[0], raw[1:]))
        elif hunks and raw == "":
            hunks[-1].lines.append((CONTEXT, ""))
        elif hunks and hunks[-1].lines and raw.startswith(NO_NEWLINE_MARK):
            kind, text = hunks[-1].lines[-1]
            hunks[-1].lines[-1] = (kind, text + NO_NEWLINE)
            hunks[-1].ends_file |= kind != ADDED
        else:
            raise RebuildError(Reason.PATCH_DOES_NOT_FIT, f"unreadable patch line {raw[:40]!r}")
    for hunk in hunks:
        _trim_trailing_blank(hunk)
        trailing = 0
        for kind, _ in reversed(hunk.lines):
            if kind != CONTEXT:
                break
            trailing += 1
        hunk.ends_file |= trailing < CONTEXT_LINES
    return hunks


def _trim_trailing_blank(hunk: PatchHunk) -> None:
    """Drop the empty strings a final newline leaves, beyond the hunk's own old line count."""
    lines = hunk.lines
    while lines and lines[-1] == (CONTEXT, "") and sum(kind != ADDED for kind, _ in lines) > hunk.old_lines:
        lines.pop()


def apply_patch(state: _FileState, patch: str) -> None:
    """Apply one commit's patch of a file to its rebuilt state, checking every line it relies on."""
    hunks = parse_patch(patch)
    if hunks and hunks[-1].ends_file:
        last = hunks[-1]
        state.end_at(last.old_start + last.old_lines - (1 if last.old_lines else 0))
    for hunk in reversed(hunks):
        old_start, old_lines, lines = hunk.old_start, hunk.old_lines, hunk.lines
        start = old_start if old_lines == 0 else old_start - 1
        state.extend_to(start + old_lines)
        old = state.lines[start : start + old_lines]
        replacement: list[int | str] = []
        position = 0
        for kind, text in lines:
            if kind == ADDED:
                replacement.append(text)
                continue
            if position >= len(old):
                raise RebuildError(Reason.PATCH_DOES_NOT_FIT, "hunk longer than its header says")
            state.check_text(old[position], text)
            if kind == CONTEXT:
                replacement.append(old[position])
            position += 1
        if position != len(old):
            raise RebuildError(Reason.PATCH_DOES_NOT_FIT, "hunk shorter than its header says")
        state.lines[start : start + old_lines] = replacement


def rebuild_file(patches: Iterable[FilePatch]) -> list[Hunk]:
    """The cumulative diff of one file from its patches in commit order, as hunks."""
    states: dict[str, _FileState] = {}
    for item in patches:
        _apply_file(states, item)
    return [hunk for state in states.values() for hunk in diff_hunks(state)]


def _apply_file(states: dict[str, _FileState], item: FilePatch) -> None:
    """Apply one commit's row of a file to that file's state, creating it on first sight."""
    if item.status in RENAMED_STATUSES:
        raise RebuildError(Reason.RENAMED, item.filename)
    if item.status == CONFLICTING:
        raise RebuildError(Reason.CONFLICTING_ROWS, item.filename)
    state = states.setdefault(item.filename, _FileState(ended=item.status == "added"))
    if not item.patch:
        if (item.additions or 0) + (item.deletions or 0) > 0:
            raise RebuildError(Reason.MISSING_PATCH, item.filename)
        return
    apply_patch(state, item.patch)


@dataclass
class _Block:
    """One run of changed lines: base lines removed and lines added, from old line `old` and new `new`."""

    old: int
    new: int
    removed: list[int] = field(default_factory=list)
    added: list[str] = field(default_factory=list)


def diff_hunks(state: _FileState) -> list[Hunk]:
    """Cut the difference between the base and the rebuilt file into hunks, as `git diff` shows them.

    Changes at most `2 * CONTEXT_LINES` unchanged lines apart share a hunk, with `CONTEXT_LINES` unchanged
    lines around it. While the base file's end is unknown, base lines after the last one a patch touched
    may exist: up to `CONTEXT_LINES` of them are taken as trailing context, with unknown text.
    """
    blocks = _blocks(state)
    if not blocks:
        return []
    last_old = state.next_base - 1 + (0 if state.ended else CONTEXT_LINES)
    groups: list[list[_Block]] = []
    for block in blocks:
        if groups and block.old - _end(groups[-1][-1]) <= 2 * CONTEXT_LINES:
            groups[-1].append(block)
        else:
            groups.append([block])
    return [_hunk(state, group, last_old) for group in groups]


def _blocks(state: _FileState) -> list[_Block]:
    """The change blocks between the base and the rebuilt file, each removing before it adds."""
    blocks: list[_Block] = []
    current: _Block | None = None
    expected, new = 1, 1
    for item in state.lines:
        if isinstance(item, str):
            current = current or _Block(expected, new)
            current.added.append(item)
            new += 1
            continue
        if item > expected:
            current = current or _Block(expected, new)
            current.removed.extend(range(expected, item))
        if current is not None:
            blocks.append(current)
            current = None
        expected, new = item + 1, new + 1
    if expected < state.next_base:
        current = current or _Block(expected, new)
        current.removed.extend(range(expected, state.next_base))
    if current is not None:
        blocks.append(current)
    trimmed = (_drop_unchanged(state, block) for block in blocks)
    return [block for block in trimmed if block.removed or block.added]


def _drop_unchanged(state: _FileState, block: _Block) -> _Block:
    """Lines removed and added back with the same text at a block's edges are unchanged, not changes."""
    removed, added = list(block.removed), list(block.added)
    old, new = block.old, block.new
    while removed and added and state.base_text.get(removed[0]) == added[0]:
        removed.pop(0)
        added.pop(0)
        old, new = old + 1, new + 1
    while removed and added and state.base_text.get(removed[-1]) == added[-1]:
        removed.pop()
        added.pop()
    return _Block(old, new, removed, added)


def _end(block: _Block) -> int:
    """The first old line after a block."""
    return block.old + len(block.removed)


def _hunk(state: _FileState, group: list[_Block], last_old: int) -> Hunk:
    """One hunk around a group of nearby change blocks, with its context lines."""

    def context(first: int, stop: int) -> list[Line]:
        return [Line(CONTEXT, state.base_text.get(number)) for number in range(first, stop)]

    head, tail = group[0], group[-1]
    before = min(CONTEXT_LINES, head.old - 1)
    after = max(0, min(CONTEXT_LINES, last_old - _end(tail) + 1))
    lines = context(head.old - before, head.old)
    for block, following in zip(group, [*group[1:], None], strict=True):
        lines += [Line(REMOVED, state.base_text.get(number)) for number in block.removed]
        lines += [Line(ADDED, text) for text in block.added]
        if following is not None:
            lines += context(_end(block), following.old)
    lines += context(_end(tail), _end(tail) + after)
    old_lines = sum(line.kind != ADDED for line in lines)
    new_lines = sum(line.kind != REMOVED for line in lines)
    old_start, new_start = head.old - before, head.new - before
    return Hunk(
        old_start if old_lines else old_start - 1,
        old_lines,
        new_start if new_lines else new_start - 1,
        new_lines,
        tuple(lines),
    )


def cumulative_diff(commits: Sequence[CommitPatches], sha: str) -> dict[str, list[Hunk]]:
    """Every file's hunks in the PR's cumulative diff as it stood at commit `sha`.

    `commits` is the PR's commits in order. Raises RebuildError with the reason when it cannot be rebuilt.
    """
    result = cumulative_diffs(commits, [sha])[sha]
    if isinstance(result, Reason):
        raise RebuildError(result, sha)
    return result


def cumulative_diffs(
    commits: Sequence[CommitPatches], shas: Iterable[str]
) -> dict[str, dict[str, list[Hunk]] | Reason]:
    """The PR's cumulative diff at each of `shas`, or the reason it cannot be rebuilt there.

    Walks the commits once, in order. The first commit that cannot be used, or the first file patch that
    cannot be applied, fails the diff at that commit and every later one; earlier ones are unaffected.
    """
    in_pr = {commit.sha for commit in commits}
    wanted = set(shas)
    results: dict[str, dict[str, list[Hunk]] | Reason] = dict.fromkeys(
        wanted - in_pr, Reason.COMMIT_NOT_IN_PR
    )
    remaining = wanted & in_pr
    states: dict[str, _FileState] = {}
    hunks_by_file: dict[str, list[Hunk]] = {}
    touched: set[str] = set()
    failure: Reason | None = None
    for commit in commits:
        if not remaining:
            break
        if failure is None:
            try:
                for item in _usable_files(commit):
                    _apply_file(states, item)
                    touched.add(item.filename)
            except RebuildError as error:
                failure = error.reason
        if commit.sha not in remaining:
            continue
        remaining.discard(commit.sha)
        if failure is not None:
            results[commit.sha] = failure
            continue
        for filename in touched:
            hunks_by_file[filename] = diff_hunks(states[filename])
        touched.clear()
        results[commit.sha] = dict(sorted(hunks_by_file.items()))
    return results


def _usable_files(commit: CommitPatches) -> tuple[FilePatch, ...]:
    """A commit's file rows, failing if the commit cannot be used to rebuild the diff."""
    if commit.files is None:
        raise RebuildError(Reason.COMMIT_WITHOUT_DETAILS, commit.sha)
    if commit.merge_from_main:
        raise RebuildError(Reason.MERGE_FROM_MAIN, commit.sha)
    if len(commit.files) >= FILE_LIST_LIMIT:
        raise RebuildError(Reason.FILE_LIST_CUT, commit.sha)
    return commit.files


def comment_line(diff_hunk: str | None) -> CommentLine:
    """The side and file line a comment points at: the last line of its `diff_hunk`."""
    if not diff_hunk:
        raise RebuildError(Reason.NO_DIFF_HUNK)
    header_line, *rest = diff_hunk.split("\n")
    header = HEADER.match(header_line)
    if header is None:
        raise RebuildError(Reason.BAD_DIFF_HUNK)
    old_start, new_start = int(header[1]), int(header[3])
    old, new = old_start, new_start
    lines: list[Line] = []
    side, line = NEW_SIDE, new_start
    for raw in rest:
        if raw.startswith(NO_NEWLINE_MARK):
            if lines:
                lines[-1] = Line(lines[-1].kind, f"{lines[-1].text}{NO_NEWLINE}")
            continue
        kind, text = (raw[0], raw[1:]) if raw and raw[0] in (ADDED, REMOVED, CONTEXT) else (CONTEXT, raw)
        lines.append(Line(kind, text))
        if kind == REMOVED:
            side, line = OLD_SIDE, old
            old += 1
        else:
            side, line = NEW_SIDE, new
            new += 1
            old += kind == CONTEXT
    return CommentLine(side, line, old_start, new_start, tuple(lines))


@dataclass(frozen=True)
class Match:
    """A comment matched to a hunk of its file at its original commit, with two agreement checks."""

    hunk_index: int
    header_agrees: bool
    """The rebuilt hunk starts at the same old and new lines as the comment's `diff_hunk`."""
    text_agrees: bool
    """The comment's added and removed lines equal the rebuilt hunk's first lines (where text is known)."""


def match_comment(diff: dict[str, list[Hunk]], path: str, diff_hunk: str | None) -> Match:
    """Match one comment to the hunk of `path` that holds its line. Raises RebuildError when it cannot."""
    target = comment_line(diff_hunk)
    if path not in diff:
        raise RebuildError(Reason.FILE_NOT_IN_DIFF, path)
    for index, hunk in enumerate(diff[path]):
        if hunk.covers(target.side, target.line):
            return Match(
                hunk_index=index,
                header_agrees=(hunk.old_start, hunk.new_start) == (target.old_start, target.new_start),
                text_agrees=_same_changes(target.lines, hunk.lines),
            )
    raise RebuildError(Reason.LINE_NOT_IN_HUNK, f"{target.side} {target.line}")


def _same_changes(comment: Sequence[Line], rebuilt: Sequence[Line]) -> bool:
    """Whether the comment's lines and the rebuilt hunk's first lines agree in kind and known text.

    The "No newline" mark is left out of the comparison: a `diff_hunk` stops at the commented line, so it
    never holds the mark that follows a commented last line.
    """
    if len(comment) > len(rebuilt):
        return False
    return all(
        a.kind == b.kind
        and (
            a.text is None
            or b.text is None
            or a.text.removesuffix(NO_NEWLINE) == b.text.removesuffix(NO_NEWLINE)
        )
        for a, b in zip(comment, rebuilt, strict=False)
    )


MATCHED = "matched"

COMMENTS_SQL = """
CREATE OR REPLACE TEMP VIEW hunk_comments AS
SELECT
    CAST(c.id AS BIGINT) AS comment_id,
    CAST(r.pr_id AS BIGINT) AS pr_id,
    c.path,
    c.diff_hunk,
    c.original_commit_id,
    c.in_reply_to_id IS NULL AS top_level
FROM pr_review_comments c
JOIN pr_reviews r ON r.id = c.pull_request_review_id
WHERE CAST(r.pr_id AS BIGINT) IN (SELECT DISTINCT pr_id FROM cut)
"""

PATCHES_SQL = """
SELECT k.pr_id, k.sha, k.merge_from_main, d.sha IS NOT NULL AS has_details,
       d.filename, d.status, d.patch, d.additions, d.deletions
FROM (SELECT * FROM commits WHERE pr_id IN (SELECT pr_id FROM hunk_batch)) k
LEFT JOIN (SELECT * FROM cut WHERE pr_id IN (SELECT pr_id FROM hunk_batch)) d
    ON d.pr_id = k.pr_id AND d.sha = k.sha
ORDER BY k.pr_id, k.position
"""

BATCH_PRS = 2_000
"""At most this many PRs are read and rebuilt at a time."""
BATCH_PATCH_BYTES = 100_000_000
"""A batch also stops at about this much patch text, so memory stays small: the cut's patches add up to
about 6.9 GB of text, and a few PRs hold nearly 10 MB each."""
DUCKDB_MEMORY_LIMIT = "1.5GB"
"""DuckDB's cap for this step; beyond it DuckDB spills to disk."""
DUCKDB_THREADS = 1
"""The cut is stored in row groups of about 300 MB of patch text each, and every thread unpacks one: one
thread keeps a single row group in memory at a time."""

PR_SIZES_SQL = """
SELECT c.pr_id, coalesce(d.patch_bytes, 0) AS patch_bytes
FROM (SELECT DISTINCT pr_id FROM hunk_comments) c
LEFT JOIN (SELECT pr_id, sum(strlen(patch)) AS patch_bytes FROM cut GROUP BY pr_id) d USING (pr_id)
ORDER BY c.pr_id
"""

HUNK_COLUMNS = {
    "pr_id": "BIGINT",
    "sha": "VARCHAR",
    "filename": "VARCHAR",
    "hunk_index": "BIGINT",
    "old_start": "BIGINT",
    "old_lines": "BIGINT",
    "new_start": "BIGINT",
    "new_lines": "BIGINT",
    "added": "BIGINT",
    "removed": "BIGINT",
}
COMMENT_COLUMNS = {
    "comment_id": "BIGINT",
    "pr_id": "BIGINT",
    "path": "VARCHAR",
    "original_commit_id": "VARCHAR",
    "side": "VARCHAR",
    "line": "BIGINT",
    "hunk_index": "BIGINT",
    "header_agrees": "BOOLEAN",
    "text_agrees": "BOOLEAN",
    "status": "VARCHAR",
}


class _Rows(Protocol):
    """A CSV writer."""

    def writerow(self, row: Iterable[object], /) -> object:
        """Write one row."""
        ...


@dataclass(frozen=True)
class ReviewComment:
    """One inline review comment, as `build()` reads it."""

    comment_id: int
    path: str
    diff_hunk: str | None
    original_commit_id: str | None
    top_level: bool


@dataclass(frozen=True)
class SheetEntry:
    """One comment of the hand-check sheet, with the hunk it was matched to."""

    rank: int
    pr_id: int
    comment: ReviewComment
    sha: str
    hunk: Hunk
    match: Match


@dataclass
class Counts:
    """What was rebuilt and matched, and what was dropped with its reason."""

    prs_with_comments: int = 0
    prs_with_a_rebuilt_diff: int = 0
    prs_dropped: Counter[str] = field(default_factory=Counter)
    """PRs where no diff could be rebuilt, by the reason of their first failed diff."""
    diffs: int = 0
    """(PR, original_commit_id) pairs: one cumulative diff each."""
    diffs_rebuilt: int = 0
    diffs_dropped: Counter[str] = field(default_factory=Counter)
    comments: int = 0
    comments_by_status: Counter[str] = field(default_factory=Counter)
    matched_header_agrees: int = 0
    matched_text_agrees: int = 0


@dataclass
class _Run:
    """Where `build()` writes rows, what it counts, and the sheet candidates it keeps."""

    hunks: _Rows
    comments: _Rows
    counts: Counts
    sheet_ranks: dict[int, int]
    sheet: list[SheetEntry] = field(default_factory=list)

    def hunk(self, pr_id: int, sha: str, filename: str, index: int, hunk: Hunk) -> None:
        """Write one rebuilt hunk."""
        self.hunks.writerow(
            [
                pr_id,
                sha,
                filename,
                index,
                hunk.old_start,
                hunk.old_lines,
                hunk.new_start,
                hunk.new_lines,
                hunk.added,
                hunk.removed,
            ]
        )

    def comment(
        self,
        pr_id: int,
        comment: ReviewComment,
        status: str,
        target: CommentLine | None = None,
        match: Match | None = None,
    ) -> None:
        """Write one comment's match, or the reason it has none, and count its status."""
        self.counts.comments += 1
        self.counts.comments_by_status[str(status)] += 1
        if match is not None:
            self.counts.matched_header_agrees += match.header_agrees
            self.counts.matched_text_agrees += match.text_agrees
        self.comments.writerow(
            [
                comment.comment_id,
                pr_id,
                comment.path,
                comment.original_commit_id,
                target.side if target else None,
                target.line if target else None,
                match.hunk_index if match else None,
                match.header_agrees if match else None,
                match.text_agrees if match else None,
                str(status),
            ]
        )


def read_prs(con: duckdb.DuckDBPyConnection) -> Iterator[tuple[int, list[CommitPatches]]]:
    """Each PR with comments, with its commits in order and their file patches, one PR at a time."""
    result = con.execute(PATCHES_SQL)
    pr_id: int | None = None
    commits: list[CommitPatches] = []
    files: dict[str, FilePatch] = {}
    current: tuple[str, bool, bool] | None = None

    def close_commit() -> None:
        if current is not None:
            sha, merge, has_details = current
            commits.append(CommitPatches(sha, merge, tuple(files.values()) if has_details else None))
        files.clear()

    while rows := result.fetchmany(10_000):
        for row_pr, sha, merge, has_details, filename, status, patch, additions, deletions in rows:
            if row_pr != pr_id:
                close_commit()
                current = None
                if pr_id is not None:
                    yield pr_id, commits
                pr_id, commits = row_pr, []
            if current is None or current[0] != sha:
                close_commit()
                current = (sha, bool(merge), bool(has_details))
            if filename is None:
                continue
            row = FilePatch(filename, status, patch, additions, deletions)
            if filename not in files:
                files[filename] = row
            elif files[filename] != row:
                files[filename] = FilePatch(filename, CONFLICTING, None, None, None)
    close_commit()
    if pr_id is not None:
        yield pr_id, commits


def build(
    con: duckdb.DuckDBPyConnection, hunks_file: Path, comments_file: Path, sheet_prs: int = CHECK_SAMPLE_PRS
) -> tuple[Counts, list[SheetEntry]]:
    """Rebuild each PR's diff at every commit its comments were written on, match them, and save both.

    `con` holds the `core.aidev` views in `TABLES`, `commits` (`core.commits.register`) and `cut`, a view
    over the `core.commit_details` cut; only comments of PRs in the cut are considered. Also returns up
    to `sheet_prs` matched top-level comments, one per PR, for the hand check (PRs drawn with the seed).
    """
    con.execute(COMMENTS_SQL)
    batches = _batches(con.execute(PR_SIZES_SQL).fetchall())
    total = sum(len(batch) for batch in batches)
    ranked = con.execute(
        f"SELECT DISTINCT pr_id FROM hunk_comments WHERE top_level ORDER BY hash(pr_id + {SEED}) LIMIT ?",
        [sheet_prs * 10],
    ).fetchall()
    counts = Counts(prs_with_comments=total)
    with tempfile.TemporaryDirectory() as folder:
        hunk_csv, comment_csv = Path(folder) / "hunks.csv", Path(folder) / "comments.csv"
        with (
            hunk_csv.open("w", newline="", encoding="utf-8") as hunk_out,
            comment_csv.open("w", newline="", encoding="utf-8") as comment_out,
        ):
            run = _Run(
                csv.writer(hunk_out),
                csv.writer(comment_out),
                counts,
                {pr: i for i, (pr,) in enumerate(ranked)},
            )
            done = 0
            for number, batch in enumerate(batches, start=1):
                _run_batch(con, batch, run)
                done += len(batch)
                logger.info(
                    "Batch %d of %d: PRs %d of %d done; comments matched so far: %d of %d",
                    number,
                    len(batches),
                    done,
                    total,
                    counts.comments_by_status[MATCHED],
                    counts.comments,
                )
        _save(con, hunk_csv, HUNK_COLUMNS, hunks_file)
        _save(con, comment_csv, COMMENT_COLUMNS, comments_file)
    return counts, sorted(run.sheet, key=lambda entry: entry.rank)[:sheet_prs]


def _batches(sizes: Sequence[tuple[int, int]]) -> list[list[int]]:
    """Split (pr_id, patch bytes) into batches of at most `BATCH_PRS` PRs and about `BATCH_PATCH_BYTES`."""
    batches: list[list[int]] = []
    current: list[int] = []
    current_bytes = 0
    for pr_id, patch_bytes in sizes:
        if current and (len(current) >= BATCH_PRS or current_bytes + patch_bytes > BATCH_PATCH_BYTES):
            batches.append(current)
            current, current_bytes = [], 0
        current.append(pr_id)
        current_bytes += patch_bytes
    if current:
        batches.append(current)
    return batches


def _run_batch(con: duckdb.DuckDBPyConnection, batch: list[int], run: _Run) -> None:
    """Rebuild and match one batch of PRs: only their comments and patches are read."""
    con.execute("CREATE OR REPLACE TEMP TABLE hunk_batch AS SELECT UNNEST(?::BIGINT[]) AS pr_id", [batch])
    comments_by_pr: dict[int, list[ReviewComment]] = {}
    query = """SELECT pr_id, comment_id, path, diff_hunk, original_commit_id, top_level
               FROM hunk_comments WHERE pr_id IN (SELECT pr_id FROM hunk_batch) ORDER BY pr_id, comment_id"""
    for pr_id, *values in con.execute(query).fetchall():
        comments_by_pr.setdefault(pr_id, []).append(ReviewComment(*values))
    seen = set()
    for pr_id, commits in read_prs(con):
        seen.add(pr_id)
        _rebuild_pr(pr_id, commits, comments_by_pr[pr_id], run)
    for pr_id in sorted(comments_by_pr.keys() - seen):
        run.counts.prs_dropped[Reason.NOT_IN_COMMIT_ORDER] += 1
        for comment in comments_by_pr[pr_id]:
            run.comment(pr_id, comment, Reason.NOT_IN_COMMIT_ORDER)


def _rebuild_pr(pr_id: int, commits: list[CommitPatches], comments: list[ReviewComment], run: _Run) -> None:
    """Rebuild one PR's diff at each commit its comments point at, and match those comments."""
    counts = run.counts
    diffs = cumulative_diffs(commits, {c.original_commit_id for c in comments if c.original_commit_id})
    for sha, diff in sorted(diffs.items()):
        counts.diffs += 1
        if isinstance(diff, Reason):
            counts.diffs_dropped[diff] += 1
            continue
        counts.diffs_rebuilt += 1
        for filename, hunks in diff.items():
            for index, hunk in enumerate(hunks):
                run.hunk(pr_id, sha, filename, index, hunk)
    failures = [value for value in diffs.values() if isinstance(value, Reason)]
    if len(failures) < len(diffs):
        counts.prs_with_a_rebuilt_diff += 1
    else:
        counts.prs_dropped[failures[0] if failures else Reason.COMMIT_NOT_IN_PR] += 1
    for comment in comments:
        sha = comment.original_commit_id
        diff = diffs.get(sha, Reason.COMMIT_NOT_IN_PR) if sha else Reason.COMMIT_NOT_IN_PR
        if isinstance(diff, Reason):
            run.comment(pr_id, comment, diff)
            continue
        try:
            target = comment_line(comment.diff_hunk)
        except RebuildError as error:
            run.comment(pr_id, comment, error.reason)
            continue
        try:
            match = match_comment(diff, comment.path, comment.diff_hunk)
        except RebuildError as error:
            run.comment(pr_id, comment, error.reason, target)
            continue
        run.comment(pr_id, comment, MATCHED, target, match)
        rank = run.sheet_ranks.get(pr_id)
        if rank is not None and comment.top_level and all(entry.pr_id != pr_id for entry in run.sheet):
            hunk = diff[comment.path][match.hunk_index]
            run.sheet.append(SheetEntry(rank, pr_id, comment, sha, hunk, match))


def write_sheet(con: duckdb.DuckDBPyConnection, entries: Sequence[SheetEntry], target: Path) -> None:
    """Write the hand-check sheet: each sampled comment's own hunk next to the rebuilt hunk it matched."""
    links = dict(
        con.execute(
            """SELECT CAST(p.id AS BIGINT), 'https://github.com/' || r.full_name || '/pull/' || p.number
               FROM pull_request p JOIN repository r ON r.id = p.repo_id
               WHERE CAST(p.id AS BIGINT) IN (SELECT UNNEST(?))""",
            [[entry.pr_id for entry in entries]],
        ).fetchall()
    )
    parts = [
        "# Hand check of review-comment matching (core.hunks)\n",
        f"{len(entries)} PRs drawn with seed {SEED}, one matched top-level comment each.",
        "For each, compare the comment's own hunk (what GitHub showed the reviewer) with the rebuilt",
        "hunk it was matched to, and mark whether the comment points at that hunk of that file.",
        "Record the counts in core/README.md.\n",
    ]
    for number, entry in enumerate(entries, start=1):
        hunk = entry.hunk
        rebuilt = [f"@@ -{hunk.old_start},{hunk.old_lines} +{hunk.new_start},{hunk.new_lines} @@"]
        rebuilt += [
            line.kind + (line.text if line.text is not None else "<base line not in any patch>")
            for line in hunk.lines
        ]
        parts += [
            f"## {number}. PR {entry.pr_id}, comment {entry.comment.comment_id}\n",
            f"- PR: {links.get(entry.pr_id, 'unknown')}",
            f"- File: `{entry.comment.path}` at commit `{entry.sha}`",
            f"- Automatic checks: header agrees {entry.match.header_agrees}, "
            f"text agrees {entry.match.text_agrees}",
            "- Verdict: [ ] right hunk  [ ] wrong hunk  [ ] cannot tell\n",
            "Comment's diff_hunk:\n",
            "```diff",
            entry.comment.diff_hunk or "",
            "```\n",
            f"Rebuilt hunk {entry.match.hunk_index}:\n",
            "```diff",
            *rebuilt,
            "```\n",
        ]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(parts) + "\n", encoding="utf-8")


def main() -> None:
    """Rebuild the diffs and match the comments of the reviewed PRs; save them under `DATA_DIR/interim/`."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    settings = load_settings()
    paths = interim_paths(settings.data_dir)
    for needed, step in ((paths.commits, "core.commits"), (paths.commit_details, "core.commit_details")):
        if not needed.is_file():
            raise FileNotFoundError(f"{needed} is missing. Run `uv run python -m {step}` first.")
    con = aidev.connect(base=settings.aidev_base, tables=TABLES)
    commit_details.stream_settings(con, paths.duckdb_temp)
    con.execute(f"SET memory_limit = '{DUCKDB_MEMORY_LIMIT}'")
    con.execute(f"SET threads = {DUCKDB_THREADS}")
    commit_order.register(con, paths.commits)
    con.execute(
        f"CREATE OR REPLACE VIEW cut AS SELECT * FROM read_parquet('{_quoted(paths.commit_details)}')"
    )
    counts, sheet = build(con, paths.hunks, paths.comment_hunks)
    write_sheet(con, sheet, paths.hunks_check_sheet)
    write_steps(counts, paths.hunks_steps)
    logger.info("%s", paths.hunks_steps.read_text(encoding="utf-8"))
    logger.info(
        "Saved %s, %s, %s and %s",
        paths.hunks,
        paths.comment_hunks,
        paths.hunks_steps,
        paths.hunks_check_sheet,
    )


def write_steps(counts: Counts, target: Path) -> None:
    """Save the counts as JSON, with each reason's count under its text."""
    values = {
        name: dict(value.most_common()) if isinstance(value, Counter) else value
        for name, value in vars(counts).items()
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(values, indent=2) + "\n", encoding="utf-8")


def _save(con: duckdb.DuckDBPyConnection, source: Path, columns: dict[str, str], target: Path) -> None:
    """Copy a headerless CSV written by `build()` to parquet with the given column types.

    The quote and escape characters are given, not guessed: file names can hold commas and quotes.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    types = ", ".join(f"'{name}': '{kind}'" for name, kind in columns.items())
    options = f"header = false, quote = '\"', escape = '\"', columns = {{{types}}}"
    query = f"SELECT * FROM read_csv('{_quoted(source)}', {options})"
    con.execute(f"COPY ({query}) TO '{_quoted(target)}' (FORMAT parquet)")


def _quoted(path: Path) -> str:
    """A path as a SQL string literal body."""
    return path.as_posix().replace("'", "''")


if __name__ == "__main__":
    main()
