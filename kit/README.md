# kit/

The setup kit: the files a repository installs (templates, generator, checks, routing, plugin, weekly
action) and the measures of whether corrections go away (`src/kit/measure/`). It is a uv workspace member
that depends only on `core`. So far it holds the templates (`kit.render`), three checks (`kit.checks`) and
the usage coach's data.

## Templates (`kit.render`)

Jinja2 templates in `src/kit/templates/` render every file the kit writes into a repository, from that
repository's rules JSON:

```
uv run python -m kit.render --rules <rules JSON> --out <repository root>
```

The rules JSON holds `repo`, `data_date` (the date the data runs up to), `commands` (name -> command,
from the repository's CI and build files) and `rules`, each a rule record of the rules learner (`models`
skill, "Rule record"). `tests/fixtures/rules_example.json` is a hand-written example. Each rule goes where
its `route` says:

| route | written to |
|---|---|
| `agents_md` | `AGENTS.md` (imported by `CLAUDE.md`), `.github/copilot-instructions.md`, `.cursor/rules/prf.mdc` |
| `path_rule` | `.claude/rules/<area>.md` with `paths:` front matter (also in the Copilot and Cursor files) |
| `check` | listed in the Stop hook `.claude/hooks/prf_checks.py`; as text in the Copilot and Cursor files, which have no hooks |

Every repository also gets `.claude/agents/explorer.md` (Haiku, read-only), `.claude/agents/reviewer.md`
(Sonnet, checks the diff against the rules, never edits), `.claude/skills/task/SKILL.md` (placeholder
until PRF-83), `.claude/skills/prf-usage/SKILL.md`, and `.claude/settings.json` registering the hooks
`prf_checks.py` (Stop, runs `kit.checks.run`, below) and `usage_log.py` (SessionEnd, a stub for now). Every file starts with a
line saying it was generated, from which data date, and how to regenerate it (in `settings.json`, the
`$comment` key). No file tells an agent to approve, merge or write review comments.

`tests/test_kit_render.py` compares each rendered file with its snapshot in `tests/snapshots/`
(stored as `<path>.snap`, so no tool loads them as real settings). After an intended template change,
rewrite them with `uv run pytest kit/tests/test_kit_render.py --update-snapshots` and review the diff.

## Checks (`kit.checks`)

Three checks, each a function returning `Finding(check, kind, reason, path)` records:

| Check | Function | Flags |
|---|---|---|
| Description vs diff | `description_model.check` (features and concrete findings from `description.description_vs_diff`) | work described but no file changed, always. Otherwise the model scores how well the title and body match the diff: scope, file types, the task type the title names, and claims the diff does not back (tests or docs claimed but none changed, files or backticked symbols named but absent). A flag gives the two main reasons, then only the concrete mismatches the model counts towards a flag. Without a readable model file it logs a warning and falls back to the rules |
| Code without tests | `tests_missing.code_without_tests` | source files changed, no test file changed, and the repository has tests (a test file, a `test` script in `package.json` or a `test` Makefile target) |
| Duplicate open PR | `duplicates.duplicate_open_pr` | another open PR whose title and body have embedding similarity at least 0.9 (`core.embeddings`) |

The generated Stop hook `.claude/hooks/prf_checks.py` imports `kit.checks.run`. It reads the changed
files and patch from git (against the merge-base with `origin/HEAD`, plus uncommitted and untracked
files), and the PR and other open PRs from the GitHub CLI `gh` with the developer's own login. Findings
go to stderr with exit code 2, so the agent fixes them before stopping. Missing inputs (no `gh`, no PR
yet) skip a check. If the kit is not installed in the hook's Python, the hook prints one line and lets the
agent stop. A check never edits code, comments on the PR or blocks a merge.

Limits:
- The hook's timeout is 300 seconds (`kit.render.CHECKS_TIMEOUT_SECONDS`), because the first duplicate
  check loads the embedding model and downloads it once. The duplicate check needs `core` and
  sentence-transformers in the hook's Python; embeddings are cached in the developer's user cache
  (`core.config.kit_embedding_cache`), never in the repository.
- Untracked new files count as changed, and their text is added to the patch.
- npm's default `test` script ("no test specified") does not count as a test command.

### Evaluation

```
uv run python -m kit.checks.study                 # download the study's annotated PRs (once, ~31 MB)
uv run python -m kit.checks.evaluate description  # metrics on the study's PRs, fits the model
uv run python -m kit.checks.evaluate ship-model   # copies the fitted model into the kit
uv run python -m kit.checks.evaluate sheets       # hand-check sheets from AIDev
uv run python -m kit.checks.evaluate precision    # precision once the sheets are filled
```

Outputs go to `data/interim/kit_checks/`. The study data (Gong et al., MSR 2026, `gjz78910/PR-MCI` at
commit `ac6bbf4`) goes to `data/raw/pr_mci/`. The repository has no license file, so it is used locally
and never committed.

**Description vs diff** is measured on the study's 600 labelled PRs (positive = misaligned, as in the
paper; partial counts as aligned; n = 600, 42 misaligned). Two versions were built, in this order.

**1. Rules only** (`description.inconsistency_score`). The weights and threshold (1.0) were chosen on the
other 374 annotated PRs only. The 600 were scored three times while the rules were built:
- First, before a change made from development-set errors only (ignoring files named in a "Testing"
  section or in commands): P 0.115, R 0.357, F1 0.173 at threshold 1.0, and P 0.263, R 0.238, F1 0.250
  cross-validated.
- Then after that change, which gave the numbers in the table, and again after a review fix, which
  left those numbers the same.

The rules failed because the development set is a poor guide to the 600:
- 206 of its 374 PRs change no file at all, and 199 of those are misaligned. That case alone gives the
  rules a development F1 of 0.918.
- None of the 600 is like that.
- On the 600, each concrete kind is right only 15 to 25% of the time. The annotators mostly called a PR
  misaligned for understated scope or a wrong task type, not for false literal claims.

**2. Model** (`description_model`, what the Stop hook uses). A logistic regression in plain numpy over:
- the study's three dimensions: scope (files, lines and description length), file types, and the task
  type the title names against what changed;
- the rule kinds above.

Its features come from the paper's published dimensions and the development PRs. It is measured by
nested 5-fold cross-validation on the 600. Inside each training fold, an inner 5-fold cross-validation
picks the ridge strength, and the threshold is the best F1 on the training PRs; the held-out fold is
never used for either. The grid was fixed in advance at 1, 10 and 100, and every fold, and the final
model, chose 100, the top of the grid. So the inner step did not really choose: a wider grid might do
better, but trying one now would be tuning on the 600, so it is left for a separately labelled run.
The shipped model (`description_model.json`: 21 weights with their feature means and scales, no study
text) is chosen and fitted the same way on all 600.

None of the 600 changes no file, so the model gives that case no weight. The check therefore reports
"work described but no file changed" as a rule, outside the model; the numbers above are unaffected.

| | Precision | Recall | F1 | Threshold |
|---|---|---|---|---|
| Rules, threshold from the 374 development PRs | 0.158 | 0.357 | 0.219 | 1.0 (95 flagged) |
| Rules, 5-fold cross-validation (pooled) | 0.500 | 0.286 | 0.364 | 2.0 in every fold (24 flagged) |
| **Model, nested 5-fold cross-validation (pooled)** | **0.543** | **0.452** | **0.494** | 0.62 to 0.70 per fold (35 flagged) |
| Model, the same, F1 as mean over folds (as the paper reports) | | | 0.481 | |
| Model fitted on all 600, scored on them (in-sample, for comparison only) | 0.645 | 0.476 | 0.548 | 0.70 (31 flagged) |
| PR-MCI, the paper's detector, in-sample | 0.742 | 0.548 | 0.630 | tuned on the 600 |
| PR-MCI, the paper's 5-fold cross-validation (mean over folds) | 0.733 | 0.536 | 0.600 | mean 0.606 |

The model's out-of-fold ROC-AUC is 0.711 and PR-AUC 0.446; the base rate is 0.07. The rules' score has
ROC-AUC 0.638 and PR-AUC 0.230.

**The model still does not beat the published detector.** Like for like (cross-validated, mean F1 over
folds), it is 0.481 against 0.600, and the per-fold F1 ranges from 0.14 to 0.67. Two things favour the
paper's numbers:
- The 600 were sampled stratified by the paper's own detector score.
- The 600 have been seen several times during this work. The model's features were designed without
  looking at them, but the design is not blind to the earlier rule results.

**Code without tests and duplicate open PR** are judged by hand on 50 flags each, drawn from AIDev
with seed 42:
- Code without tests: reviewed PRs in `core.commit_details`, 39,337 PRs. Of these, 29,315 are in
  repositories where an earlier reviewed PR changed a test file, our proxy for "the repository has tests".
  6,769 are flagged.
- Duplicate open PR: 2,000 sampled PRs, each against the PRs of its repository opened in the week before
  and still open (at most the 50 most recent). That is 15,964 pairs, and 57 are flagged. AIDev titles
  and bodies are as of the v5 snapshot, not as of opening (most Copilot PRs were renamed after open), so
  the pairs compare final texts. Read the precision with that in mind.

Each sheet was judged by Claude (Opus 5.5), not by a person, from the title, body and file list on the
sheet, without opening the PRs. Read these as a first estimate until a teammate re-checks the sheets.

| Check | Precision | Right | Judged | Cannot tell |
|---|---|---|---|---|
| Code without tests | 0.370 | 17 | 46 | 4 |
| Duplicate open PR | 0.479 | 23 | 48 | 2 |

Most wrong flags have a clear pattern:
- **Code without tests:** changes that need no test. These are type-only fixes, dependency or SDK
  bumps, build and CI scripts, demos and samples, generated code, docstrings and visual tweaks. One
  wrong flag had test baselines in a `testdata` folder that the check did not count as test files.
- **Duplicate open PR:** shared templates. Bodies from a repository's PR template, or one agent's
  boilerplate for a series of similar tasks (one `dotnet format` run per SDK folder, one lint rule per
  PR, one Terraform idea per PR), are near-identical although the changes differ. Most right flags are
  an agent opening the same task twice.

## Session logs for the usage coach (`kit.measure.sessions`)

Claude Code keeps a log of every session on your machine, in
`~/.claude/projects/<this project's path, with every non-letter-or-digit as ->/*.jsonl`. This step turns
those logs into an anonymous summary, so the usage coach can give advice from real sessions, before and
after the kit is installed.

### Run it

From the repository root, on your own machine, after `make install`:

```
uv run python -m kit.measure.sessions --person <label>
```

`<label>` names your output file: 1 to 32 lowercase letters, digits, `-` or `_`, for example your
initials. Add `--logs <folder>` if your logs are somewhere else. The output is
`DATA_DIR/interim/sessions/<label>.parquet` (path from `core.config`), rewritten on each run.

Run it again whenever you like: Claude Code deletes logs older than `cleanupPeriodDays` (30 days by
default; this project's `.claude/settings.json` sets 365), so a run keeps the summary of the sessions
still on disk. The output stays in `data/`, which is gitignored. **Never commit or upload it anywhere.**

### What is kept

One row per session (subagent records inside the session are skipped):

| column | what |
|---|---|
| `person` | your label |
| `session` | the first 16 hex characters of the SHA-256 of the session id |
| `start_time`, `end_time` | first and last timestamp in the session |
| `model` | the model of most API replies; empty if the session had none (only local slash commands) |
| `turns` | prompts you sent; tool results, compaction summaries, command output, background-task notices, interruptions and Claude Code's other notes are not turns |
| `tool_calls` | calls per tool name, as a list of `(tool, calls)` |
| `subagent_calls` | calls of the `Agent` (or older `Task`) tool |
| `compactions` | times the conversation was compacted |
| `turn_input_tokens`, `turn_output_tokens` | per turn, tokens in (fresh, cache-written and cache-read) and out, summed over its API replies |
| `tool_errors` | tool results marked as errors |
| `api_errors` | failed API attempts (each retry of a failed request counts once) |
| `kit_installed` | whether one of the kit's hooks (`prf_checks.py`, `usage_log.py`) ran in the session |

### What is dropped

Everything else: prompts, replies, thinking, tool inputs and results, file paths, file contents,
command text, hook output, titles, account ids and the raw session id. The step reads only the fields
it counts. The only text it keeps is model and tool names; a name that looks like a secret (GitHub,
Anthropic/OpenAI, Hugging Face, AWS and Slack token shapes, private keys) or a path is replaced by
`[redacted]`. `tests/test_kit_sessions.py` checks this on a fixture log full of prompts, paths, commands
and secrets.

Local slash commands (for example `/compact`) are logged as prompts by Claude Code, so they count as
turns. If a session's log starts with an API reply before any prompt, that reply opens a turn of its own.

### Consent

The usage coach uses a teammate's logs only with their agreement (`.claude/rules/security.md`). All five
teammates agreed before any logs were used; the agreement is recorded on PRF-77 (first in Jira, now the PRF-77 issue).

Known limits, for later kit stories: the hooks run as `python ...`, which machines with only `python3`
do not have; the `$comment` key in `settings.json` and the `#` comment line in `.mdc` front matter are
valid JSON and YAML but not yet tried in Claude Code and Cursor; the notice gives the data date but no
kit version.
