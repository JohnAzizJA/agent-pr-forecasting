# Mining the 500 repos across 5 students

One machine needs ~97 GB of clone bandwidth and several days. Split five ways
that is ~20 GB and under a day each, and each student only uploads ~400 MB.

## Why this needs almost no coordination

Every mined table is written as `data/mined/<table>/<repo_id>.parquet`. Shards
are disjoint by `repo_id`, so **no two students can ever produce the same
filename**. Merging is a file copy. `build_labels.py` reads
`data/mined/<table>/*.parquet` with `union_by_name=true` and does not care who
mined what.

The only genuinely shared state is `data/manifest.jsonl`, which is append-only
JSONL — concatenating five of them is valid.

---

## Numbers

| | per student | total |
|---|---|---|
| repos | 96–97 | 481 (+19 already done) |
| agent PRs | ~3,400 | ~17,000 |
| **clone download** | **~20 GB** | ~97 GB |
| **upload when done** | **~400 MB** | ~2 GB |
| time at 2 workers | roughly a day | — |

Clones are temporary and deleted after each repo, so no student needs 20 GB
free — about 5 GB of working space is enough.

---

## Three rules that must not be broken

Break any of these and the five shards cannot be combined into one dataset.

1. **Everyone runs the same git commit, and `uv sync`.** The label rules live
   in the code, so one student on v4.4 rules and another on v4.5 produces
   labels that cannot be combined. `uv sync` installs the exact versions
   pinned in `uv.lock`, so "same commit" also means the same pandas, duckdb
   and pyarrow -- do not use `pip install`, which would resolve different
   versions on each machine.
2. **Everyone uses the same dataset pin.** It is already hardcoded:
   `select_targets.py` pins `87c6c3b38ecaf4d689ac9d88c1905af44480aae7` and
   records it in `data/dataset_revision.txt`. Do not pass `--revision`.
3. **Nobody runs `select_targets.py`.** The coordinator runs it once and shares
   the output. It is seeded so it *should* reproduce, but sharing removes all
   doubt and avoids five people each pulling the dataset from HuggingFace.

---

## Order of operations

### Step 1 — coordinator prepares the work (once, ~20 minutes)

```powershell
cd D:\GP\agent-pr-forecasting\mining
uv run src\make_shards.py --students 5
```

Writes `data/shards/shard_1.csv` … `shard_5.csv`, balanced by agent-PR count
and dealt in snake order so no student gets the whole heavy tail (repo sizes
are skewed: median 43 MB, mean 206 MB, p90 815 MB).

Then package the shared inputs — **20.5 MB total**:

```
data/mining_targets.parquet     14.7 MB   every merged agent PR + its merge SHA
data/pr_commits.parquet          5.8 MB   the PRs' own commits
data/pilot_repos.csv             36 KB    the full repo list
data/dataset_revision.txt        60 B     provenance: which dataset commit
data/shards/shard_*.csv          ~40 KB   the five work lists
```

Zip those and send them out, with the agreed git commit hash.

### Step 2 — each student sets up (once, ~10 minutes)

```powershell
git clone <repo-url> agent-pr-forecasting
cd agent-pr-forecasting
git checkout <the agreed commit>
cd mining
uv sync
```

Unzip the shared inputs into `mining/data/` so you have `data/mining_targets.parquet`,
`data/pr_commits.parquet`, `data/pilot_repos.csv` and `data/shards/`.

Create a GitHub token — Settings → Developer settings → Personal access tokens
→ Fine-grained → **Public repositories (read-only)**. Each student uses their
own; they are not shared.

### Step 3 — each student mines their shard

Replace `<N>` with your number, 1 to 5:

```powershell
cd D:\...\agent-pr-forecasting\mining
$env:GITHUB_TOKENS="ghp_your_own_token"
$env:CLONE_DIR="D:\clones"          # any drive with ~5 GB free
$env:CLONE_TIMEOUT="2400"
cmd /c "uv run src\run.py --repos data\shards\shard_<N>.csv --workers 2 > logs\shard_<N>.txt 2>&1"
```

Note this calls `src/run.py` directly, **not `run_all.py`** — `run_all.py`
would also build labels, which only the coordinator should do, once, on the
merged data.

Watch it:

```powershell
uv run src\progress.py --watch
```

It is resumable. If it dies, rerun the same command — finished repos are
skipped, failed ones retried.

**Raise `--workers` to 4** if you have a fast connection and 8+ GB RAM. Drop to
1 if clones keep failing with `curl 92`, `curl 56` or `curl 18` — those are
your connection dropping mid-transfer, and fewer parallel clones helps.

### Step 4 — each student uploads

Upload **two things only**: your `data/mined/` folder and your
`data/manifest.jsonl`. Not the clones, not the logs, not `data/labels/`.

**Recommended: a shared HuggingFace dataset.** Free, handles 2 GB fine,
versioned, and `huggingface_hub` is already installed. Create a free
organisation, add all five as members, create one dataset repo, then:

```powershell
huggingface-cli login
huggingface-cli upload <org>/<dataset> data/mined/ mined/ --repo-type=dataset
huggingface-cli upload <org>/<dataset> data/manifest.jsonl manifests/manifest_<N>.jsonl --repo-type=dataset
```

Note the manifest gets a **per-student filename** — that is the one file that
would otherwise collide. `data/mined/` cannot collide, so everyone uploads
into the same `mined/` path.

*Fallback with no setup:* a shared Google Drive folder, each student uploading
`mined_<N>.zip` and `manifest_<N>.jsonl`.

Do **not** put this in the git repo. Two GB of parquet does not belong in git
history, and `.gitignore` already excludes `mining/data/`.

### Step 5 — coordinator merges and builds the labels (once)

```powershell
cd D:\GP\agent-pr-forecasting\mining
huggingface-cli download <org>/<dataset> --repo-type=dataset --local-dir incoming
```

Copy every student's tables into one tree (filenames are unique, so this is
just a copy) and concatenate the manifests:

```powershell
Copy-Item incoming\mined\* data\mined\ -Recurse -Force
Get-Content incoming\manifests\manifest_*.jsonl | Add-Content data\manifest.jsonl
```

Then build the labels **once**, on the complete set:

```powershell
uv run src\build_labels.py
uv run src\evaluate_links.py
```

### Step 6 — verify the merge

```powershell
uv run python -c "import duckdb; print(duckdb.sql(\"SELECT COUNT(DISTINCT repo_id) repos, COUNT(*) prs FROM 'data/labels/post_merge.parquet'\"))"
```

Check:

- **repos ≈ 450–480.** Below ~400 means a student's upload is missing or a
  shard failed heavily.
- `data/mined/pr_landing/` should hold one file per successfully mined repo —
  count them against the merged manifest's `ok` count.
- Every `repo_id` appears exactly once per table. A duplicate means two
  students mined the same repo, which should be impossible with disjoint
  shards — if it happens, someone used the wrong shard file.

---

## What to do about failures

Expect some. Causes seen so far, all retryable by simply rerunning:

| error | cause | fix |
|---|---|---|
| `Could not resolve host` | your internet dropped | the run now waits for the network; rerun |
| `curl 92` / `curl 56` / `curl 18` | connection died mid-clone | rerun; drop to `--workers 1` if persistent |
| `clone timed out` | repo too slow for `CLONE_TIMEOUT` | raise it, or let it be deferred |
| `NNNN MB on GitHub (limit 1500 MB)` | repo too large | recorded as `deferred`, not an error |

Deferred repos are deliberate. Mine them later with `MINE_LARGE=1` and
`--workers 1`, or exclude them and report the count as a limitation — four
oversized repos out of 500 is a defensible exclusion.

If bandwidth is the binding constraint, set `MAX_REPO_MB=800`. Because sizes
are so skewed, that roughly halves the download while deferring only ~10% of
repos.

---

## Who does what

| | |
|---|---|
| **Coordinator** | runs `make_shards.py`, distributes inputs + the commit hash, merges, runs `build_labels.py` and `evaluate_links.py` once |
| **All five** | mine one shard, upload `data/mined/` + their manifest |

Only the coordinator builds labels. If five people each run `build_labels.py`
on partial data you get five partial, mutually inconsistent label tables.
