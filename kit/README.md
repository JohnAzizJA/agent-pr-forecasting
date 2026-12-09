# kit/

The setup kit: the files a repository installs (templates, generator, checks, routing, plugin, weekly
action) and the measures of whether corrections go away (`src/kit/measure/`). It is a uv workspace member
that depends only on `core`. So far it holds the templates (`kit.render`) and the usage coach's data.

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
`prf_checks.py` (Stop) and `usage_log.py` (SessionEnd), both stubs for now. Every file starts with a
line saying it was generated, from which data date, and how to regenerate it (in `settings.json`, the
`$comment` key). No file tells an agent to approve, merge or write review comments.

`tests/test_kit_render.py` compares each rendered file with its snapshot in `tests/snapshots/`
(stored as `<path>.snap`, so no tool loads them as real settings). After an intended template change,
rewrite them with `uv run pytest kit/tests/test_kit_render.py --update-snapshots` and review the diff.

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
teammates agreed before any logs were used; the agreement is recorded on PRF-77 in Jira.

Known limits, for later kit stories: the hooks run as `python ...`, which machines with only `python3`
do not have; the `$comment` key in `settings.json` and the `#` comment line in `.mdc` front matter are
valid JSON and YAML but not yet tried in Claude Code and Cursor; the notice gives the data date but no
kit version.
