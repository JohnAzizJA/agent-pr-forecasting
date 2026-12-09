"""Render the setup kit's files for one repository from its rules JSON.

The input is one repository's rules: its name, the date its data runs up to, the commands found in its
CI and build files, and the rule records of the rules learner (`models` skill, "Rule record"). Each rule
goes where its `route` says: `agents_md` rules into AGENTS.md (and the Copilot and Cursor files),
`path_rule` rules into `.claude/rules/<area>.md`, and `check` rules into the Stop hook's list of checks.

`render()` returns every file as text, keyed by its path in the repository; nothing is written. The
command line writes them for a developer to review and commit:
`uv run python -m kit.render --rules <rules JSON> --out <repository root>`.
"""

import argparse
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jinja2 import Environment, PackageLoader, StrictUndefined

logger = logging.getLogger(__name__)

ROUTE_INSTRUCTION = "agents_md"
"""Rules written into AGENTS.md and the Copilot and Cursor instructions."""
ROUTE_PATH_RULE = "path_rule"
"""Rules written into `.claude/rules/<area>.md`, loaded only for matching paths."""
ROUTE_CHECK = "check"
"""Rules enforced by a command in the Stop hook rather than stated as text."""
ROUTES = frozenset({ROUTE_INSTRUCTION, ROUTE_PATH_RULE, ROUTE_CHECK})

CHECKS_TIMEOUT_SECONDS = 300
"""Timeout of the Stop hook: its first duplicate check loads (and once downloads) the embedding model."""
REGENERATE_COMMAND = "uv run python -m kit.render --rules <rules JSON> --out <repository root>"
"""How to regenerate the files, stated at the top of each one."""

FIXED_OUTPUTS = {
    "AGENTS.md": "AGENTS.md.j2",
    "CLAUDE.md": "CLAUDE.md.j2",
    ".claude/agents/explorer.md": "claude/agents/explorer.md.j2",
    ".claude/agents/reviewer.md": "claude/agents/reviewer.md.j2",
    ".claude/skills/task/SKILL.md": "claude/skills/task/SKILL.md.j2",
    ".claude/skills/prf-usage/SKILL.md": "claude/skills/prf-usage/SKILL.md.j2",
    ".claude/settings.json": "claude/settings.json.j2",
    ".claude/hooks/prf_checks.py": "claude/hooks/prf_checks.py.j2",
    ".claude/hooks/usage_log.py": "claude/hooks/usage_log.py.j2",
    ".github/copilot-instructions.md": "github/copilot-instructions.md.j2",
    ".cursor/rules/prf.mdc": "cursor/rules/prf.mdc.j2",
}
"""Output path in the repository -> template, for the files every repository gets."""
PATH_RULE_TEMPLATE = "claude/rules/area.md.j2"
PATH_RULE_FOLDER = ".claude/rules"

REQUIRED_KEYS = ("repo", "data_date", "commands", "rules")
REQUIRED_RULE_KEYS = ("rule_id", "text", "area", "category", "route", "evidence")


@dataclass(frozen=True)
class PathRuleFile:
    """One `.claude/rules/<name>.md` file: the rules of one area, loaded for its paths."""

    name: str
    paths: list[str]
    rules: list[dict[str, Any]]


def load_ruleset(path: Path) -> dict[str, Any]:
    """Read one repository's rules JSON and check it has what the templates need."""
    ruleset = json.loads(path.read_text(encoding="utf-8"))
    validate_ruleset(ruleset)
    return ruleset


def validate_ruleset(ruleset: dict[str, Any]) -> None:
    """Raise ValueError if a required key is missing or a rule has an unknown route."""
    missing = [key for key in REQUIRED_KEYS if key not in ruleset]
    if missing:
        raise ValueError(f"rules JSON is missing {missing}")
    for rule in ruleset["rules"]:
        missing = [key for key in REQUIRED_RULE_KEYS if key not in rule]
        if missing:
            raise ValueError(f"rule {rule.get('rule_id', '?')} is missing {missing}")
        if rule["route"] not in ROUTES:
            raise ValueError(f"rule {rule['rule_id']} has unknown route {rule['route']!r}")


def area_file_name(area: str) -> str:
    """File name for an area glob: its letters, digits, dots and dashes, e.g. `src/api/**` -> `src-api`."""
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", area).strip("-.")
    return name or "root"


def path_rule_files(rules: list[dict[str, Any]]) -> list[PathRuleFile]:
    """Group the path rules into one file per area name, in name order."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for rule in rules:
        if rule["route"] == ROUTE_PATH_RULE:
            grouped.setdefault(area_file_name(rule["area"]), []).append(rule)
    return [
        PathRuleFile(name=name, paths=sorted({rule["area"] for rule in group}), rules=group)
        for name, group in sorted(grouped.items())
    ]


def environment() -> Environment:
    """Jinja2 environment over the kit's templates; a missing variable is an error, not an empty string.

    `json` quotes a value as JSON without HTML-escaping `<` and `>` (unlike Jinja2's `tojson`).
    """
    env = Environment(
        loader=PackageLoader("kit", "templates"),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
        autoescape=False,
    )
    env.filters["json"] = json.dumps
    return env


def render(ruleset: dict[str, Any]) -> dict[str, str]:
    """Render every kit file for one repository: path in the repository -> file text."""
    validate_ruleset(ruleset)
    env = environment()
    rules = ruleset["rules"]
    context = {
        "repo": ruleset["repo"],
        "data_date": ruleset["data_date"],
        "commands": ruleset["commands"],
        "regenerate": REGENERATE_COMMAND,
        "instruction_rules": [rule for rule in rules if rule["route"] == ROUTE_INSTRUCTION],
        "check_rules": [rule for rule in rules if rule["route"] == ROUTE_CHECK],
        "path_rule_files": path_rule_files(rules),
        "path_rule_folder": PATH_RULE_FOLDER,
        "checks_timeout_seconds": CHECKS_TIMEOUT_SECONDS,
    }
    files = {path: env.get_template(template).render(context) for path, template in FIXED_OUTPUTS.items()}
    area_template = env.get_template(PATH_RULE_TEMPLATE)
    for area_file in context["path_rule_files"]:
        files[f"{PATH_RULE_FOLDER}/{area_file.name}.md"] = area_template.render(context, area=area_file)
    return files


def write(files: dict[str, str], out: Path) -> None:
    """Write the rendered files under `out`, creating folders as needed."""
    for relative, text in files.items():
        target = out / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    logger.info("wrote %d files under %s", len(files), out)


def main() -> None:
    """Render the kit files for one rules JSON into a repository folder."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rules", type=Path, required=True, help="one repository's rules JSON")
    parser.add_argument("--out", type=Path, required=True, help="repository root to write into")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    write(render(load_ruleset(args.rules)), args.out)


if __name__ == "__main__":
    main()
