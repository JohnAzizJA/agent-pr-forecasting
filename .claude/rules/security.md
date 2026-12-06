# Security rules

## Secrets
- Secrets (GitHub tokens such as `GITHUB_TOKENS`, LLM API keys) live only in `.env`, which is gitignored.
  `.env.example` lists the names with no values.
- Never print, log, hardcode or write a secret into code, outputs, reports or notebooks.
- Never send a secret to an LLM or any outside service.

## Data
- The team's Claude Code session logs (usage coach) keep only counts and event types: no prompts,
  replies, file paths, file contents, command text or secrets. They stay in `data/interim/sessions/` and
  are never uploaded. Each teammate agrees before their logs are used.
- The GitHub App, the weekly action and the kit never write code, review comments, statuses or merges.
- AIDev is CC BY 4.0, but the code inside it keeps each repository's own license, and some patches are
  masked for that reason. Never commit raw AIDev data or patches to the repo; quote at most short excerpts
  in reports.
- Data stays in `data/` and `outputs/` folders, which are gitignored.

## LLM calls (LLM judge baselines, LLM-generated rules baseline, companion teacher comparison)
- Ask before running an LLM over more than a small sample (about 200 items); state the expected cost.
- Send only the text the task needs.
