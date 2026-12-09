"""The labelled PRs of the description-diff study, used to evaluate the description check.

Gong et al., "Analyzing Message-Code Inconsistency in AI Coding Agent-Authored Pull Requests" (MSR 2026,
arXiv 2601.04886) annotated 974 AIDev PRs as aligned, partial or misaligned. Their data is at
github.com/gjz78910/PR-MCI, pinned here to `STUDY_COMMIT`. Two sets:

- **test:** the 600 PRs of `manual_annotations_validation.csv`, a stratified sample (agent, task type,
  score). Their consensus labels come from that CSV.
- **development:** the other 374 annotated PRs, which the paper's detector had already flagged, so they
  are not a fair test set. Their consensus labels come from each PR's annotation file.

The study's files have no license file: they are downloaded to `DATA_DIR/raw/pr_mci/` for local
evaluation only and never committed. `uv run python -m kit.checks.study` downloads them once.
"""

import argparse
import csv
import io
import logging
import re
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core.config import kit_paths, load_settings

logger = logging.getLogger(__name__)

STUDY_REPOSITORY = "gjz78910/PR-MCI"
STUDY_COMMIT = "ac6bbf4deab044d86389a6e178441292306bedcf"
"""The study repository's commit of 2026-01-25."""
ARCHIVE_URL = f"https://codeload.github.com/{STUDY_REPOSITORY}/zip/{STUDY_COMMIT}"
"""One zip of the repository at the pinned commit (about 31 MB)."""
ARCHIVE_TIMEOUT_SECONDS = 300
USER_AGENT = "agent-pr-forecasting-kit"
VALIDATION_CSV = "data/manual_annotations_validation.csv"
ANNOTATION_FOLDER = "data/manual_annotations/"
ANNOTATION_FILE = re.compile(r"^pr_(\d+)_.+\.md$")

MISALIGNED = "misaligned"
"""The positive label. As in the paper, `partial` counts as aligned."""
LABELS = frozenset({"aligned", "partial", MISALIGNED})

TEST = "test"
DEVELOPMENT = "development"

ANNOTATION_START = "## 🔖 ANNOTATION SECTION"
"""Everything from this heading on is the annotators' work; the check never reads it."""
CONSENSUS_LABEL = re.compile(r"\*\*Consensus Label:\*\*\s*(\w+)")
FENCE = "```"
NO_FILE_LIST = "(File list not available)"
"""Written instead of a file list when the PR changed no files."""
SECTION_TITLE = "## 📝 PR Title"
SECTION_BODY = "## 📄 PR Description (Body)"
SECTION_FILES = "## 📁 Files Changed"
SECTION_PATCHES = "## 🔧 Code Patches (Full Diffs)"


@dataclass(frozen=True)
class StudyPR:
    """One labelled PR: what the author wrote, what the diff changed, and the annotators' label."""

    pr_id: int
    title: str
    body: str
    files: tuple[str, ...]
    patch: str
    label: str
    split: str

    @property
    def misaligned(self) -> bool:
        """Whether the annotators judged the description inconsistent with the code."""
        return self.label == MISALIGNED


def study_folder() -> Path:
    """Where the study's files are kept: `DATA_DIR/raw/pr_mci/`."""
    return kit_paths(load_settings().data_dir).study


def fetch_archive(url: str) -> bytes:
    """Download one URL with the standard library (no token: the study repository is public)."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=ARCHIVE_TIMEOUT_SECONDS) as answer:
        return answer.read()


def download(folder: Path, fetch: Callable[[str], bytes] = fetch_archive) -> int:
    """Unpack the validation CSV and every annotation file from the study's archive; return how many."""
    if (folder / VALIDATION_CSV).exists() and any((folder / ANNOTATION_FOLDER).glob("pr_*.md")):
        logger.info("already on disk: %s", folder)
        return 0
    archive = zipfile.ZipFile(io.BytesIO(fetch(ARCHIVE_URL)))
    written = 0
    for name in archive.namelist():
        path = name.split("/", 1)[1] if "/" in name else ""
        wanted = path == VALIDATION_CSV or (
            path.startswith(ANNOTATION_FOLDER) and ANNOTATION_FILE.match(path.removeprefix(ANNOTATION_FOLDER))
        )
        if not wanted:
            continue
        target = folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(archive.read(name))
        written += 1
    logger.info("unpacked %d files into %s", written, folder)
    return written


def _between(text: str, heading: str, next_heading: str | None) -> str:
    """The text after a heading, up to the next heading (or the end), without the closing `---` rule."""
    start = text.find(heading)
    if start < 0:
        return ""
    start += len(heading)
    end = text.find(next_heading, start) if next_heading else -1
    part = text[start : end if end >= 0 else len(text)].strip()
    return re.sub(r"\n---$", "", part).strip()


def _unfence(part: str) -> str:
    """The content of a part wrapped in one code fence (the fence's first and last lines removed)."""
    lines = part.splitlines()
    if len(lines) >= 2 and lines[0].startswith(FENCE) and lines[-1].startswith(FENCE):
        lines = lines[1:-1]
    return "\n".join(lines).strip()


def parse_annotation(text: str) -> tuple[str, str, tuple[str, ...], str]:
    """(title, body, changed files, patch text) of one annotation file, before its annotation section."""
    inputs = text.split(ANNOTATION_START, 1)[0]
    title = _unfence(_between(inputs, SECTION_TITLE, SECTION_BODY))
    body = _unfence(_between(inputs, SECTION_BODY, SECTION_FILES))
    listed = _between(inputs, SECTION_FILES, SECTION_PATCHES)
    files = tuple(
        name.strip() for name in re.split(r"[|\n]", listed) if name.strip() and name.strip() != NO_FILE_LIST
    )
    patch = _between(inputs, SECTION_PATCHES, None)
    return title, body, files, patch


def consensus_label(text: str) -> str | None:
    """The consensus label written in an annotation file, or None if it has none."""
    match = CONSENSUS_LABEL.search(text.split(ANNOTATION_START, 1)[-1])
    label = match.group(1).lower() if match else None
    return label if label in LABELS else None


def load(folder: Path) -> list[StudyPR]:
    """Every annotated PR on disk: the 600 test PRs with their CSV labels, then the development PRs."""
    test_labels = {
        int(row["pr_id"]): row["consensus_label"].strip().lower()
        for row in csv.DictReader(io.StringIO((folder / VALIDATION_CSV).read_text(encoding="utf-8")))
    }
    prs = []
    for path in sorted((folder / ANNOTATION_FOLDER).glob("pr_*.md")):
        match = ANNOTATION_FILE.match(path.name)
        if not match:
            continue
        pr_id = int(match.group(1))
        text = path.read_text(encoding="utf-8")
        title, body, files, patch = parse_annotation(text)
        if pr_id in test_labels:
            label, split = test_labels[pr_id], TEST
        else:
            label, split = consensus_label(text), DEVELOPMENT
        if label not in LABELS:
            logger.warning("PR %d has no usable label; skipped", pr_id)
            continue
        prs.append(StudyPR(pr_id, title, body, files, patch, label, split))
    return prs


def main() -> None:
    """Download the study's labelled PRs that are not on disk yet."""
    argparse.ArgumentParser(description=__doc__.splitlines()[0]).parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    download(study_folder())


if __name__ == "__main__":
    main()
