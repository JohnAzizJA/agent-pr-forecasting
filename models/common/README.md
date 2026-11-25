# common/

The three things that must be **identical** across every model, because a
difference in any of them makes two models' numbers incomparable.

| file | what it owns |
|---|---|
| `aidev_common/config.py` | where the pulled tables are, the dataset pin (read from disk, never hardcoded), a memory-capped DuckDB connection, atomic parquet writes |
| `aidev_common/splits.py` | the three split schemes — time, held-out organisation, held-out agent — and `check_disjoint`, which fails a run if a held-out group leaks into training |
| `aidev_common/metrics.py` | PR-AUC, ROC-AUC, Brier, ECE, recall/precision@k, and the markdown tables |

It is a **library, not a project**: no `uv.lock`, no `.venv`, and no
third-party dependencies. Each model installs it as an editable path
dependency, so an edit here takes effect in every model immediately.

```toml
# in a model's pyproject.toml
dependencies = ["aidev-common", ...]

[tool.uv.sources]
aidev-common = { path = "../common", editable = true }
```

## What does NOT belong here

Anything only one model uses, even if a second one might want it later.
Shared code with a single caller is how a `common/` turns into a dumping
ground. Per-model labelling, features and training all live in the model's
own folder.
