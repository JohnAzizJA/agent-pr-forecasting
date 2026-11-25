# Mining guide — 500 repos, 5 students

Everything you need to run the mining, from nothing to a finished dataset.
Read Part A once to understand it. Then follow Part C and type the commands.

Last updated: 2026-10-27, measured from `data/manifest.jsonl`.

Shared HuggingFace dataset: **`agent-pr-forecasting/aidev-bug-mining`**

---

## Contents

- **Part A — What we are doing** (read once)
- **Part B — Three rules** (never break these)
- **Part C — The steps** (step 1 to step 8)
- **Part D — When something goes wrong**
- **Part E — What comes out of it**
- **Part F — Quick reference card**

---

# Part A — What we are doing

## In plain English

We want to answer one question: **when an AI agent writes a pull request and it
gets merged, how often does it cause a bug later?**

Nobody has a list of "agent PRs that caused bugs". So we build one ourselves,
like this, for each repository:

1. **Download the repo** (clone it from GitHub).
2. **Find the agent PRs** — the ones written by Copilot, Devin, Codex, Claude
   Code. We already know which ones from the AIDev dataset.
3. **Find the bug fixes** — later commits that fix something. We spot them two
   ways: the commit message says it fixes something, or the commit closed a
   GitHub issue labelled `bug`.
4. **Trace each fix backwards.** For every line the fix changed, ask git: *who
   wrote this line originally?* That is `git blame`.
5. **If the answer is an agent PR**, that PR gets labelled "caused a bug".

That is the whole idea. The clever part is step 4, and it has a name: **SZZ**.
Our version is MA-SZZ, which also skips merge commits and renames so the blame
lands on real code changes instead of bookkeeping.

The label we produce is called `bug_6m`: **1** if a bug fix traced back to this
PR within 6 months of it being merged, **0** if not.

## Why we split it across 5 people

Step 1 is the expensive part. Downloading 456 repositories is about **94 GB**
and days of waiting.

Split five ways: **about 19 GB and under a day each**.

There is a second reason, and it turned out to matter more. Of our 18 failures
so far, **17 were the internet connection dying mid-download**. One connection
pulling 94 GB fails a lot. Five connections pulling 19 GB each fail much less.

## Why this needs almost no coordination

Every repo writes its own file, named after the repo's id number:

```
data/mined/pr_landing/12345.parquet
data/mined/bug_fixes/12345.parquet
```

Each student gets a different set of repo ids. So **two students can never
write the same filename.** Merging everyone's work is literally copying files
into one folder. No conflicts, no database, no merge logic.

The only file everyone has is `data/manifest.jsonl`, and it is append-only
text, so we just stack the five copies on top of each other.

## Words you will see

| Word | What it means |
|---|---|
| **repo** | a GitHub repository, e.g. `vercel/vercel` |
| **clone** | downloading a repo to your PC. Temporary — deleted after mining it |
| **PR** | pull request: a proposed change to a repo |
| **agent PR** | a PR written by an AI agent, not a human |
| **shard** | your personal slice of the work. A CSV listing ~91 repos |
| **manifest** | `data/manifest.jsonl` — one line per repo saying ok / failed / deferred |
| **parquet** | a compressed table file. Like a CSV but smaller and faster |
| **deferred** | a repo skipped for being too big (over 1.5 GB) |
| **SZZ** | the algorithm that traces a bug fix back to the commit that caused it |
| **label** | the final answer per PR: `bug_6m` = 1 or 0 |

## Where we are right now

65 of 500 repos attempted: **44 ok, 18 failed, 3 deferred**.

That leaves **456 repos and 14,349 agent PRs** out of 21,033 — so about a third
of the work is already done.

| | per student | total left |
|---|---|---|
| repos | **91** | 456 |
| agent PRs | **~2,870** | 14,349 |
| **download** | **~19 GB** | ~94 GB |
| **upload at the end** | **~370 MB** | ~1.8 GB |
| time at 2 workers | roughly a day | — |

Clones are deleted after each repo, so you do **not** need 19 GB free. About
5 GB of working space is enough.

Repos are dealt out heaviest-first, alternating direction (1,2,3,4,5 then
5,4,3,2,1). Repo sizes are very uneven — half are under 43 MB but one in ten is
over 815 MB — so dealing randomly would dump the giant repos on one person.

---

# Part B — Three rules

Break any of these and the five shards **cannot** be combined into one dataset.

### Rule 1 — Everyone uses the same commit, and everyone runs `uv sync`

The rules that decide what counts as a bug fix live in the code. If one person
runs old code and another runs new code, their labels mean different things and
cannot be mixed.

`uv sync` installs the **exact** package versions pinned in `uv.lock`. So "same
commit" also means the same pandas, duckdb and pyarrow on every machine.

Do **not** use `pip install`. It picks different versions on different
machines.

### Rule 2 — Everyone uses the same dataset version

Already handled in code: `select_targets.py` pins dataset `hao-li/AIDev` (v5 tag) at commit
`b8dc67df93e7c11f6f20c84129db7232eb1ec253` and writes it to
`data/dataset_revision.txt`.

**Never pass `--revision`.** The dataset is marked work-in-progress upstream
and has changed under us before — a table was deleted in one afternoon.

### Rule 3 — Only the coordinator runs `select_targets.py`, and only once

It chooses which 500 repos we study. If five people each ran it, you could get
five different repo lists. The coordinator runs it once and sends everyone the
output.

Same for `build_labels.py` — only at the very end, only by the coordinator, on
the complete merged data.

---

# Part C — The steps

## Step 1 — Coordinator prepares the work (once, ~30 minutes)

### 1a. Deal the shards

```powershell
cd D:\GP\agent-pr-forecasting\mining
uv run src\make_shards.py --students 5
```

This skips the 44 repos already mined and splits the remaining 456 into five
files: `data/shards/shard_1.csv` … `shard_5.csv`, about 91 repos each.

It prints the repo and PR count per shard, and checks that no repo appears
twice.

### 1b. Zip the shared inputs

Five files, about 20 MB total:

| file | size | what it is |
|---|---|---|
| `data/mining_targets.parquet` | 14.7 MB | every merged agent PR and its merge commit |
| `data/pr_commits.parquet` | 5.8 MB | the commits inside each PR |
| `data/pilot_repos.csv` | 36 KB | the full 500-repo list |
| `data/dataset_revision.txt` | 60 B | which dataset version we used |
| `data/shards/shard_*.csv` | ~40 KB | the five work lists |

Send the zip to everyone, **with the git commit hash** they must check out.

### 1c. Set up the shared HuggingFace space

HuggingFace is GitHub for data. It is where the AIDev dataset we read already
lives, and it is where the five shards get collected — 2 GB of parquet cannot
go in git.

Already done for this project: organisation **`agent-pr-forecasting`**, dataset
**`aidev-bug-mining`**.

What is left is adding the other four:

1. They each make a free account at <https://huggingface.co/join>.
   Do this first — you cannot invite someone who has no account.
2. Coordinator: org page → Settings → Members → add each by HuggingFace
   username, role **write**.

---

## Step 2 — Each student sets up (once, ~10 minutes)

### 2a. Get the code

```powershell
git clone https://github.com/JohnAzizJA/agent-pr-forecasting.git
cd agent-pr-forecasting
git checkout <the commit hash the coordinator sent>
cd mining
uv sync
```

`uv sync` creates `.venv` with the exact package versions. It takes a minute.

### 2b. Unzip the shared inputs

Unzip into `mining/data/` so you end up with:

```
mining/data/mining_targets.parquet
mining/data/pr_commits.parquet
mining/data/pilot_repos.csv
mining/data/dataset_revision.txt
mining/data/shards/shard_1.csv ... shard_5.csv
```

### 2c. Make your two tokens

They are different things from different websites. Neither is ever shared.

| token | where to get it | setting | used for |
|---|---|---|---|
| **GitHub** | Settings → Developer settings → Personal access tokens → Fine-grained | **Public repositories (read-only)** | reading bug-labelled issues while mining |
| **HuggingFace** | <https://huggingface.co/settings/tokens> → Create new token | **Write** | uploading your results at the end |

### 2d. Log in to HuggingFace (once per machine)

```powershell
uv run hf auth login
```

Paste your HuggingFace write token when it asks. It is saved outside the repo,
so you never type it again.

> If you would rather have `hf` available everywhere instead of only through
> `uv run`, HuggingFace also offers a standalone installer:
> `powershell -ExecutionPolicy ByPass -c "irm https://hf.co/cli/install.ps1 | iex"`
> You do not need it — `uv sync` already installed `huggingface_hub`, so
> `uv run hf` works. Use whichever you prefer, but be consistent.

**Never paste a token into a file.** A GitHub token was once hardcoded into a
doc in this repo and pushed to GitHub; it had to be revoked. `hf auth login`
and the `$env:` lines below keep tokens out of git.

---

## Step 3 — Each student mines their shard

Replace `<N>` with your number, 1 to 5.

```powershell
cd D:\...\agent-pr-forecasting\mining
$env:GITHUB_TOKENS="your_own_github_token"
$env:PYTHONIOENCODING="utf-8"
$env:CLONE_DIR="..\clones"
$env:CLONE_TIMEOUT="2400"
New-Item -ItemType Directory -Force $env:CLONE_DIR | Out-Null
powercfg /change standby-timeout-ac 0
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 2 > logs\shard_<N>.txt 2>&1"
```

What each line does:

| line | why |
|---|---|
| `GITHUB_TOKENS` | lets the script read bug-labelled issues |
| `PYTHONIOENCODING` | stops crashes when a commit message has non-English characters |
| `CLONE_DIR` | where temporary clones go. `..\clones` is a folder next to `mining/`, in the repo root — git ignores it. Point it at another drive if that one is short of space |
| `CLONE_TIMEOUT` | give up on a single clone after 2400 seconds |
| `New-Item` | creates the clone folder if it does not exist |
| `powercfg` | stops the PC sleeping while it runs |
| `cmd /c` | PowerShell shows a fake error without it |

**All of these must be typed again in every new PowerShell window.**
Environment variables disappear when you close the window. A run started
without `GITHUB_TOKENS` does not fail — it silently skips bug-labelled issues,
giving you a weaker shard than everyone else.

### Important: use `src/run.py`, not `run_all.py`

`run_all.py` also builds labels. Only the coordinator does that, once, at the
end. If five people build labels on partial data you get five inconsistent
label tables.

### How many workers?

Start at **2**. Since 17 of our 18 failures were dropped connections, more
workers mostly buys more retries. Use 4 only if your internet is fast and you
have 8+ GB RAM. Drop to 1 if you keep seeing `curl 56` or `curl 18`.

---

## Step 4 — Watch it, stop it, resume it

### Watch

Open a **second** PowerShell window:

```powershell
cd D:\...\agent-pr-forecasting\mining
uv run src\progress.py --watch
```

Refreshes every 60 seconds. Shows repos done, PRs done, rough time left, and
the last few failures. **Ctrl+C here stops the display, not the mining.**

You can also read the log directly:

```powershell
Get-Content logs\shard_<N>.txt -Wait -Tail 20
```

A quiet log during a big clone is normal. It can be silent for several minutes.

### Stop

Ctrl+C in the **first** window. Safe to do any time.

### Resume

Type the step 3 commands again, exactly the same. Finished repos are skipped
automatically, failed ones are retried. You lose nothing.

This is what the manifest is for: one line is written after every repo, so the
work is checkpointed continuously.

---

## Step 5 — Each student uploads

Upload **two things only**: your `data/mined/` folder and your
`data/manifest.jsonl`.

Not the clones. Not the logs. Not `data/labels/`.

```powershell
cd D:\...\agent-pr-forecasting\mining
uv run hf upload agent-pr-forecasting/aidev-bug-mining data/mined/ mined/ --repo-type=dataset
uv run hf upload agent-pr-forecasting/aidev-bug-mining data/manifest.jsonl manifests/manifest_<N>.jsonl --repo-type=dataset
```

Note your manifest gets a **personal filename** (`manifest_1.jsonl`,
`manifest_2.jsonl`, …). It is the one file that would otherwise overwrite
someone else's. The files in `data/mined/` are named by repo id, so they
cannot clash.

> **Do not run `hf upload ... . --repo-type=dataset`** with a dot. The dot means
> "this whole folder" and would upload your clones, logs, venv and code. Use
> the two exact paths above.

The old command name `huggingface-cli` is **dead** — it now exits with "use
`hf` instead". If you see that name anywhere, it is stale.

*No-setup fallback:* a shared Google Drive folder, each person uploading
`mined_<N>.zip` and `manifest_<N>.jsonl`.

Never put this data in git. Two GB of parquet does not belong in git history,
and `.gitignore` already excludes `mining/data/`.

---

## Step 6 — Coordinator merges and builds the labels (once)

```powershell
cd D:\GP\agent-pr-forecasting\mining
uv run hf download agent-pr-forecasting/aidev-bug-mining --repo-type=dataset --local-dir incoming
Copy-Item incoming\mined\* data\mined\ -Recurse -Force
Get-Content incoming\manifests\manifest_*.jsonl | Add-Content data\manifest.jsonl
```

Filenames are unique, so that copy is the entire merge.

Then build the labels **once**, on the complete set:

```powershell
uv run src\build_labels.py
uv run src\evaluate_links.py
```

`build_labels.py` writes the final dataset. `evaluate_links.py` scores it
against `results/hand_verdicts.csv` — the 183 links we checked by hand.

---

## Step 7 — Verify the merge

```powershell
uv run python -c "import duckdb; print(duckdb.sql(\"SELECT COUNT(DISTINCT repo_id) repos, COUNT(*) prs FROM 'data/labels/post_merge.parquet'\"))"
```

Three checks:

1. **repos should be about 450–480.** Under 400 means an upload is missing or a
   shard failed badly.
2. `data/mined/pr_landing/` should have one file per successful repo. Compare
   with the number of `ok` lines in the merged manifest.
3. Every repo id should appear **once** per table. A duplicate means two people
   mined the same repo — impossible with correct shards, so someone used the
   wrong shard file.

---

## Step 8 — The three giant repos (optional, overnight)

Three repos are over the 1.5 GB limit and were skipped on purpose, so one huge
download could not block a worker for hours:

| repo | size |
|---|---|
| `OpenAgentsInc/openagents` | 3,991 MB |
| `tenstorrent/tt-metal` | 2,332 MB |
| `MetaMask/metamask-extension` | 1,560 MB |

Whoever has them in their shard can mine them separately — one worker, long
timeout, overnight:

```powershell
$env:MINE_LARGE="1"
$env:CLONE_TIMEOUT="14400"
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 1 >> logs\shard_<N>.txt 2>&1"
Remove-Item Env:MINE_LARGE
```

**Unset `MINE_LARGE` afterwards** or your next normal run will try the giants
again.

Skipping them is also fine. Three oversized repos out of 500 is a defensible
exclusion — just report the number in the thesis.

---

# Part D — When something goes wrong

Expect failures. We have 18 so far and every one except the deleted repo is
fixed by simply running the command again.

| what you see | what it means | what to do |
|---|---|---|
| `curl 56` / `curl 18` / `SSL_read` / `Connection was reset` | your connection dropped mid-download. **This is 94% of our failures** | rerun. If it keeps happening, `--workers 1` |
| `fetch-pack: invalid index-pack output` | same thing — the download was cut short | rerun |
| `Could not resolve host` | your internet went down completely | the script waits for the network now instead of burning through the list. Just rerun |
| `clone timed out` | the repo was too slow for `CLONE_TIMEOUT` | raise it, or let the repo be deferred |
| `NNNN MB on GitHub (limit 1500 MB)` | repo too big | not an error. See step 8 |
| `remote: Repository not found` | the repo was deleted or made private after our dataset snapshot | nothing to do. `dvlin-dev/moryflow` is ours — report it as one repo lost |
| PC slept or restarted | — | retype step 3 and rerun |
| many repos fail instantly | out of memory, or no token | close Chrome, drop to `--workers 1`, check `GITHUB_TOKENS` is set in **this** window |

### Settings you can change

All are environment variables, set the same way as in step 3.

| variable | default | what it does |
|---|---|---|
| `GITHUB_TOKENS` | none | your token. Comma-separated if several |
| `CLONE_DIR` | `..\clones` | where temporary clones go (repo root) |
| `CLONE_TIMEOUT` | 3600 | seconds before giving up on one clone |
| `MAX_REPO_MB` | 1500 | repos bigger than this are deferred |
| `MINE_LARGE` | unset | set to `1` to ignore `MAX_REPO_MB` |
| `NET_WAIT` | 60 | seconds to wait when the network is down |
| `NET_TRIES` | 10 | how many times to wait before giving up |

If bandwidth is your problem, set `MAX_REPO_MB=800`. Because sizes are so
uneven, that roughly halves your download while deferring only about 10% of
repos.

---

# Part E — What comes out of it

Everything lands in `mining/data/`.

### The tables each repo produces (`data/mined/`)

| folder | what is in it |
|---|---|
| `commits`, `commit_files` | the repo's full commit history |
| `pr_landing` | each merged agent PR → the commit where it landed |
| `pr_commit_map` | every commit each PR brought in |
| `issues` | closed issues labelled `bug`, and the commit that closed them |
| `bug_fixes` | commits that look like bug fixes, and why we think so |
| `szz_links` | fixed lines traced back to the PR that wrote them — **the core result** |
| `szz_evidence` | the proof behind each link, so it can be checked by hand later |
| `szz_fix_diffs` | the fix's actual code change, for reading during an audit |
| `reverts` | revert commits |

### The final dataset (`data/labels/`, coordinator only)

| file | what is in it |
|---|---|
| `post_merge.parquet` | **the dataset.** One row per merged agent PR: `bug_6m`, `bug_6m_strict`, `n_bug_fixes`, `days_to_first_fix`, `reverted` |
| `link_audit.parquet` | every link, and which rule kept or dropped it |
| `repo_gate.csv` | per repo: match rate, and whether it was labelled |

### Honest limitations to write in the thesis

- The labels are **noisy**. We hand-checked 183 of them: 45% correct for one
  rule version, 27.5% for another. Published SZZ work reports about 50%. Report
  the number rather than hiding it.
- `bug_6m = 0` means **"no fix found within 6 months"**, not "no bug".
- `git blame` can blame the wrong person when code is moved or reformatted. Our
  version reduces this but does not eliminate it.
- Detecting bug fixes from commit messages is a guess. Fixes tied to a
  `bug`-labelled issue are stronger evidence.
- The 6-month window is a choice. PRs merged near the dataset cutoff had less
  time to show bugs.
- Repos over 1.5 GB and fixes touching more than 5 PRs are excluded. Report how
  many.

---

# Part F — Quick reference card

**Who does what**

| | |
|---|---|
| **Coordinator** | `make_shards.py`, send the zip + commit hash, add everyone to the HuggingFace org, merge at the end, run `build_labels.py` and `evaluate_links.py` once |
| **All five** | mine one shard, upload `data/mined/` + your manifest |

**Your four commands**

```powershell
# 1. set up, once
uv sync
uv run hf auth login

# 2. mine (retype the $env: lines from step 3 each new window)
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 2 > logs\shard_<N>.txt 2>&1"

# 3. watch, in a second window
uv run src\progress.py --watch

# 4. upload when finished
uv run hf upload agent-pr-forecasting/aidev-bug-mining data/mined/ mined/ --repo-type=dataset
uv run hf upload agent-pr-forecasting/aidev-bug-mining data/manifest.jsonl manifests/manifest_<N>.jsonl --repo-type=dataset
```

**The three rules**

1. Same git commit, and `uv sync` — never `pip install`.
2. Never pass `--revision`. The dataset pin is in the code.
3. Only the coordinator runs `select_targets.py` and `build_labels.py`.

**If it breaks:** rerun the same command. Finished repos are skipped, failed
ones retried. Nothing is lost.
