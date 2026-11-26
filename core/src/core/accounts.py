"""Account groups: who wrote a review or comment, as one of human, AI reviewer, other bot or coding agent.

Every labeling script takes groups from here, in Python with `account_group()` or in DuckDB with the
`account_group` macro that `register()` adds, so all labels count the same accounts.

How an account is grouped, first match wins:
1. Dual-role accounts (below) replying in their own PR are coding agents; everywhere else they are AI
   reviewers.
2. Curated coding agents, then curated AI reviewers, then curated other bots.
3. Any other login ending in `[bot]` is an other bot.
4. Everyone else is human. A missing login has no group (None in Python, NULL in SQL): labels drop it.

Dual-role accounts. AIDev's agents reuse one account for two jobs, so these accounts take their group
from context (PRF-2, counts at the pin, before the cutoff):
- `Copilot` replies as the coding agent in its own PRs (50,486 inline replies under
  `copilot-swe-agent[bot]` reviews, 70,943 PR comments), and posts the Copilot reviewer's findings as
  top-level inline comments under `copilot-pull-request-reviewer[bot]` reviews (60,097, 44,641 of them on
  Copilot's own PRs).
- `cursor[bot]` is the Cursor agent in Cursor PRs ("Cursor Agent can help with this pull request"), most
  of which people open (only 956 by `cursor[bot]`), and Cursor Bugbot everywhere it reviews (12,956
  reviews, 8,400 of them on Claude Code PRs).
- `claude[bot]` is the Claude Code agent in PRs it opened and the Claude Code review action elsewhere
  (9,055 reviews, 245 in its own PRs).
- `devin-ai-integration[bot]`: the Devin question. 30 random rows were read: in Devin's own PRs, its PR
  comments are the agent ("Devin AI Engineer: I'll be helping with this pull request", status updates,
  "Closing due to inactivity") and its inline replies answer reviewers ("Fixed in 7808b2f"); its reviews
  and top-level inline comments are Devin Review findings ("Devin Review found 3 potential issues"), on
  its own PRs (2,443 reviews) and on other agents' PRs (4,062 on Claude Code, 632 on Codex).
  Decision: the agent when replying in its own PR, an AI reviewer otherwise.

So an account is replying in its own PR when it writes a PR comment or an inline reply (not a review and
not a top-level inline comment) on its own PR. For `claude[bot]` that is a PR it opened: Claude Code PRs
that people open hold its review output ("PR Review", "Claude finished @x's task"). For the other three
it is a PR of its agent (`pull_request.agent`, see `DUAL_ROLE`). Known limits: reviews that
only hold an agent's inline replies count as AI reviews; an agent mentioned into another agent's PR
("I've opened a new pull request") counts as an AI reviewer (about 500 rows).

Curation. Lists come from every account in `pr_reviews`, `pr_review_comments` and `pr_comments`
(41,032 accounts). The top 160 `[bot]` accounts by activity (99% of bot rows) were read one by one; the
rest fall back to the `[bot]` suffix as other bots. Accounts without the suffix were searched by name
(bot, robot, ci, agent, review, AI tool names) and read; only the ones that clearly are not people are
listed. Personal accounts that someone runs an agent through, but that look like people, stay human.

Hand check (PRF-2): the population is every distinct non-null `user` in `pr_reviews`,
`pr_review_comments` and `pr_comments` (41,032 logins, sorted); the draw is
`random.Random(core.config.SEED).sample(logins, 50)`. The 50 were checked by hand against up to two of
their comments each: 1 of 50 was wrong (2%, 95% Wilson interval 0.4% to 10.5%). It was `G4brym`, a
personal account called human whose comments are mostly (45 of 56) automated LLM reviews; it was then
added to `AI_REVIEWERS`. 49 of the 50 were humans, so a uniform draw mostly measures humans wrongly
called bots, not the bot lists; a stratified check of the lists is follow-up work.
"""

from collections.abc import Iterable
from enum import StrEnum

import duckdb

BOT_SUFFIX = "[bot]"


class Group(StrEnum):
    """The four account groups."""

    HUMAN = "human"
    AI_REVIEWER = "ai_reviewer"
    OTHER_BOT = "other_bot"
    CODING_AGENT = "coding_agent"


DUAL_ROLE: dict[str, str] = {
    "Copilot": "Copilot",
    "cursor[bot]": "Cursor",
    "claude[bot]": "Claude_Code",
    "devin-ai-integration[bot]": "Devin",
}
"""Coding agents when replying in their own PR, AI reviewers otherwise, with the AIDev agent
(`pull_request.agent`) whose PRs are their own (see the module notes)."""

OWN_PR_BY_AUTHOR: frozenset[str] = frozenset({"claude[bot]"})
"""Dual-role accounts whose own PRs are only the ones they opened, not every PR of their agent."""

CODING_AGENTS: frozenset[str] = frozenset(
    {
        "copilot-swe-agent[bot]",
        "google-labs-jules[bot]",
        "Claude",
        "Codex",
        "beta-devin-ai-integration[bot]",
        "openhands-ai[bot]",
        "codegen-sh[bot]",
        "roomote-v0[bot]",
        "laminar-coding-agent[bot]",
        "claude-fixer[bot]",
        "swe-agent-bot[bot]",
        "openai-code-agent[bot]",
        "anthropic-code-agent[bot]",
        "kimi-agent-bot[bot]",
        "hypershift-jira-solve-ci[bot]",
        "ChrisRackauckas-Claude",
        "AgentWrapper",
        "MCPClaude",
        "claudespice",
    }
)
"""Accounts that are always a coding agent writing or fixing code."""

AI_REVIEWERS: frozenset[str] = frozenset(
    {
        "coderabbitai[bot]",
        "copilot-pull-request-reviewer[bot]",
        "chatgpt-codex-connector[bot]",
        "greptile-apps[bot]",
        "gemini-code-assist[bot]",
        "cubic-dev-ai[bot]",
        "sourcery-ai[bot]",
        "qodo-code-review[bot]",
        "qodo-free-for-open-source-projects[bot]",
        "qodo-merge-etso[bot]",
        "rhdh-qodo-merge[bot]",
        "graphite-app[bot]",
        "sentry[bot]",
        "seer-by-sentry[bot]",
        "mondoo-code-review[bot]",
        "ellipsis-dev[bot]",
        "baz-reviewer[bot]",
        "baz-reviewer-dev[bot]",
        "meroreviewer[bot]",
        "roborev-ci[bot]",
        "codeant-ai[bot]",
        "codeant-ai-for-open-source[bot]",
        "charliecreates[bot]",
        "pullfrog[bot]",
        "macroscopeapp[bot]",
        "augmentcode[bot]",
        "gitar-bot[bot]",
        "bito-code-review[bot]",
        "probelabs[bot]",
        "promptfoo-scanner[bot]",
        "codespect-io[bot]",
        "aisle-research-bot[bot]",
        "octavia-bot[bot]",
        "entelligence-ai-pr-reviews[bot]",
        "kilo-code-bot[bot]",
        "ouroboros-agent[bot]",
        "propel-code-bot[bot]",
        "nansen-pr-reviewer[bot]",
        "tembo[bot]",
        "opencode-agent[bot]",
        "jazzberry-ai[bot]",
        "blar-app[bot]",
        "korbit-ai[bot]",
        "vibe-kanban-cloud[bot]",
        "ask-bonk[bot]",
        "xgopilot[bot]",
        "sonar-review-alpha[bot]",
        "marvin-context-protocol[bot]",
        "doistbot-app[bot]",
        "kody-ai[bot]",
        "pantheon-ai[bot]",
        "recurseml[bot]",
        "delve-auditor[bot]",
        "my-senior-dev-pr-review[bot]",
        "claude-code-infmax[bot]",
        "ccs-reviewer[bot]",
        "cr-gpt[bot]",
        "codereviewbot-ai[bot]",
        "autogpt-pr-reviewer[bot]",
        "autogpt-pr-reviewer-in-dev[bot]",
        "binks-code-reviewer[bot]",
        "tenki-reviewer[bot]",
        "matterai-app[bot]",
        "wispbit-ai[bot]",
        "llamapreview[bot]",
        "paragon-review[bot]",
        "haystack-code-reviewer-pr-hook[bot]",
        "xrplf-ai-reviewer[bot]",
        "isaaclab-review-bot[bot]",
        "comp-ai-code-review[bot]",
        "moshik-monday-com-ai-reviews[bot]",
        "kaito-pr-agent[bot]",
        "amazon-q-developer[bot]",
        "overcut-ai[bot]",
        "peter-jerry-ye-code-review[bot]",
        "modal-pr-review-automation[bot]",
        "pantoaibot[bot]",
        "AutoGPT-Agent",
        "autogpt-reviewer",
        "desplega-bot",
        "rtibblesbot",
        "diffray-bot",
        "all-hands-bot",
        "wwwillchen-bot",
        "G4brym",
    }
)
"""Accounts that review code with a language model."""

OTHER_BOTS: frozenset[str] = frozenset(
    {
        "openshift-ci-robot",
        "openshift-cherrypick-robot",
        "openshift-merge-robot",
        "openshift-bot",
        "k8s-ci-robot",
        "sre-ci-robot",
        "lobehubbot",
        "civitai-deploy",
        "pulumi-bot",
        "cwbotbot",
        "matticbot",
        "pytorchmergebot",
        "mui-bot",
        "doris-robot",
        "tenstorrent-github-bot",
        "ccextractor-bot",
        "posthog-bot",
        "vexxhost-bot",
        "wpmobilebot",
        "metamaskbot",
        "owidbot",
        "lightdash-bot",
        "mm-cloud-bot",
        "nextjs-bot",
        "raycastbot",
        "AztecBot",
        "vdaas-ci",
        "eng-dev-ecosystem-bot",
        "typescript-bot",
        "speakeasybot",
        "rhacs-bot",
        "paradedb-bot",
        "eth-bot",
        "leanprover-bot",
        "ocpdocs-previewbot",
        "ocpdocs-vale-bot",
        "vaadin-bot",
        "pr-validator-bot",
        "wingetbot",
        "ydbot",
        "googleworkspace-bot",
        "CometActions",
        "volcano-sh-bot",
        "nf-core-bot",
        "cosmistack-bot",
        "scylladbbot",
        "comfy-pr-bot",
        "theguild-bot",
        "adk-bot",
        "ldk-reviews-bot",
        "cgeo-ci-bot",
        "flashinfer-bot",
        "posit-snyk-bot",
        "jaegertracingbot",
        "cyrusagent",
        "worktrunk-bot",
        "anthony-murphy-agent",
    }
)
"""Bots without the `[bot]` suffix: CI, release, CLA, deploy and notification accounts."""


def is_own_pr(account: str, pr_author: str | None, pr_agent: str | None) -> bool:
    """Whether the PR, opened by `pr_author` with agent `pr_agent`, is the dual-role `account`'s own."""
    if account in OWN_PR_BY_AUTHOR:
        return pr_author == account
    return account in DUAL_ROLE and pr_agent == DUAL_ROLE[account]


def account_group(
    account: str | None,
    pr_author: str | None = None,
    pr_agent: str | None = None,
    reviewing: bool | None = True,
) -> Group | None:
    """The group of `account` for one review or comment.

    `pr_author` is the login that opened the PR (`pull_request.user`) and `pr_agent` its
    `pull_request.agent`. `reviewing` is False only for a PR comment or an inline reply; a review, a
    top-level inline comment or an unknown kind (None) counts as reviewing. These only matter for
    dual-role accounts; without them an account gets its group outside its own PRs.
    """
    if account is None:
        return None
    if account in DUAL_ROLE:
        replying_in_own_pr = reviewing is False and is_own_pr(account, pr_author, pr_agent)
        return Group.CODING_AGENT if replying_in_own_pr else Group.AI_REVIEWER
    if account in CODING_AGENTS:
        return Group.CODING_AGENT
    if account in AI_REVIEWERS:
        return Group.AI_REVIEWER
    if account in OTHER_BOTS or account.endswith(BOT_SUFFIX):
        return Group.OTHER_BOT
    return Group.HUMAN


def register(con: duckdb.DuckDBPyConnection) -> None:
    """Add the macro `account_group(account, pr_author, pr_agent, reviewing)` to `con`, matching
    `account_group()`."""
    own_pr = " OR ".join(
        f"(account = {_sql_list([account])} AND pr_author = account)"
        if account in OWN_PR_BY_AUTHOR
        else f"(account = {_sql_list([account])} AND pr_agent = {_sql_list([agent])})"
        for account, agent in sorted(DUAL_ROLE.items())
    )
    con.execute(f"""
        CREATE OR REPLACE MACRO account_group(account, pr_author, pr_agent, reviewing) AS CASE
            WHEN account IS NULL THEN NULL
            WHEN account IN ({_sql_list(DUAL_ROLE)}) THEN
                CASE WHEN reviewing IS FALSE AND coalesce({own_pr}, false) THEN '{Group.CODING_AGENT}'
                     ELSE '{Group.AI_REVIEWER}' END
            WHEN account IN ({_sql_list(CODING_AGENTS)}) THEN '{Group.CODING_AGENT}'
            WHEN account IN ({_sql_list(AI_REVIEWERS)}) THEN '{Group.AI_REVIEWER}'
            WHEN account IN ({_sql_list(OTHER_BOTS)}) OR suffix(account, '{BOT_SUFFIX}')
                THEN '{Group.OTHER_BOT}'
            ELSE '{Group.HUMAN}'
        END
    """)


def _sql_list(accounts: Iterable[str]) -> str:
    """Logins as a sorted, quoted SQL list."""
    return ", ".join("'" + account.replace("'", "''") + "'" for account in sorted(accounts))
