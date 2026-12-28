---
name: story
description: Implement one PRF story (a GitHub issue on the project board) exactly to its acceptance criteria, then have the reviewer agent check it.
disable-model-invocation: true
argument-hint: "[PRF-<number>, or the pasted story with acceptance criteria]"
---

Implement this story. Its acceptance criteria are the definition of done: nothing more, nothing less.

$ARGUMENTS

If only a key like `PRF-28` is given, read the story from its issue (title starts with `PRF-28:`):
`gh issue list --search "PRF-28: in:title" --state all --json number,title` then
`gh issue view <number> --json title,body,labels,assignees`. Do not change the issue or the project
board unless the user asks.

## Steps
1. Check the branch with `git branch --show-current` and the tree with `git status`, as `rules/git.md`
   says. If the branch is not this story's branch, or there are changes you did not make, stop and tell the user.
2. Read the story. Load the skills it needs (`aidev`, `models`, `architecture`).
3. Write a short plan (a few lines): which files change and how each criterion will be met. If the story is
   large or a criterion is unclear, wait for the user to confirm the plan.
4. Implement only what the criteria ask.
5. Add or update tests as `rules/test.md` says. Run `make lint` and `make test` until both pass.
6. Hand the work to the `reviewer` agent. Pass it the full story text, the acceptance criteria and the
   feature branch the story belongs to (ask the user if you do not know it). Fix any finding that is
   clearly right; list the rest for the user.

## Stop and ask when
- A criterion is unclear or two criteria conflict.
- The work would change a label or corpus definition, the splits, or anything in `core/` the story does
  not mention.
- The work would make the product approve, block or merge a PR, write review comments on code, or write
  product code: these are out of scope for every part, the kit included.
- The work would change `mining/` (its labels must stay comparable and be re-validated).
- You need a new dependency, a large download, a long job, or an LLM call over a small sample.
- The story turns out much bigger than it looks.

## Report back
- What changed, file by file, in one line each.
- Each acceptance criterion and how it is met (or why not).
- Any numbers produced, with sample sizes.
- The reviewer's verdict and what you did about its findings.
- What you noticed but left out of scope, and where each item went. Before reporting, sort each one:
  - a fact later stories need (a data quirk, a limit, a pitfall): add it to the matching skill, e.g. a
    gotcha in `aidev` or a note in `models`, so every teammate's agent sees it;
  - a stale line in a `.claude` file or a README: fix it;
  - work that needs its own story: list it in the report for the user, and also note it in the skill
    where that later story will look (e.g. `models` for a model input), so a teammate's agent finds it;
  - a one-off with no later use: drop it.
  Never keep such notes only in private memory: teammates' agents cannot see it.
- A suggested commit message: `PRF-<number>: <what changed>`.
