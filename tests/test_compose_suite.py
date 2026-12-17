"""compose.suite.yaml gives the containers the suite file the way argus-cortex reads it in a container."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SUITE_GID = "8120"  # argus_cortex.settings.SUITE_GID: the group of the root:argus 640 /etc/argus/suite.env


def test_the_suite_file_is_reached_through_its_group_not_a_looser_mode():
    """uid 10001 reads /etc/argus/suite.env as a member of group argus. A bind mount of someone's own file
    could only be read if it were opened to every local user, which would expose the suite's tokens."""
    compose = yaml.safe_load((ROOT / "compose.suite.yaml").read_text(encoding="utf-8"))
    for name, service in compose["services"].items():
        assert SUITE_GID in [str(g) for g in service.get("group_add", [])], name
        (mount,) = service["volumes"]
        assert (mount["source"], mount["target"], mount["read_only"]) == ("/etc/argus", "/etc/argus", True), name


def test_suite_gid_matches_argus_cortex():
    from argus_cortex import settings

    assert str(settings.SUITE_GID) == SUITE_GID
