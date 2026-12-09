"""Evaluate the kit's checks. Four steps, each run alone:

- `description`: precision, recall and F1 of the description check on the study's 600 labelled PRs, next
  to the published detector. Two versions: the rules alone (weights and threshold from the 374
  development PRs, plus a threshold-only 5-fold cross-validation), and the model of
  `kit.checks.description_model`, measured by nested 5-fold cross-validation (ridge strength and
  threshold chosen inside each training fold). It also fits the final model on all 600 and writes it to
  `DATA_DIR/interim/kit_checks/`.
- `ship-model`: copies that fitted model into the kit (`description_model.MODEL_FILE`), which the Stop
  hook loads. Run it only after reading the `description` results.
- `sheets`: samples `HAND_CHECK_SIZE` flags of the code-without-tests check and of the duplicate check from
  AIDev and writes one hand-check sheet each, for a person to fill in.
- `precision`: reads the filled sheets and reports each check's precision.

Outputs go to `DATA_DIR/interim/kit_checks/` (`core.config.kit_paths`):
`uv run python -m kit.checks.evaluate <step>`.
"""

import argparse
import json
import logging
import math
import random
import re
import shutil
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import duckdb
import numpy as np
from core.config import SEED, interim_paths, kit_paths, load_settings
from core.embeddings import embed

from core import aidev, base_table, metrics
from kit.checks import description, description_model, study
from kit.checks.duplicates import PullRequest, duplicate_open_pr
from kit.checks.findings import Finding, is_source, is_test
from kit.checks.tests_missing import code_without_tests

logger = logging.getLogger(__name__)

PUBLISHED = {"precision": 0.742, "recall": 0.548, "f1": 0.630}
"""PR-MCI on the 600 PRs, with its threshold tuned on the same 600 (in-sample)."""
PUBLISHED_CV = {"precision": 0.733, "recall": 0.536, "f1": 0.600, "threshold": 0.606}
"""PR-MCI's 5-fold cross-validation on the 600: means over the folds (its `kfold_validation_summary.json`)."""
FOLDS = 5
HAND_CHECK_SIZE = 50
DESCRIPTION_METRICS = "description_metrics.json"
FITTED_MODEL = "description_model.json"
UNTESTED_SHEET = "code_without_tests_sheet.md"
DUPLICATE_SHEET = "duplicate_open_pr_sheet.md"
SHEETS_SUMMARY = "sheets_summary.json"
PRECISION_METRICS = "hand_check_precision.json"
DUPLICATE_WINDOW_DAYS = 7
"""Candidates of the duplicate check: PRs of the same repository opened in the week before, still open."""
DUPLICATE_FOCAL_PRS = 2000
"""PRs whose same-week open PRs are compared, drawn with `SEED` (about 12 candidates each)."""
MAX_CANDIDATES = 50
"""At most this many of the most recent candidates per PR, so a few very busy repositories do not dominate."""
SHEET_FILES_SHOWN = 15
SHEET_BODY_CHARS = 400
RIGHT, WRONG, UNSURE = "right", "wrong", "cannot tell"
VERDICT = re.compile(
    r"- Verdict: \[(?P<right>[ xX])\] right\s+\[(?P<wrong>[ xX])\] wrong\s+\[(?P<unsure>[ xX])\]"
)


def best_threshold(labels: Sequence[int], scores: Sequence[float]) -> float:
    """The score threshold with the best F1 (the higher threshold on a tie)."""
    candidates = sorted(set(scores), reverse=True)
    return max(candidates, key=lambda threshold: metrics.f1_at_threshold(labels, scores, threshold).value)


def scored(labels: Sequence[int], scores: Sequence[float], threshold: float) -> dict[str, float | int]:
    """Precision, recall and F1 at a threshold, with the sample size."""
    return {
        "threshold": threshold,
        "precision": metrics.precision_at_threshold(labels, scores, threshold).value,
        "recall": metrics.recall_at_threshold(labels, scores, threshold).value,
        "f1": metrics.f1_at_threshold(labels, scores, threshold).value,
        "n": len(labels),
        "n_positive": sum(labels),
        "n_flagged": sum(score >= threshold for score in scores),
    }


def stratified_folds(labels: Sequence[int], folds: int = FOLDS, seed: int = SEED) -> list[int]:
    """A fold number per item, with positives and negatives spread evenly over the folds."""
    rng = random.Random(seed)
    assignment = [0] * len(labels)
    for value in (0, 1):
        indexes = [index for index, label in enumerate(labels) if label == value]
        rng.shuffle(indexes)
        for position, index in enumerate(indexes):
            assignment[index] = position % folds
    return assignment


def cross_validated(labels: Sequence[int], scores: Sequence[float]) -> dict:
    """Pooled out-of-fold precision, recall and F1, each fold's threshold chosen on the other folds."""
    folds = stratified_folds(labels)
    flagged = [0.0] * len(labels)
    thresholds = []
    for fold in range(FOLDS):
        train = [index for index, value in enumerate(folds) if value != fold]
        threshold = best_threshold([labels[i] for i in train], [scores[i] for i in train])
        thresholds.append(threshold)
        for index, value in enumerate(folds):
            if value == fold:
                flagged[index] = 1.0 if scores[index] >= threshold else 0.0
    return {**scored(labels, flagged, 1.0), "fold_thresholds": thresholds}


def evaluate_description(folder: Path, model_target: Path) -> dict:
    """Score the description check on the development and test PRs of the study, and write the model
    fitted on all test PRs to `model_target`."""
    prs = study.load(folder)
    result: dict = {
        "study_commit": study.STUDY_COMMIT,
        "published_in_sample": PUBLISHED,
        "published_cv": PUBLISHED_CV,
    }
    for split in (study.DEVELOPMENT, study.TEST):
        chosen = [pr for pr in prs if pr.split == split]
        labels = [int(pr.misaligned) for pr in chosen]
        findings = [description.description_vs_diff(pr.title, pr.body, pr.files, pr.patch) for pr in chosen]
        scores = [description.inconsistency_score(found) for found in findings]
        kinds = Counter(kind for found in findings for kind in {finding.kind for finding in found})
        result[split] = {
            **scored(labels, scores, description.DESCRIPTION_SCORE_THRESHOLD),
            "prs_with_kind": dict(sorted(kinds.items())),
            "labels": dict(Counter(pr.label for pr in chosen)),
        }
        if split == study.TEST:
            result["test_cross_validated"] = cross_validated(labels, scores)
            # Tuned on the 600 themselves: only to compare like for like with PR-MCI's in-sample numbers.
            result["test_in_sample_best"] = scored(labels, scores, best_threshold(labels, scores))
            rows = np.array(
                [description_model.features(pr.title, pr.body, pr.files, pr.patch) for pr in chosen]
            )
            result["model_nested_cv"], final = nested_cross_validated(rows, np.array(labels))
            result["model_in_sample"] = scored(labels, final.probabilities(rows).tolist(), final.threshold)
            description_model.save(final, model_target)
    return result


def _fit_with_threshold(
    rows: np.ndarray, labels: np.ndarray, l2: float
) -> description_model.DescriptionModel:
    """Fit the model, then set its threshold to the best F1 on the same training PRs."""
    model = description_model.fit(rows, labels, l2)
    return replace(model, threshold=best_threshold(labels.tolist(), model.probabilities(rows).tolist()))


def choose_l2(rows: np.ndarray, labels: np.ndarray) -> float:
    """The ridge strength with the best out-of-fold PR-AUC, by cross-validation inside the given PRs."""
    folds = np.array(stratified_folds(labels.tolist()))
    areas = {}
    for l2 in description_model.L2_GRID:
        scores = np.zeros(len(labels))
        for fold in range(FOLDS):
            model = description_model.fit(rows[folds != fold], labels[folds != fold], l2)
            scores[folds == fold] = model.probabilities(rows[folds == fold])
        areas[l2] = metrics.pr_auc(labels.tolist(), scores.tolist()).value
    return max(description_model.L2_GRID, key=lambda l2: areas[l2])


def nested_cross_validated(
    rows: np.ndarray, labels: np.ndarray
) -> tuple[dict, description_model.DescriptionModel]:
    """Out-of-fold metrics of the model, with ridge strength and threshold chosen inside each training
    fold; and the final model, chosen and fitted the same way on all PRs."""
    folds = np.array(stratified_folds(labels.tolist()))
    scores = np.zeros(len(labels))
    flagged = np.zeros(len(labels))
    chosen = []
    for fold in range(FOLDS):
        train, held_out = folds != fold, folds == fold
        model = _fit_with_threshold(rows[train], labels[train], choose_l2(rows[train], labels[train]))
        chosen.append({"l2": model.l2, "threshold": model.threshold})
        scores[held_out] = model.probabilities(rows[held_out])
        flagged[held_out] = scores[held_out] >= model.threshold
    per_fold_f1 = [
        metrics.f1_at_threshold(labels[folds == fold].tolist(), flagged[folds == fold].tolist(), 1.0).value
        for fold in range(FOLDS)
    ]
    pooled = {
        key: value
        for key, value in scored(labels.tolist(), flagged.tolist(), 1.0).items()
        if key != "threshold"
    }
    result = {
        **pooled,
        "f1_mean_over_folds": float(np.mean(per_fold_f1)),
        "f1_per_fold": per_fold_f1,
        "roc_auc": metrics.roc_auc(labels.tolist(), scores.tolist()).value,
        "pr_auc": metrics.pr_auc(labels.tolist(), scores.tolist()).value,
        "folds": chosen,
    }
    return result, _fit_with_threshold(rows, labels, choose_l2(rows, labels))


@dataclass(frozen=True)
class Flag:
    """One check flag drawn from AIDev for a person to judge."""

    pr_id: int
    finding: Finding
    details: list[str]


def _links(con: duckdb.DuckDBPyConnection, pr_ids: Sequence[int]) -> dict[int, tuple[str, str, str]]:
    """Link, title and body of each PR."""
    rows = con.execute(
        """SELECT CAST(p.id AS BIGINT), 'https://github.com/' || r.full_name || '/pull/' || p.number,
                  coalesce(p.title, ''), coalesce(p.body, '')
           FROM pull_request p JOIN repository r ON r.id = p.repo_id
           WHERE CAST(p.id AS BIGINT) IN (SELECT UNNEST(?))""",
        [list(pr_ids)],
    ).fetchall()
    return {pr_id: (link, title, body) for pr_id, link, title, body in rows}


def untested_flags(con: duckdb.DuckDBPyConnection, commit_details: Path) -> tuple[list[Flag], dict]:
    """Every code-without-tests flag on the reviewed PRs, and the counts behind it.

    A PR's files are all files its commits touch. The repository counts as having tests when an earlier
    PR of the same repository (in the same reviewed PRs) changed a test file: what a repository looked
    like at the time is not in AIDev, so this is a lower bound on repositories with tests.
    """
    rows = con.execute(
        f"""SELECT DISTINCT d.pr_id, d.filename, b.repo_id, b.created_at
            FROM read_parquet('{commit_details.as_posix()}') d JOIN base_prs b ON b.pr_id = d.pr_id
            WHERE d.filename IS NOT NULL"""
    ).fetchall()
    files: dict[int, list[str]] = defaultdict(list)
    opened: dict[int, tuple[int, object]] = {}
    for pr_id, filename, repo_id, created_at in rows:
        files[pr_id].append(filename)
        opened[pr_id] = (repo_id, created_at)
    first_test: dict[int, object] = {}
    for pr_id, paths in files.items():
        repo_id, created_at = opened[pr_id]
        if any(is_test(path) for path in paths) and (
            repo_id not in first_test or created_at < first_test[repo_id]
        ):
            first_test[repo_id] = created_at
    flags = []
    has_tests = 0
    for pr_id in sorted(files):
        repo_id, created_at = opened[pr_id]
        earlier = repo_id in first_test and first_test[repo_id] < created_at
        has_tests += earlier
        for finding in code_without_tests(sorted(files[pr_id]), earlier):
            flags.append(Flag(pr_id, finding, _sources_first(files[pr_id])))
    counts = {"prs": len(files), "prs_in_repositories_with_tests": has_tests, "flagged": len(flags)}
    return flags, counts


def _sources_first(paths: Sequence[str]) -> list[str]:
    """The paths a person needs to judge a flag: source files first, at most `SHEET_FILES_SHOWN`."""
    return sorted(paths, key=lambda path: (not is_source(path), path))[:SHEET_FILES_SHOWN]


def duplicate_flags(
    con: duckdb.DuckDBPyConnection, focal_prs: int = DUPLICATE_FOCAL_PRS
) -> tuple[list[Flag], dict]:
    """Duplicate-open-PR flags for a sample of PRs against their same-week open PRs, and the counts."""
    pairs = con.execute(
        f"""WITH focal AS (
                SELECT a.pr_id FROM base_prs a
                WHERE EXISTS (SELECT 1 FROM base_prs b WHERE {_open_candidate()})
                ORDER BY hash(a.pr_id + {SEED}) LIMIT {focal_prs}
            ), ranked AS (
                SELECT a.pr_id AS focal, b.pr_id AS candidate,
                       row_number() OVER (PARTITION BY a.pr_id ORDER BY b.created_at DESC) AS rank
                FROM base_prs a JOIN focal USING (pr_id) JOIN base_prs b ON {_open_candidate()}
            )
            SELECT focal, candidate FROM ranked WHERE rank <= {MAX_CANDIDATES}"""
    ).fetchall()
    candidates: dict[int, list[int]] = defaultdict(list)
    for focal, candidate in pairs:
        candidates[focal].append(candidate)
    texts = _links(con, sorted({pr for pair in pairs for pr in pair}))
    prs = {pr_id: PullRequest(pr_id, title, body) for pr_id, (_, title, body) in texts.items()}
    keys = sorted(prs)
    vectors = dict(zip(keys, embed([prs[key].text for key in keys]), strict=True))
    by_text = {prs[key].text: vectors[key] for key in keys}

    def lookup(batch: Sequence[str | None]) -> np.ndarray:
        return np.stack([by_text[text] for text in batch])

    flags = []
    for focal in sorted(candidates):
        others = [prs[candidate] for candidate in candidates[focal] if candidate in prs]
        if focal not in prs:
            continue
        for finding in duplicate_open_pr(prs[focal], others, lookup):
            flags.append(Flag(focal, finding, [finding.ref or ""]))
    counts = {"focal_prs": len(candidates), "pairs": len(pairs), "texts": len(keys), "flagged": len(flags)}
    return flags, counts


def _open_candidate() -> str:
    """SQL condition: `b` is a PR of `a`'s repository opened in the week before `a` and still open then."""
    return (
        f"b.repo_id = a.repo_id AND b.created_at < a.created_at "
        f"AND b.created_at >= a.created_at - INTERVAL {DUPLICATE_WINDOW_DAYS} DAY "
        "AND (b.closed_at IS NULL OR b.closed_at > a.created_at)"
    )


def sample(flags: Sequence[Flag], size: int = HAND_CHECK_SIZE, seed: int = SEED) -> list[Flag]:
    """A reproducible random sample of flags (all of them if there are fewer)."""
    return random.Random(seed).sample(list(flags), min(size, len(flags)))


def _excerpt(text: str) -> str:
    """The start of a PR body on one line, for the sheet."""
    flat = re.sub(r"\s+", " ", text).strip()
    return flat[:SHEET_BODY_CHARS] + ("..." if len(flat) > SHEET_BODY_CHARS else "") if flat else "(empty)"


def write_sheet(
    con: duckdb.DuckDBPyConnection, title: str, guide: str, flags: Sequence[Flag], target: Path
) -> None:
    """Write a hand-check sheet: one section per flag, with its PR, reason and an empty verdict."""
    related = [
        int(detail) for flag in flags if flag.finding.check == "duplicate_open_pr" for detail in flag.details
    ]
    links = _links(con, [flag.pr_id for flag in flags] + related)
    parts = [
        f"# {title}\n",
        f"{len(flags)} flags drawn with seed {SEED}. {guide}",
        "Mark one box per flag with x.\n",
    ]
    for number, flag in enumerate(flags, start=1):
        link, pr_title, body = links.get(flag.pr_id, ("unknown", "", ""))
        parts += [
            f"## {number}. PR {flag.pr_id}\n",
            f"- PR: {link}",
            f"- Title: {pr_title}",
            f"- Reason: {flag.finding.reason}",
        ]
        if flag.finding.check == "duplicate_open_pr":
            other_link, other_title, other_body = links.get(int(flag.details[0]), ("unknown", "", ""))
            parts += [
                f"- Body: {_excerpt(body)}",
                f"- Open PR: {other_link}",
                f"- Its title: {other_title}",
                f"- Its body: {_excerpt(other_body)}",
            ]
        else:
            parts.append("- Files: " + ", ".join(f"`{path}`" for path in flag.details))
        parts.append(f"- Verdict: [ ] {RIGHT}  [ ] {WRONG}  [ ] {UNSURE}\n")
    target.write_text("\n".join(parts), encoding="utf-8")


def read_verdicts(sheet: str) -> Counter:
    """How many flags of a filled sheet were marked right, wrong or cannot tell (unmarked ones too)."""
    verdicts: Counter = Counter()
    for match in VERDICT.finditer(sheet):
        marked = [name for name in ("right", "wrong", "unsure") if match.group(name) in "xX"]
        verdicts[marked[0] if len(marked) == 1 else "unmarked"] += 1
    return verdicts


def hand_check_precision(sheet: str) -> dict:
    """Precision of a check from its filled sheet: right flags over flags judged right or wrong."""
    verdicts = read_verdicts(sheet)
    labels = [1] * verdicts["right"] + [0] * verdicts["wrong"]
    result = metrics.precision_at_threshold(labels, [1.0] * len(labels), 1.0) if labels else None
    return {
        "precision": result.value if result else math.nan,
        "n_judged": len(labels),
        "n_right": verdicts["right"],
        "cannot_tell": verdicts["unsure"],
        "unmarked": verdicts["unmarked"],
    }


def make_sheets(paths_checks: Path, focal_prs: int = DUPLICATE_FOCAL_PRS) -> dict:
    """Draw the flags of the two AIDev-evaluated checks and write their hand-check sheets."""
    interim = interim_paths(load_settings().data_dir)
    con = aidev.connect(tables=["pull_request", "repository"])
    base_table.register(con, interim.base_table)
    summary = {}
    untested, summary["code_without_tests"] = untested_flags(con, interim.commit_details)
    write_sheet(
        con,
        "Hand check: code changed without tests (kit.checks.tests_missing)",
        "Right: source code changed, no test changed, and the change needed a test. Wrong: no test was "
        "needed (generated, config-like or trivial code) or the repository does not test this code.",
        sample(untested),
        paths_checks / UNTESTED_SHEET,
    )
    duplicates, summary["duplicate_open_pr"] = duplicate_flags(con, focal_prs)
    write_sheet(
        con,
        "Hand check: duplicate open PR (kit.checks.duplicates)",
        "Right: the open PR makes the same change, so one of the two is redundant. Wrong: a different "
        "change that only looks alike (for example a template title or body).",
        sample(duplicates),
        paths_checks / DUPLICATE_SHEET,
    )
    return summary


def main() -> None:
    """Run one evaluation step."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("step", choices=["description", "ship-model", "sheets", "precision"])
    parser.add_argument("--focal-prs", type=int, default=DUPLICATE_FOCAL_PRS)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    paths = kit_paths(load_settings().data_dir)
    paths.checks.mkdir(parents=True, exist_ok=True)
    if args.step == "description":
        result = evaluate_description(paths.study, paths.checks / FITTED_MODEL)
        (paths.checks / DESCRIPTION_METRICS).write_text(json.dumps(result, indent=2), encoding="utf-8")
        logger.info("%s", re.sub(r"\s+", " ", json.dumps(result)))
    elif args.step == "ship-model":
        shutil.copyfile(paths.checks / FITTED_MODEL, description_model.MODEL_FILE)
        logger.info("model copied to %s", description_model.MODEL_FILE)
    elif args.step == "sheets":
        summary = make_sheets(paths.checks, args.focal_prs)
        (paths.checks / SHEETS_SUMMARY).write_text(json.dumps(summary, indent=2), encoding="utf-8")
        logger.info("sheets written to %s: %s", paths.checks, summary)
    else:
        result = {
            name: hand_check_precision((paths.checks / sheet).read_text(encoding="utf-8"))
            for name, sheet in (
                ("code_without_tests", UNTESTED_SHEET),
                ("duplicate_open_pr", DUPLICATE_SHEET),
            )
        }
        (paths.checks / PRECISION_METRICS).write_text(json.dumps(result, indent=2), encoding="utf-8")
        logger.info("%s", result)


if __name__ == "__main__":
    main()
