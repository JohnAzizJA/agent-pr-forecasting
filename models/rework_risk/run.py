"""Run the whole rework-risk pipeline in order.

  uv run rework_risk/run.py                 # strict label, reviewed population
  uv run rework_risk/run.py --both-labels    # also the broad label
  uv run rework_risk/run.py --from train     # skip straight to training

Each stage is a separate script and writes its own parquet, so a failure in
training does not throw away ten minutes of labelling, and a stage can be
re-run on its own while iterating.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MODELS = HERE.parent
STAGES = ("labels", "features", "train", "evaluate")


def step(script: str, *args: str) -> None:
    cmd = [sys.executable, str(HERE / f"{script}.py"), *args]
    print(f"\n{'=' * 72}\n{script} {' '.join(args)}\n{'=' * 72}", flush=True)
    t0 = time.time()
    r = subprocess.run(cmd, cwd=MODELS)
    if r.returncode != 0:
        raise SystemExit(f"\n{script} failed with exit code {r.returncode}; stopping here")
    print(f"\n  {script} finished in {time.time() - t0:.1f}s")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", default="labels", choices=STAGES)
    ap.add_argument("--population", default="reviewed", choices=["reviewed", "all"])
    ap.add_argument("--both-labels", action="store_true",
                    help="train the broad label too (needs pr_timeline)")
    ap.add_argument("--both-populations", action="store_true",
                    help="train on reviewed PRs and on all PRs, to show what the choice costs")
    ap.add_argument("--audit", type=int, default=50)
    a = ap.parse_args()

    todo = STAGES[STAGES.index(a.start):]
    if "labels" in todo:
        step("labels")
    if "features" in todo:
        step("features")
    if "train" in todo:
        labels = ["strict", "broad"] if a.both_labels else ["strict"]
        pops = ["reviewed", "all"] if a.both_populations else [a.population]
        for lab in labels:
            for pop in pops:
                step("train", "--label", lab, "--population", pop)
    if "evaluate" in todo:
        step("evaluate", "--audit", str(a.audit))


if __name__ == "__main__":
    main()
