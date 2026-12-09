"""Check: code changed without tests, in a repository that has tests."""

from collections.abc import Iterable, Mapping

from kit.checks.findings import Finding, is_source, is_test

CHECK = "code_without_tests"
MAX_FILES_NAMED = 5
"""How many changed source files the reason names before saying "and N more"."""
TEST_COMMAND_NAMES = frozenset({"test", "tests", "unit", "pytest"})


def repository_has_tests(files: Iterable[str], commands: Mapping[str, str] | None = None) -> bool:
    """Whether a repository has tests: a test file among its files, or a test command."""
    if commands and any(name.lower() in TEST_COMMAND_NAMES for name in commands):
        return True
    return any(is_test(path) for path in files)


def code_without_tests(changed_files: Iterable[str], has_tests: bool) -> list[Finding]:
    """One finding if source files changed, no test file changed, and the repository has tests."""
    changed = list(dict.fromkeys(changed_files))
    if not has_tests or any(is_test(path) for path in changed):
        return []
    sources = [path for path in changed if is_source(path)]
    if not sources:
        return []
    named = ", ".join(sources[:MAX_FILES_NAMED])
    more = len(sources) - MAX_FILES_NAMED
    if more > 0:
        named += f" and {more} more"
    reason = (
        f"Code changed in {named} but no test file changed, and this repository has tests. "
        "Add or update a test for the change."
    )
    return [Finding(CHECK, "no_test_change", reason)]
