# Test rules

- pytest. Tests live in each member's `tests/` folder, named `test_<member>_<thing>.py`. `make test` must
  pass before a story is done.
- Unit tests never touch the network or the real AIDev data. Use small fixtures in `tests/fixtures/`:
  a few hand-written rows where the right answer is known.

## What to test
- **Label rules:** a fixture with known cases (positive, negative, dropped) gives exactly those labels.
- **Leakage:** a feature built for a PR does not change when data after its prediction moment is added.
- **Splits:** no repository appears in both train and test of the held-out-repo split; the time split is
  strictly ordered; every model gets the same split for the same input.
- **Account groups:** known humans, AI reviewers, bots and agents are classified correctly.
- **Corpus:** each source's fixture (kept and dropped rows) gives exactly those rows, and
  `core.corpus.load(before=T)` returns nothing created at or after T.
- **Kit:** every rendered template is snapshot-tested; each check has a case with findings and a clean case.
- **Privacy:** the session-log reader keeps no prompt text, path or secret from a fixture log.
- **Interfaces:** `predict()` returns a `Prediction` whose `items` are `ScoredItem`s, each with an id, a
  score and its drivers (one item for PR-level models); `rules_for(repo)` returns the repository's rules.

## What not to test here
- Model quality. That is the job of `evaluate.py`, on real data and the real splits.
- Exact text produced by an LLM.
