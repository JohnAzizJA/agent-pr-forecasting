"""Tests of the kit's checks (description vs diff, code without tests, duplicate open PR), the study reader,
the hand-check sheets and the Stop-hook runner. No network: git, gh and the embedder are faked."""

import io
import json
import math
import zipfile
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest
from kit.checks import description, description_model, evaluate, run, study
from kit.checks.duplicates import PullRequest, duplicate_open_pr
from kit.checks.findings import Finding, is_doc, is_source, is_test
from kit.checks.tests_missing import code_without_tests, repository_has_tests

FIXTURES = Path(__file__).parent / "fixtures"
STUDY = FIXTURES / "pr_mci"


# --- file kinds --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "test", "doc", "source"),
    [
        ("tests/test_api.py", True, False, False),
        ("src/api.test.ts", True, False, False),
        ("pkg/server_test.go", True, False, False),
        ("src/main/java/FooTest.java", True, False, False),
        ("README.md", False, True, False),
        ("docs/setup.rst", False, True, False),
        ("requirements.txt", False, False, False),
        ("src/api.py", False, False, True),
        ("package.json", False, False, False),
    ],
)
def test_file_kinds(path: str, test: bool, doc: bool, source: bool) -> None:
    assert (is_test(path), is_doc(path), is_source(path)) == (test, doc, source)


# --- description vs diff -----------------------------------------------------------------------------


def kinds(findings: Sequence[Finding]) -> list[str]:
    return sorted(finding.kind for finding in findings)


def test_description_clean_case_has_no_findings() -> None:
    body = "Add `retry_request` to client.py, with tests.\n\n## Testing\n- `pytest tests/test_client.py`"
    patch = "+def retry_request(url):\n+    return get(url)"
    findings = description.description_vs_diff(
        "Add retry", body, ["src/client.py", "tests/test_client.py"], patch
    )
    assert findings == []
    assert not description.flagged(findings)


def test_description_flags_claims_the_diff_does_not_support() -> None:
    body = "Added unit tests and updated the docs. Changes config.yaml and adds `parse_settings`."
    findings = description.description_vs_diff("Fix parser", body, ["src/parser.py"], "+def parse(x): ...")
    assert kinds(findings) == ["docs_claimed", "file_not_changed", "symbol_not_in_diff", "tests_claimed"]
    assert all(finding.check == description.CHECK and finding.reason for finding in findings)
    assert description.flagged(findings)


def test_description_flags_work_described_with_no_files_changed() -> None:
    findings = description.description_vs_diff("Add caching", "Adds a cache layer.", [])
    assert kinds(findings) == ["no_changes"]
    assert description.flagged(findings)
    assert description.description_vs_diff("", "", []) == []


def test_description_ignores_files_run_in_the_testing_section() -> None:
    body = "## Summary\n- tweak parser\n\n## Testing\n- `python check_env.py`\n- `pytest -q`"
    assert description.description_vs_diff("Tweak parser", body, ["src/parser.py"], "+x = 1") == []


def test_description_omission_kinds_alone_do_not_flag() -> None:
    files = [f"engine/module_{index}.py" for index in range(12)]
    findings = description.description_vs_diff("Fix", "", files, "+x = 1")
    assert kinds(findings) == ["area_not_mentioned", "too_short"]
    assert not description.flagged(findings)


def test_inconsistency_score_counts_at_most_two_findings_per_kind() -> None:
    finding = Finding(description.CHECK, description.FILE_NOT_CHANGED, "r")
    expected = description.WEIGHTS[description.FILE_NOT_CHANGED] * description.MAX_PER_KIND
    assert description.inconsistency_score([finding] * 5) == expected


# --- code without tests ------------------------------------------------------------------------------


def test_code_without_tests_flags_code_change_in_tested_repository() -> None:
    findings = code_without_tests(["src/a.py", "README.md"], has_tests=True)
    assert len(findings) == 1
    assert "src/a.py" in findings[0].reason


@pytest.mark.parametrize(
    ("files", "has_tests"),
    [
        (["src/a.py", "tests/test_a.py"], True),
        (["src/a.py"], False),
        (["README.md", "package.json"], True),
        ([], True),
    ],
)
def test_code_without_tests_clean_cases(files: list[str], has_tests: bool) -> None:
    assert code_without_tests(files, has_tests) == []


def test_code_without_tests_names_at_most_five_files() -> None:
    reason = code_without_tests([f"src/m{index}.py" for index in range(8)], has_tests=True)[0].reason
    assert "and 3 more" in reason


def test_repository_has_tests_from_files_or_commands() -> None:
    assert repository_has_tests(["src/a.py", "tests/test_a.py"])
    assert repository_has_tests(["src/a.py"], {"test": "jest"})
    assert not repository_has_tests(["src/a.py"], {"build": "tsc"})


# --- duplicate open PR -------------------------------------------------------------------------------


def fake_embed(texts: Sequence[str | None]) -> np.ndarray:
    """Texts starting with the same word get the same vector; others are orthogonal."""
    words = sorted({(text or "").split()[0] for text in texts if text})
    rows = []
    for text in texts:
        vector = np.zeros(len(words) or 1, dtype=np.float32)
        if text:
            vector[words.index(text.split()[0])] = 1.0
        rows.append(vector)
    return np.stack(rows)


def test_duplicate_open_pr_flags_similar_open_pr() -> None:
    pr = PullRequest(7, "Upgrade lodash to 4.17.21", "Bumps lodash.")
    others = [PullRequest(3, "Upgrade lodash", "Same bump."), PullRequest(4, "Fix typo", "Docs.")]
    findings = duplicate_open_pr(pr, others, fake_embed)
    assert len(findings) == 1
    assert "#3" in findings[0].reason


def test_duplicate_open_pr_clean_case() -> None:
    pr = PullRequest(7, "Upgrade lodash", "")
    others = [PullRequest(7, "Upgrade lodash", ""), PullRequest(4, "Fix typo", "")]
    assert duplicate_open_pr(pr, others, fake_embed) == []
    assert duplicate_open_pr(pr, [], fake_embed) == []


# --- study reader ------------------------------------------------------------------------------------


def test_parse_annotation_reads_inputs_and_stops_before_annotation() -> None:
    text = (STUDY / "data/manual_annotations/pr_101_Codex_feat.md").read_text(encoding="utf-8")
    title, body, files, patch = study.parse_annotation(text)
    assert title == "Add retry to the HTTP client"
    assert body.startswith("## Summary") and "pytest tests/test_client.py" in body
    assert files == ("src/client.py", "tests/test_client.py")
    assert "retry_request" in patch and "Consensus" not in patch


def test_load_labels_test_prs_from_csv_and_development_prs_from_consensus() -> None:
    prs = {pr.pr_id: pr for pr in study.load(STUDY)}
    assert (prs[101].split, prs[101].label, prs[101].misaligned) == (study.TEST, "partial", False)
    assert (prs[202].split, prs[202].label, prs[202].misaligned) == (study.DEVELOPMENT, "misaligned", True)
    assert prs[202].files == ()
    assert "setup.py" not in prs[202].body


def test_download_unpacks_only_annotations_and_csv(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("PR-MCI-x/data/manual_annotations_validation.csv", "pr_id,consensus_label\n")
        archive.writestr("PR-MCI-x/data/manual_annotations/pr_1_Codex_a.md", "# x")
        archive.writestr("PR-MCI-x/code/run.py", "print(1)")
    assert study.download(tmp_path, fetch=lambda _: buffer.getvalue()) == 2
    assert not (tmp_path / "code").exists()
    assert study.download(tmp_path, fetch=lambda _: b"") == 0


# --- evaluation helpers ------------------------------------------------------------------------------


def test_best_threshold_and_scores() -> None:
    labels, scores = [1, 1, 0, 0], [2.0, 1.0, 1.0, 0.0]
    assert evaluate.best_threshold(labels, scores) == 1.0
    result = evaluate.scored(labels, scores, 2.0)
    assert (result["precision"], result["recall"], result["n_flagged"]) == (1.0, 0.5, 1)


def test_stratified_folds_spread_positives() -> None:
    folds = evaluate.stratified_folds([1] * 10 + [0] * 10, folds=5)
    assert all(sum(1 for index in range(10) if folds[index] == fold) == 2 for fold in range(5))


def test_hand_check_precision_from_a_filled_sheet() -> None:
    sheet = "\n".join(
        [
            "- Verdict: [x] right  [ ] wrong  [ ] cannot tell",
            "- Verdict: [x] right  [ ] wrong  [ ] cannot tell",
            "- Verdict: [ ] right  [x] wrong  [ ] cannot tell",
            "- Verdict: [ ] right  [ ] wrong  [x] cannot tell",
            "- Verdict: [ ] right  [ ] wrong  [ ] cannot tell",
        ]
    )
    result = evaluate.hand_check_precision(sheet)
    assert result["precision"] == pytest.approx(2 / 3)
    assert (result["n_judged"], result["cannot_tell"], result["unmarked"]) == (3, 1, 1)
    assert math.isnan(evaluate.hand_check_precision("")["precision"])


# --- Stop-hook runner --------------------------------------------------------------------------------


def fake_shell(outputs: dict[str, str | None]):
    """A shell that answers by the longest key the command starts with; anything unknown fails."""

    def run_command(command: Sequence[str], folder: Path) -> str | None:
        line = " ".join(command)
        keys = [key for key in outputs if line == key or line.startswith(key + " ")]
        return outputs[max(keys, key=len)] if keys else None

    return run_command


def test_runner_reports_findings_and_exits_two(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    shell = fake_shell(
        {
            "git merge-base": "abc\n",
            "git diff": "src/app.py\n",
            "git ls-files": "src/app.py\ntests/test_app.py\n",
            "git ls-files --others": "",
        }
    )
    code = run.main(json.dumps({"cwd": str(tmp_path)}), run=shell)
    assert code == run.FINDINGS_EXIT
    assert "[code_without_tests]" in capsys.readouterr().err


def test_runner_clean_case_exits_zero(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    shell = fake_shell({"git diff": "src/app.py\ntests/test_app.py\n", "git ls-files": "tests/test_app.py\n"})
    assert run.main(json.dumps({"cwd": str(tmp_path)}), run=shell) == 0
    assert capsys.readouterr().err == ""


def test_runner_stops_when_hook_already_active(tmp_path: Path) -> None:
    def failing(command: Sequence[str], folder: Path) -> str | None:
        raise AssertionError("no command should run")

    assert run.main(json.dumps({"stop_hook_active": True}), run=failing) == 0


def test_run_checks_uses_pr_for_description_and_duplicates() -> None:
    pr = PullRequest(9, "Upgrade lodash", "Added tests for the upgrade.")
    inputs = run.CheckInputs(["package.json"], "", False, pr, [PullRequest(2, "Upgrade lodash", "")])
    checks = sorted({finding.check for finding in run.run_checks(inputs, fake_embed, always_flags())})
    assert checks == ["description_vs_diff", "duplicate_open_pr"]


def test_test_commands_from_package_json_and_makefile(tmp_path: Path) -> None:
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": "jest"}}), encoding="utf-8")
    (tmp_path / "Makefile").write_text("test:\n\tpytest\nbuild:\n\tgo build\n", encoding="utf-8")
    assert run.test_commands(tmp_path) == {"test": "make test"}


def test_description_keeps_sentences_that_only_start_with_testing_words() -> None:
    body = "Validation now rejects empty names. Added tests."
    findings = description.description_vs_diff("Reject empty names", body, ["src/names.py"], "+x = 1")
    assert kinds(findings) == ["tests_claimed"]


def test_duplicate_finding_points_at_the_other_pr() -> None:
    pr = PullRequest(7, "Upgrade lodash", "")
    assert duplicate_open_pr(pr, [PullRequest(3, "Upgrade lodash too", "")], fake_embed)[0].ref == "3"


def test_npm_default_test_script_is_not_a_test_command(tmp_path: Path) -> None:
    script = 'echo "Error: no test specified" && exit 1'
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"test": script}}), encoding="utf-8")
    assert run.test_commands(tmp_path) == {}


def test_untracked_file_text_joins_the_patch(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "retry.py").write_text("def retry_request(url): ...\n", encoding="utf-8")
    shell = fake_shell({"git ls-files --others": "src/retry.py\n", "git diff": ""})
    inputs = run.gather(tmp_path, shell)
    assert inputs.changed_files == ["src/retry.py"]
    assert "retry_request" in inputs.patch


# --- description model -------------------------------------------------------------------------------


def always_flags(threshold: float = 0.0, pushed: tuple[str, ...] = ()) -> description_model.DescriptionModel:
    """A model that flags every PR when the threshold is at most 0.5; `pushed` features get weight 1."""
    weights = [1.0 if name in pushed else 0.0 for name in description_model.FEATURES]
    size = len(weights)
    return description_model.DescriptionModel([0.0] * size, [1.0] * size, weights, 0.0, threshold, 1.0)


def test_features_follow_the_feature_list() -> None:
    row = description_model.features("docs: update guide", "", ["src/app.py", "README.md"], "+x\n-y")
    named = dict(zip(description_model.FEATURES, row, strict=True))
    assert len(row) == len(description_model.FEATURES)
    assert named["docs_title_code_changed"] == 1.0
    assert named["empty_body"] == 1.0
    assert named["source_share"] == 0.5


def test_model_check_lists_only_mismatches_the_model_counts() -> None:
    model = always_flags(pushed=("file_not_changed",))
    findings = description_model.check(
        "Fix parser", "Added unit tests. Changed `src/lexer.py`.", ["src/parser.py"], "+x", model
    )
    assert findings[0].kind == description_model.KIND and "do not seem to match" in findings[0].reason
    assert "file not changed" in findings[0].reason
    assert "file_not_changed" in kinds(findings) and "tests_claimed" not in kinds(findings)


def test_model_check_clean_case_has_no_findings() -> None:
    assert description_model.check("Fix parser", "", ["src/parser.py"], "+x", always_flags(0.9)) == []


def test_no_changes_is_reported_whatever_the_model_says() -> None:
    findings = description_model.check("Add OAuth login", "Adds OAuth login.", [], "", always_flags(0.9))
    assert kinds(findings) == ["no_changes"]


def test_without_a_model_the_rules_decide(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    missing = tmp_path / "missing.json"
    flagged = description_model.check(
        "Fix parser", "Added unit tests and docs.", ["src/parser.py"], "+x", model_file=missing
    )
    assert "tests_claimed" in kinds(flagged) and "not used" in caplog.text
    assert description_model.check("Fix parser", "", ["src/parser.py"], "+x", model_file=missing) == []


def test_load_rejects_bad_or_stale_files(tmp_path: Path) -> None:
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    stale = tmp_path / "stale.json"
    stale.write_text(json.dumps({"features": ["x"], **asdict(always_flags())}), encoding="utf-8")
    assert description_model.load(bad) is None and description_model.load(stale) is None


def test_fit_separates_a_simple_signal_and_round_trips(tmp_path: Path) -> None:
    rows = np.array([[0.0], [0.1], [0.9], [1.0]] * 5)
    labels = np.array([0, 0, 1, 1] * 5)
    model = description_model.fit(rows, labels, l2=1.0)
    scores = model.probabilities(rows)
    assert scores[labels == 1].min() > scores[labels == 0].max()
    full = always_flags(0.7)
    target = tmp_path / "model.json"
    description_model.save(full, target)
    assert description_model.load(target) == full


def test_fit_has_converged() -> None:
    rng = np.random.default_rng(0)
    rows = rng.normal(size=(200, 3))
    labels = (rows[:, 0] + rng.normal(size=200) > 1).astype(int)
    fitted = description_model.fit(rows, labels, l2=100.0)
    longer = description_model.fit(rows, labels, l2=100.0, iterations=10 * description_model.ITERATIONS)
    assert np.allclose(fitted.probabilities(rows), longer.probabilities(rows), atol=0.01)


def test_fit_needs_both_classes() -> None:
    with pytest.raises(ValueError):
        description_model.fit(np.zeros((4, 1)), np.zeros(4), l2=1.0)


def test_nested_cross_validation_chooses_inside_training_folds() -> None:
    rng = np.random.default_rng(1)
    rows = rng.normal(size=(100, 2))
    labels = (rows[:, 0] + rng.normal(size=100) > 0.8).astype(int)
    result, final = evaluate.nested_cross_validated(rows, labels)
    assert all(fold["l2"] in description_model.L2_GRID for fold in result["folds"])
    assert final.l2 in description_model.L2_GRID and "threshold" not in result
    assert result["n"] == 100 and result["n_positive"] == int(labels.sum())


def test_shipped_model_loads() -> None:
    model = description_model.load()
    assert model is not None and len(model.weights) == len(description_model.FEATURES)
