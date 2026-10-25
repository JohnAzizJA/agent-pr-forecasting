# How to run the full mining (500 repos)

Builds the dataset for target 1 (post-merge bug risk).

- Expected time: about 10–12 hours
- Expected size: about 19,000 labelled PRs
- All commands are for **PowerShell**

---

## Step 1 — Open PowerShell and set up

Repeat these lines every time you open a new PowerShell window.

```powershell
cd D:\GP\agent-pr-forecasting\mining
$env:GITHUB_TOKENS = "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"
$env:PYTHONIOENCODING = "utf-8"
$env:CLONE_DIR = "D:\GP\clones"
New-Item -ItemType Directory -Force D:\GP\clones | Out-Null
powercfg /change standby-timeout-ac 0
```

| Line | What it does |
|---|---|
| `GITHUB_TOKENS` | Lets the script read bug-labelled issues |
| `PYTHONIOENCODING` | Stops errors when printing special characters |
| `CLONE_DIR` | Puts temporary clones on drive D (deleted after each repo) |
| `powercfg` | Stops the PC from sleeping while plugged in |

---

## Step 2 — Start the run

```powershell
cmd /c ".venv\Scripts\python.exe run_all.py --n-repos 500 --workers 2 > logs/run_all.log 2>&1"
```

- Keep the `cmd /c` part. Without it PowerShell shows a fake error.
- Use **2 workers** only. The PC has little free memory.
- Close heavy programs (browser tabs, games) while it runs.

---

## Step 3 — Watch the progress

Open a **second** PowerShell window:

```powershell
Get-Content D:\GP\agent-pr-forecasting\mining\run_all.log -Wait -Tail 20
```

- Each finished repo prints one line starting with `ok` or `failed`.
- Easiest: a progress summary that refreshes every minute
  (Ctrl+C stops the display, not the mining):

```powershell
cd D:\GP\agent-pr-forecasting\mining
.venv\Scripts\python.exe progress.py --watch
```

- Or read the manifest directly (one line per finished repo):

```powershell
Get-Content D:\GP\agent-pr-forecasting\mining\data\manifest.jsonl -Wait -Tail 5
(Get-Content D:\GP\agent-pr-forecasting\mining\data\manifest.jsonl).Count
```
- Ctrl+C in this window only stops watching, **not** the mining.

---

## Step 4 — Stop and resume (optional)

Stop any time with Ctrl+C in the first window,
e.g. after about 250 repos, and continue the next night.

To continue, run the Step 1 lines again, then:

```powershell
cmd /c ".venv\Scripts\python.exe run_all.py --n-repos 500 --workers 2 --skip-select >> logs/run_all.log 2>&1"
```

- `--skip-select` keeps the same 500 repos.
- Finished repos are skipped; failed repos are tried again.
- `>>` adds to the old log instead of replacing it.

---

## Step 5 — Retry failed repos

Some repos may fail because of network errors.
At the end, run the Step 4 command again. Only failed repos are mined again.

---

## Step 5b — Mine the very large repos (deferred)

Repos over 1.5 GB on GitHub are skipped in the main run and marked
`deferred`, so one giant clone cannot block a worker for hours.
After the main run, mine them one at a time with a long timeout:

```powershell
$env:MINE_LARGE = "1"
$env:CLONE_TIMEOUT = "14400"
cmd /c ".venv\Scripts\python.exe run_all.py --n-repos 500 --workers 1 --skip-select >> logs/run_all.log 2>&1"
Remove-Item Env:MINE_LARGE
```

- This can take many hours; run it overnight.
- Report in the thesis how many repos were deferred and whether all were mined.

---

## Step 6 — Check the accuracy

```powershell
.venv\Scripts\python.exe evaluate_links.py > evaluate.log
```

Prints precision, recall, accuracy and F1 against the hand-checked links
(`hand_verdicts.csv`).

---

## Step 7 — Where the results are

All inside `D:\GP\agent-pr-forecasting\mining\data\`

| File | Contents |
|---|---|
| `labels\post_merge.parquet` | **The dataset.** One row per merged agent PR: `bug_6m`, `bug_6m_strict`, `n_bug_fixes`, `days_to_first_fix`, `reverted` |
| `labels\link_audit.parquet` | Every bug link, and which rule kept or dropped it |
| `labels\repo_gate.csv` | Per repo: match rate, and whether it was labelled |
| `manifest.jsonl` | Per repo: ok or failed, and the error |
| `check\*.csv` | Random samples for checking by hand |

---

## Step 8 — Send back to Claude

- The last part of `run_all.log`
- `evaluate.log`

Goal: at least about **100 bug-inducing PRs per agent**.

---

## Before committing to git

The `data` folder will be large. Do not commit it.
Add this line to `.gitignore`:

```
data/
```

---

## If something goes wrong

| Problem | Fix |
|---|---|
| `gh is not recognized` | Install GitHub CLI, then run `gh auth login` |
| The PC slept or restarted | Run Step 1 again, then the Step 4 command |
| Many repos fail with `clone failed` | Internet problem. Wait, then run the Step 4 command |
| Many repos fail with `git log returned no commits` | Not enough memory. Close programs, then run the Step 4 command |
