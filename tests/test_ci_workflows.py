"""CI runs the suite's lint and branch rules, and the suite check runs on the default branch."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
CI = ROOT / ".github" / "workflows" / "ci.yml"
SUITE = ROOT / ".github" / "workflows" / "suite.yml"


def test_ci_runs_suite_rules_and_branch_rules() -> None:
    jobs = yaml.safe_load(CI.read_text())["jobs"]
    assert jobs["suite-rules"]["uses"].startswith("smk762/argus-ci/.github/workflows/suite-rules.yml@")
    assert jobs["branch-rules"]["uses"].startswith("smk762/argus-ci/.github/workflows/branch-rules.yml@")
    assert (ROOT / ".suite-rules-baseline.json").is_file()
    assert (ROOT / "INVARIANTS.md").is_file()


def test_suite_check_runs_on_dev_pull_requests() -> None:
    workflow = yaml.safe_load(SUITE.read_text())
    # PyYAML reads the key `on` as boolean True.
    triggers = workflow.get("on", workflow.get(True))
    assert workflow["permissions"] == {"contents": "read"}
    assert "dev" in triggers["push"]["branches"]
    assert "dev" in triggers["pull_request"]["branches"]
    assert "main" in triggers["push"]["branches"]
