"""What a check reports, and what kind of file a changed path is."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath


@dataclass(frozen=True)
class Finding:
    """One problem a check found: which check, why, the file it is about and what else it points at."""

    check: str
    kind: str
    reason: str
    path: str | None = None
    ref: str | None = None
    """Something other than a file the finding points at, such as the number of a similar open PR."""


TEST_PATH = re.compile(
    r"(^|/)(tests?|__tests__|specs?|testing|e2e|integration[-_]tests?)/"
    r"|(^|/)test_[^/]+$"
    r"|_test\.[a-z0-9]+$"
    r"|\.(test|spec)\.[a-z0-9]+$"
    r"|(Test|Tests|Spec)\.(java|kt|cs|swift|scala|php|groovy)$",
    re.IGNORECASE,
)
"""Test files by folder or name, across the common languages."""
DOC_EXTENSIONS = frozenset({".md", ".mdx", ".rst", ".adoc", ".txt"})
DOC_FOLDER = re.compile(r"(^|/)(docs?|documentation)/", re.IGNORECASE)
DOC_NAMES = frozenset({"readme", "changelog", "changes", "history", "contributing", "license"})
NOT_DOC_NAMES = frozenset({"requirements.txt", "cmakelists.txt", "robots.txt"})
SOURCE_EXTENSIONS = frozenset(
    {
        ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte", ".go", ".rs", ".java",
        ".kt", ".kts", ".scala", ".cs", ".fs", ".c", ".h", ".cc", ".cpp", ".hpp", ".m", ".mm", ".swift",
        ".rb", ".php", ".ex", ".exs", ".erl", ".hs", ".clj", ".dart", ".lua", ".r", ".jl", ".zig",
        ".sh", ".ps1", ".sql", ".sol",
    }
)  # fmt: skip
"""Extensions of code files; tests and documentation are told apart by `is_test` and `is_doc`."""


def is_test(path: str) -> bool:
    """Whether a path is a test file."""
    return bool(TEST_PATH.search(path))


def is_doc(path: str) -> bool:
    """Whether a path is documentation (Markdown, reStructuredText, a README or a docs folder)."""
    name = PurePosixPath(path).name.lower()
    if name in NOT_DOC_NAMES:
        return False
    stem = name.split(".", 1)[0]
    return PurePosixPath(name).suffix in DOC_EXTENSIONS or bool(DOC_FOLDER.search(path)) or stem in DOC_NAMES


def is_source(path: str) -> bool:
    """Whether a path is code that is neither a test nor documentation."""
    return PurePosixPath(path).suffix.lower() in SOURCE_EXTENSIONS and not is_test(path) and not is_doc(path)
