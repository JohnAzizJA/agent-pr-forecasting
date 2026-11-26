"""core.accounts sorts known accounts into the right group, the same way in Python and in DuckDB."""

import duckdb
import pytest

from core import accounts

Group = accounts.Group

CASES = [
    # account, PR author, PR agent, reviewing, expected group
    ("octocat", None, None, True, Group.HUMAN),
    ("ninjarobot", None, None, False, Group.HUMAN),
    ("coderabbitai[bot]", None, None, True, Group.AI_REVIEWER),
    ("copilot-pull-request-reviewer[bot]", "Copilot", "Copilot", True, Group.AI_REVIEWER),
    ("diffray-bot", None, None, True, Group.AI_REVIEWER),
    ("github-actions[bot]", None, None, False, Group.OTHER_BOT),
    ("some-unknown-tool[bot]", None, None, False, Group.OTHER_BOT),
    ("k8s-ci-robot", None, None, False, Group.OTHER_BOT),
    ("copilot-swe-agent[bot]", "Copilot", "Copilot", True, Group.CODING_AGENT),
    ("google-labs-jules[bot]", "google-labs-jules[bot]", "Google_Jules", False, Group.CODING_AGENT),
    # Dual-role accounts: the agent only when replying in its own PR.
    ("devin-ai-integration[bot]", "devin-ai-integration[bot]", "Devin", False, Group.CODING_AGENT),
    ("devin-ai-integration[bot]", "devin-ai-integration[bot]", "Devin", True, Group.AI_REVIEWER),
    ("devin-ai-integration[bot]", "claude[bot]", "Claude_Code", False, Group.AI_REVIEWER),
    ("Copilot", "Copilot", "Copilot", False, Group.CODING_AGENT),
    ("Copilot", "Copilot", "Copilot", True, Group.AI_REVIEWER),
    ("Copilot", "Copilot", "Copilot", None, Group.AI_REVIEWER),
    ("Copilot", "octocat", "OpenAI_Codex", False, Group.AI_REVIEWER),
    ("cursor[bot]", "octocat", "Cursor", False, Group.CODING_AGENT),
    ("cursor[bot]", "cursor[bot]", "Cursor", True, Group.AI_REVIEWER),
    ("cursor[bot]", "octocat", "Claude_Code", False, Group.AI_REVIEWER),
    # claude[bot] owns only the PRs it opened.
    ("claude[bot]", "claude[bot]", "Claude_Code", False, Group.CODING_AGENT),
    ("claude[bot]", "octocat", "Claude_Code", False, Group.AI_REVIEWER),
    ("claude[bot]", None, None, False, Group.AI_REVIEWER),
    (None, "Copilot", "Copilot", False, None),
]


@pytest.mark.parametrize(("account", "pr_author", "pr_agent", "reviewing", "expected"), CASES)
def test_account_group(
    account: str | None, pr_author: str | None, pr_agent: str | None, reviewing: bool | None, expected: Group
) -> None:
    assert accounts.account_group(account, pr_author, pr_agent, reviewing) == expected


def test_sql_macro_matches_python() -> None:
    con = duckdb.connect()
    accounts.register(con)
    for account, pr_author, pr_agent, reviewing, expected in CASES:
        row = con.execute(
            "SELECT account_group(?, ?, ?, ?)", [account, pr_author, pr_agent, reviewing]
        ).fetchone()
        assert row == (expected,), (account, pr_author, pr_agent, reviewing)


def test_without_context_dual_role_accounts_are_ai_reviewers() -> None:
    assert {accounts.account_group(account) for account in accounts.DUAL_ROLE} == {Group.AI_REVIEWER}


def test_curated_lists_do_not_overlap() -> None:
    lists = [set(accounts.DUAL_ROLE), accounts.CODING_AGENTS, accounts.AI_REVIEWERS, accounts.OTHER_BOTS]
    assert sum(len(names) for names in lists) == len(set().union(*lists))


def test_own_pr_by_author_accounts_are_dual_role() -> None:
    assert accounts.OWN_PR_BY_AUTHOR <= set(accounts.DUAL_ROLE)
