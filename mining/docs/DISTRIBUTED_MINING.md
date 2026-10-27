# Mining the 500 repos across 5 students

One machine needs ~94 GB of clone bandwidth and several days. Split five ways
that is ~19 GB and under a day each, and each student only uploads ~370 MB.

Last updated: 2026-10-27 22:00, measured from `data/manifest.jsonl`.

---

## Where we are right now

65 of 500 repos attempted: **44 ok, 18 failed, 3 deferred** (too large).
That leaves **456 repos and 14,349 agent PRs** of the original 21,033 -- so
32% of the PRs are already done.

**No run is currently active.** The last three manifest entries are failures,
and two stale clone directories are sitting in `D:\GP\clones` -- safe to
delete, they are abandoned temp clones from the stopped run.

### All 18 failures are clone failures, and 17 of them are the connection

| n | error | meaning |
|---|---|---|
| 8 | `curl 56 ... Connection was reset` / `SSL_read: SSL_ERROR_SYSCALL` | connection dropped mid-transfer |
| 8 | `curl 18 transfer closed with outstanding read data` | same thing, different git layer |
| 1 | `fatal: fetch-pack: invalid index-pack output` | truncated pack, same cause |
| 1 | `remote: Repository not found` (`dvlin-dev/moryflow`) | repo deleted or went private since the dataset snapshot |

Not one failure is a bug in the mining code -- 17 of 18 are the uplink giving
out under concurrent clones. **This is the strongest argument for splitting the
work**: five connections each carrying a fifth of the load fail far less often
than one connection carrying all of it.

Only `dvlin-dev/moryflow` can never succeed. Report it as one repo lost to
upstream deletion.

### The 3 deferred repos

| repo | size on GitHub |
|---|---|
| `OpenAgentsInc/openagents` | 3,991 MB |
| `tenstorrent/tt-metal` | 2,332 MB |
| `MetaMask/metamask-extension` | 1,560 MB |

All three exceed `MAX_REPO_MB = 1500`. Deliberate exclusions, not errors.

Failed repos are retried automatically on any rerun -- `run.py` only skips
repos whose latest manifest status is `ok`.

Shard files in `data/shards/` are from 2026-10-25, when only 19 repos were
done. **Regenerate them before handing them out** (step 1).

---

## The idea in one paragraph

Each mined repo writes its own file: `data/mined/<table>/<repo_id>.parquet`. If
the five of you work on **different repo_ids**, nobody can ever write the same
filename. So merging five people's work is literally a file copy -- no conflict
resolution, no database, no merge logic. That is the whole trick.

`build_labels.py` reads `data/mined/<table>/*.parquet` with
`union_by_name=true` and does not care who mined what. The only genuinely
shared state is `data/manifest.jsonl`, which is append-only JSONL, so
concatenating five of them is valid.

---

## The split

| | per student | total remaining |
|---|---|---|
| repos | **91** | 456 (44 already done) |
| agent PRs | **~2,870** | 14,349 of 21,033 |
| **clone download** | **~19 GB** | ~94 GB |
| **upload at the end** | **~370 MB** | ~1.8 GB |
| time at 2 workers | roughly a day | -- |

Download is estimated at the measured mean of 206 MB per repo; upload at the
measured 4.0 MB of parquet output per repo.

Clones are deleted after each repo, so nobody needs 19 GB free -- about 5 GB of
working space is enough.

Repos are dealt **heaviest-first in snake order** (0,1,2,3,4,4,3,2,1,0,...)
after sorting by agent-PR count. Sizes are badly skewed -- median 43 MB but
p90 815 MB -- so a random split would hand one unlucky person most of the
heavy tail.

---

## Three rules. Break one and the five shards cannot be combined.

1. **Everyone on the same git commit, and everyone runs `uv sync`.** The label
   rules live in the code, so one student on v4.4 rules and another on v4.5
   produces labels that cannot be pooled. `uv sync` installs the exact versions
   pinned in `uv.lock`, so "same commit" also means the same pandas, duckdb and
   pyarrow -- do not use `pip install`, which would resolve different versions
   on each machine.
2. **Everyone uses the same dataset pin.** It is already hardcoded:
   `select_targets.py` pins `87c6c3b38ecaf4d689ac9d88c1905af44480aae7` and
   records it in `data/dataset_revision.txt`. Do not pass `--revision`.
3. **Nobody runs `select_targets.py`.** The coordinator runs it once and shares
   the output. It is seeded so it *should* reproduce, but sharing removes all
   doubt and avoids five people each pulling 7.6M rows from HuggingFace.

---

## Steps

### Step 1 -- coordinator prepares the work (once, ~20 minutes)

```powershell
cd D:\GP\agent-pr-forecasting\mining
uv run src\make_shards.py --students 5
```

It skips the 44 already-ok repos and deals the remaining 456 into
`data/shards/shard_1.csv` ... `shard_5.csv`, about 91 repos each.

Then zip these and send them out with the agreed git commit hash -- about
20 MB total:

```
data/mining_targets.parquet     14.7 MB   every merged agent PR + its merge SHA
data/pr_commits.parquet          5.8 MB   the PRs' own commits
data/pilot_repos.csv             36 KB    the full repo list
data/dataset_revision.txt        60 B     provenance: which dataset commit
data/shards/shard_*.csv          ~40 KB   the five work lists
```

`D:\GP\mining_shared_inputs.zip` already exists -- rebuild it after
regenerating the shards so the zip carries the new deal, not the 2026-10-25 one.

#### Also in step 1: set up the shared HuggingFace space

HuggingFace is GitHub for data -- it is where the AIDev dataset we read already
lives. It is where the five shards will be collected, because 2 GB of parquet
cannot go in git. Free, and about 10 minutes:

1. Everyone makes a free account at <https://huggingface.co/join>. Do this
   first -- you cannot invite someone who has no account yet.
2. Coordinator creates the organisation at
   <https://huggingface.co/organizations/new>, free "Community" type, e.g.
   `gp-aidev`.
3. Coordinator adds the other four: org page -> Settings -> Members, by
   HuggingFace username, role **write**.
4. Coordinator creates the dataset repo: org page -> New -> Dataset, e.g.
   `aidev-bug-mining`. Set it **private**; members keep full access and it can
   be made public when the thesis is done.
5. Coordinator tells everyone the full name, `<org>/<dataset>` -- for example
   `gp-aidev/aidev-bug-mining`.

This can wait until the first student is close to finishing, but doing it up
front costs nothing.

### Step 2 -- each student sets up (once, ~10 minutes)

```powershell
git clone <repo-url> agent-pr-forecasting
cd agent-pr-forecasting
git checkout <the agreed commit>
cd mining
uv sync
```

Unzip the shared inputs into `mining/data/` so you have
`data/mining_targets.parquet`, `data/pr_commits.parquet`,
`data/pilot_repos.csv` and `data/shards/`.

Each student creates **two tokens of their own**. They are different things
from different sites, and neither is ever shared:

| token | where | scope | used for |
|---|---|---|---|
| GitHub | Settings -> Developer settings -> Personal access tokens -> Fine-grained | **Public repositories (read-only)** | reading bug-labelled issues while mining |
| HuggingFace | <https://huggingface.co/settings/tokens> -> Create new token | **Write** | uploading your shard at the end |

Log in to HuggingFace once per machine -- it stores the token outside the repo,
so it never has to be typed again:

```powershell
uv run hf auth login     # paste your HF write token when asked
```

**Never paste a token into a file.** A GitHub token was once hardcoded into a
doc in this repo and pushed; it had to be revoked. `hf auth login` and the
`$env:` line in step 3 keep tokens out of git.

### Step 3 -- each student mines their shard

Replace `<N>` with your number, 1 to 5:

```powershell
cd D:\...\agent-pr-forecasting\mining
$env:GITHUB_TOKENS="your_own_token"
$env:PYTHONIOENCODING="utf-8"            # non-ASCII commit messages crash the print otherwise
$env:CLONE_DIR="D:\clones"               # any drive with ~5 GB free
$env:CLONE_TIMEOUT="2400"
New-Item -ItemType Directory -Force $env:CLONE_DIR | Out-Null
powercfg /change standby-timeout-ac 0    # stop the PC sleeping mid-run
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 2 > logs\shard_<N>.txt 2>&1"
```

**Every one of those lines has to be repeated in each new PowerShell window.**
Environment variables die with the shell, and a run started without
`GITHUB_TOKENS` silently skips bug-labelled issues instead of failing -- which
would give you a shard with weaker evidence than everyone else's.

Watch it:

```powershell
uv run src\progress.py --watch
```

Two things to stress:

- This calls `src/run.py` **directly, not `run_all.py`** -- `run_all.py` would
  also build labels, which only the coordinator should do, once, on the merged
  data.
- It is **resumable**. If it dies, rerun the identical command: finished repos
  are skipped, failed ones retried.

**Start at `--workers 2`.** Given that 17 of our 18 failures were dropped
connections, more workers mostly buys more retries. Raise to 4 only on a
genuinely fast link with 8+ GB RAM; drop to 1 if `curl 56` / `curl 18` keeps
appearing.

### Step 4 -- each student uploads

Upload **two things only**: your `data/mined/` folder and your
`data/manifest.jsonl`. Not the clones, not the logs, not `data/labels/`.

The organisation, the dataset repo and your `hf auth login` are already done
in steps 1 and 2, so uploading is two commands:

```powershell
uv run hf upload <org>/<dataset> data/mined/ mined/ --repo-type=dataset
uv run hf upload <org>/<dataset> data/manifest.jsonl manifests/manifest_<N>.jsonl --repo-type=dataset
```

The old `huggingface-cli` command is **deprecated and no longer runs** -- it
exits with "use `hf` instead". If you find that name anywhere, it is stale.

Note the manifest gets a **per-student filename** -- it is the one file that
would otherwise collide. `data/mined/` cannot collide, so everyone uploads into
the same `mined/` path.

*Fallback with no setup:* a shared Google Drive folder, each student uploading
`mined_<N>.zip` and `manifest_<N>.jsonl`.

Do **not** put this in the git repo. Two GB of parquet does not belong in git
history, and `.gitignore` already excludes `mining/data/`.

### Step 5 -- coordinator merges and builds the labels (once)

```powershell
cd D:\GP\agent-pr-forecasting\mining
uv run hf download <org>/<dataset> --repo-type=dataset --local-dir incoming
Copy-Item incoming\mined\* data\mined\ -Recurse -Force
Get-Content incoming\manifests\manifest_*.jsonl | Add-Content data\manifest.jsonl
```

Filenames are unique, so the copy is all the merging there is. Then build the
labels **once**, on the complete set:

```powershell
uv run src\build_labels.py
uv run src\evaluate_links.py
```

Only the coordinator builds labels. If five people each run `build_labels.py`
on partial data you get five partial, mutually inconsistent label tables.

### Step 6 -- verify the merge

```powershell
uv run python -c "import duckdb; print(duckdb.sql(\"SELECT COUNT(DISTINCT repo_id) repos, COUNT(*) prs FROM 'data/labels/post_merge.parquet'\"))"
```

Check:

- **repos ~ 450-480.** Below ~400 means a student's upload is missing or a
  shard failed heavily.
- `data/mined/pr_landing/` should hold one file per successfully mined repo --
  count them against the merged manifest's `ok` count.
- Every `repo_id` appears exactly once per table. A duplicate means two
  students mined the same repo, which should be impossible with disjoint
  shards -- if it happens, someone used the wrong shard file.

---

## What to do about failures

Expect some -- we have 18 so far and every one is retryable except the deleted
repo.

| error | cause | fix |
|---|---|---|
| `curl 56` / `curl 18` / `SSL_read` / `Connection was reset` | connection died mid-clone | rerun; drop to `--workers 1` if persistent. **This is 94% of our failures.** |
| `fetch-pack: invalid index-pack output` | truncated pack, same root cause | rerun |
| `Could not resolve host` | your internet dropped entirely | the run now waits for the network instead of burning the queue; rerun |
| `clone timed out` | repo too slow for `CLONE_TIMEOUT` | raise it, or let it be deferred |
| `NNNN MB on GitHub (limit 1500 MB)` | repo too large | recorded as `deferred`, not an error |
| `remote: Repository not found` | repo deleted or went private upstream | nothing to do -- report as a lost repo |

Deferred repos are deliberate -- the size check exists so one 4 GB clone
cannot hold a worker for hours. Either exclude them and report the count as a
limitation (three oversized repos out of 500 is defensible), or mine them in a
separate overnight run, one worker, long timeout:

```powershell
$env:MINE_LARGE="1"
$env:CLONE_TIMEOUT="14400"
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 1 >> logs\shard_<N>.txt 2>&1"
Remove-Item Env:MINE_LARGE
```

`MINE_LARGE=1` lifts `MAX_REPO_MB`, so **unset it afterwards** or the next
normal run will try to clone the giants again. Whoever holds the deferred repos
in their shard does this; it can take many hours.

If bandwidth is the binding constraint, set `MAX_REPO_MB=800`. Because sizes
are so skewed, that roughly halves the download while deferring only ~10% of
repos.

---

## Who does what

| | |
|---|---|
| **Coordinator** | runs `make_shards.py`, distributes inputs + the commit hash, merges, runs `build_labels.py` and `evaluate_links.py` once |
| **All five** | mine one shard, upload `data/mined/` + their manifest |

---

## One change the coordinator should make first

The stopped local run was mining the **whole 500-repo list**, which overlaps
with everyone else's shard. Restart it on `shard_1.csv` after regenerating the
shards -- otherwise it re-downloads repos the teammates are already
downloading, which is the one cost this whole plan exists to avoid.

Nothing is lost by having stopped: the 44 finished repos stay in the manifest
and `make_shards.py` excludes them.
