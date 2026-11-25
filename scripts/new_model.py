"""Create a new model folder with the team's standard layout.

Usage, from the repository root:
    uv run python scripts/new_model.py <name>      (or: make new-model NAME=<name>)

<name> is snake_case, e.g. hotspots or ai_comments.
"""

import re
import subprocess
import sys
from pathlib import Path

STEPS = ["labels", "features", "baselines", "train", "evaluate", "predict"]

README = """# {name}

What this model predicts, in one or two sentences. Its unit, prediction moment and label are defined in
`.claude/skills/models/SKILL.md`.

## Run
```
uv run python -m {name}.labels
uv run python -m {name}.features
uv run python -m {name}.train
uv run python -m {name}.evaluate
```

## Experiment log
| Date | Story | Change | Validation result | Decision |
|---|---|---|---|---|
"""


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: uv run python scripts/new_model.py <snake_case_name>")
    name = sys.argv[1]
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        sys.exit("name must be snake_case: lowercase letters, digits and underscores, starting with a letter")
    if not (Path("pyproject.toml").is_file() and Path("core").is_dir()):
        sys.exit("run this from the repository root (core/ must exist)")
    model_dir = Path("models") / name
    if model_dir.exists():
        sys.exit(f"{model_dir} already exists")

    # 1. A uv library inside the workspace: src layout, no own .python-version, README written below.
    subprocess.run(
        [
            "uv",
            "init",
            "--lib",
            "--name",
            name,
            "--build-backend",
            "uv",
            "--no-readme",
            "--no-pin-python",
            "--vcs",
            "none",
            str(model_dir),
        ],
        check=True,
    )
    pyproject = model_dir / "pyproject.toml"
    pyproject.write_text(pyproject.read_text().replace("Add your description here", f"{name} model"))

    # 2. The standard pipeline modules.
    pkg = model_dir / "src" / name
    (pkg / "__init__.py").write_text(f'"""{name} model."""\n')
    for step in STEPS:
        (pkg / f"{step}.py").write_text(f'"""{step} step of the {name} model."""\n')

    # 3. Tests, fixtures and notebooks. outputs/ is created by the code and is gitignored.
    for folder in ("tests/fixtures", "notebooks"):
        (model_dir / folder).mkdir(parents=True)
        (model_dir / folder / ".gitkeep").touch()

    # 4. README with the experiment log every model keeps.
    (model_dir / "README.md").write_text(README.format(name=name))

    # 5. Depend on core through the workspace.
    subprocess.run(["uv", "add", "--package", name, "core"], check=True)

    print(f"Created {model_dir}. If the model is new, add its definition to the models skill first.")


if __name__ == "__main__":
    main()
