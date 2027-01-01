"""A tag publishes a GitHub Release only after PyPI, with that version's changelog section as its notes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
RELEASE = ROOT / ".github" / "workflows" / "release.yml"


def _job() -> dict:
    workflow = yaml.safe_load(RELEASE.read_text())
    assert workflow["permissions"]["contents"] == "read"
    writers = [
        name for name, job in workflow["jobs"].items() if (job.get("permissions") or {}).get("contents") == "write"
    ]
    assert writers == ["github-release"]
    return workflow["jobs"]["github-release"]


def _runs(job: dict) -> str:
    return "\n".join(step.get("run", "") for step in job.get("steps", []))


def test_a_tag_gets_a_github_release_after_pypi() -> None:
    """v0.4.0 was tagged and published with no GitHub Release: release.yml had no job for one."""
    job = _job()
    assert job["needs"] == "publish-pypi"
    assert job["if"] == "!cancelled() && needs.publish-pypi.result == 'success'"
    assert job["permissions"] == {"contents": "write"}
    run = _runs(job)
    assert "CHANGELOG.md" in run
    assert "gh release create" in run and "gh release edit" in run
    assert "dist/*" in run
    checkout = next(step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@"))
    assert checkout["with"]["persist-credentials"] is False


def _release_notes(changelog: str, version: str) -> str:
    """The workflow's awk extraction of one version's section, run on *changelog*."""
    [step] = [s for s in _job()["steps"] if "awk" in s.get("run", "")]
    awk = next(line for line in step["run"].splitlines() if "awk" in line).strip().removesuffix("\\").strip()
    program = awk.split("'")[1]
    return subprocess.run(
        ["awk", "-v", f"head=## [{version}]", program], input=changelog, capture_output=True, text=True, check=True
    ).stdout


def test_release_notes_are_the_versions_changelog_section() -> None:
    changelog = "# Changelog\n\n## [Unreleased]\n\n## [1.2.0] - 2026-01-02\n\n- New thing\n\n## [1.1.0]\n\n- Old\n"
    assert _release_notes(changelog, "1.2.0").strip() == "- New thing"
    assert _release_notes(changelog, "9.9.9").strip() == ""  # no section: the job fails rather than publish nothing
    text = (ROOT / "CHANGELOG.md").read_text()
    assert "## [Unreleased]" in text
    for version in ("0.2.0", "0.3.0", "0.4.0", "0.4.1", "0.5.0"):
        notes = _release_notes(text, version)
        assert notes.strip()
        # A neighbouring version must not be swallowed: 0.4.0 is a prefix of neither 0.4.1 nor 0.5.0,
        # and the section ends at the next version's heading.
        assert "\n## [" not in "\n" + notes


def _git(repo: Path, *args: str) -> str:
    who = [
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.com",
        "-c",
        "tag.gpgsign=false",
        "-c",
        "commit.gpgsign=false",
    ]
    return subprocess.run(["git", *who, *args], cwd=repo, capture_output=True, text=True, check=True).stdout.strip()


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A checkout whose origin has v1.0.0 on main, v1.1.0 and v1.1.0-rc.1 on dev only, and v9.0.0 and
    v9.0.0-rc.1 on a branch nobody merged. v9.0.0 is annotated."""
    origin, work = tmp_path / "origin.git", tmp_path / "work"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare", "-b", "dev")
    _git(tmp_path, "clone", "-q", str(origin), str(work))
    _git(work, "checkout", "-q", "-b", "main")
    _git(work, "commit", "-q", "--allow-empty", "-m", "released")
    _git(work, "tag", "v1.0.0")
    _git(work, "checkout", "-q", "-b", "dev")
    _git(work, "commit", "-q", "--allow-empty", "-m", "on dev")
    _git(work, "tag", "v1.1.0-rc.1")
    _git(work, "tag", "v1.1.0")
    _git(work, "checkout", "-q", "-b", "unmerged")
    _git(work, "commit", "-q", "--allow-empty", "-m", "unreviewed")
    _git(work, "tag", "v9.0.0-rc.1")
    _git(work, "tag", "-a", "v9.0.0", "-m", "annotated")
    _git(work, "push", "-q", "origin", "main", "dev", "unmerged", "--tags")
    return work


def _run_step(script: str, repo: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """Run a step's script the way Actions does: bash, stopping at the first failure."""
    return subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=repo,
        env={"PATH": os.environ["PATH"], "HOME": str(repo.parent), **env},
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    ("tag", "publishes"),
    [("v1.0.0", True), ("v1.1.0-rc.1", True), ("v1.1.0", False), ("v9.0.0", False), ("v9.0.0-rc.1", False)],
)
def test_a_tag_must_be_on_the_release_branch(clone: Path, tag: str, publishes: bool) -> None:
    """A final must be on main, a pre-release on dev or main. The gate fails the build job before uv build."""
    job = yaml.safe_load(RELEASE.read_text())["jobs"]["build"]
    steps = job["steps"]
    [gate] = [i for i, step in enumerate(steps) if "merge-base" in step.get("run", "")]
    [build] = [i for i, step in enumerate(steps) if "uv build" in step.get("run", "")]
    assert gate < build
    assert not {"if", "continue-on-error", "shell"} & steps[gate].keys()
    assert "if" not in steps[build] and "continue-on-error" not in job
    sha = _git(clone, "rev-parse", f"{tag}^{{commit}}")
    done = _run_step(steps[gate]["run"], clone, GITHUB_REF_NAME=tag, GITHUB_SHA=sha)
    assert (done.returncode == 0) is publishes, done.stdout + done.stderr
    assert ("Nothing is published" in done.stdout) is not publishes


def _release_tag(repo: Path, **env: str) -> dict[str, str]:
    """What the release-tag job outputs for the event *env* describes."""
    steps = yaml.safe_load(RELEASE.read_text())["jobs"]["release-tag"]["steps"]
    [script] = [step["run"] for step in steps if step.get("id") == "tag"]
    output = repo.parent / "output"
    output.write_text("")
    done = _run_step(script, repo, GITHUB_OUTPUT=str(output), **env)
    assert done.returncode == 0, done.stderr
    return dict(line.split("=", 1) for line in output.read_text().splitlines())


def _dispatch(repo: Path) -> dict[str, str]:
    return _release_tag(repo, GITHUB_EVENT_NAME="repository_dispatch", CORTEX_VERSION="1.2.3")


def test_a_cortex_dispatch_only_rebuilds_a_release_that_is_on_main(clone: Path) -> None:
    """The newest tags are final but unmerged: the push path refuses them, so `latest` must not move to them."""
    assert _dispatch(clone) == {"tag": "v1.0.0", "sha": _git(clone, "rev-parse", "v1.0.0^{commit}"), "final": "true"}
    _git(clone, "push", "-q", "origin", "unmerged:main")
    commit = _git(clone, "rev-parse", "v9.0.0^{commit}")  # the commit, not the annotated tag's own id
    assert _dispatch(clone) == {"tag": "v9.0.0", "sha": commit, "final": "true"}


def test_a_cortex_dispatch_builds_nothing_when_no_release_is_on_main(clone: Path) -> None:
    _git(clone, "push", "-q", "origin", ":refs/tags/v1.0.0")
    assert _dispatch(clone) == {}


def test_the_dispatch_checkout_has_the_history_the_check_needs() -> None:
    steps = yaml.safe_load(RELEASE.read_text())["jobs"]["release-tag"]["steps"]
    [checkout] = [step for step in steps if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["fetch-depth"] == 0


def test_pypi_publish_skips_existing_files_on_rerun() -> None:
    """A re-run after PyPI already accepted the wheels must succeed so github-release still runs."""
    jobs = yaml.safe_load(RELEASE.read_text())["jobs"]
    for job_name in ("publish-testpypi", "publish-pypi"):
        [publish] = [
            step for step in jobs[job_name]["steps"] if step.get("uses", "").startswith("pypa/gh-action-pypi-publish@")
        ]
        assert (publish.get("with") or {}).get("skip-existing") is True, job_name


def _release(clone: Path, *tags: str) -> None:
    """Tag new commits on main, in this order, and push them."""
    _git(clone, "checkout", "-q", "main")
    for tag in tags:
        _git(clone, "commit", "-q", "--allow-empty", "-m", tag)
        _git(clone, "tag", tag)
    _git(clone, "push", "-q", "origin", "main", "--tags")


@pytest.mark.parametrize(
    ("tag", "final"),
    [("v1.10.0", "true"), ("v1.9.1", "false"), ("v1.0.0", "false"), ("v1.11.0-rc.1", "false"), ("v1.11.0rc1", "false")],
)
def test_only_the_newest_final_release_on_main_moves_latest(clone: Path, tag: str, final: str) -> None:
    """v1.9.1 is a hotfix tagged after v1.10.0. v9.0.0 is newer but on no release branch, so it holds nothing back."""
    _release(clone, "v1.10.0", "v1.9.1", "v1.11.0-rc.1", "v1.11.0rc1")
    sha = _git(clone, "rev-parse", f"{tag}^{{commit}}")
    out = _release_tag(clone, GITHUB_EVENT_NAME="push", GITHUB_REF_NAME=tag, GITHUB_SHA=sha)
    assert out == {"tag": tag, "sha": sha, "final": final}


def test_a_tag_pushed_before_main_still_moves_latest_on_a_rerun(clone: Path) -> None:
    """The build job refuses v1.1.0 until main has it. Re-running the failed jobs then keeps this first `final`."""
    sha = _git(clone, "rev-parse", "v1.1.0^{commit}")
    out = _release_tag(clone, GITHUB_EVENT_NAME="push", GITHUB_REF_NAME="v1.1.0", GITHUB_SHA=sha)
    assert out["final"] == "true"


def test_metadata_action_adds_no_latest_of_its_own() -> None:
    """By default type=semver adds `latest` for every final version, whatever release-tag decided."""
    steps = yaml.safe_load(RELEASE.read_text())["jobs"]["publish-image"]["steps"]
    [meta] = [step for step in steps if step.get("id") == "meta"]
    assert meta["with"].get("flavor", "").split() == ["latest=false"]


def _push_image(
    clone: Path, event: str, tag: str, published: tuple[str, ...] = (), missing: str = "manifest unknown"
) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """Run publish-image's push step for *tag*, whose release-tag job said it was the newest final: the
    finished step and the image tags it pushed. The registry holds an image for each *published* version,
    from the start or, as "1.2.0@1.0.0", once 1.0.0 is pushed. It answers *missing* for any other."""
    steps = yaml.safe_load(RELEASE.read_text())["jobs"]["publish-image"]["steps"]
    [build] = [i for i, step in enumerate(steps) if step.get("uses", "").startswith("docker/build-push-action@")]
    # The build itself must push nothing: it would skip the check.
    assert steps[build]["with"].get("load") is True and "push" not in steps[build]["with"]
    [push] = [i for i, step in enumerate(steps) if "docker push" in step.get("run", "")]
    assert push > build
    stubs, log = clone.parent / "bin", clone.parent / "pushed"
    stubs.mkdir()
    log.write_text("")
    docker = stubs / "docker"
    known = ""
    for version, _, after in (entry.partition("@") for entry in published):
        ready = f'grep -qx "{after}" "{log}"' if after else "true"
        known += f'[ "$3" = ghcr.io/o/argus-herald:{version} ] && {ready} && exit 0\n'
    docker.write_text(
        f'#!/bin/sh\nif [ "$1" = push ]; then echo "${{2##*:}}" >> "{log}"; exit 0; fi\n'
        f'{known}echo "{missing}" >&2\nexit 1\n'
    )
    docker.chmod(0o755)
    version = tag.removeprefix("v")
    tags = "\n".join(f"ghcr.io/o/argus-herald:{t}" for t in (version, version.rpartition(".")[0], "latest"))
    path = f"{stubs}:{os.environ['PATH']}"
    done = _run_step(steps[push]["run"], clone, PATH=path, GITHUB_EVENT_NAME=event, TAG=tag, TAGS=tags)
    return done, log.read_text().split()


def _pushed(clone: Path, event: str, tag: str, published: tuple[str, ...] = ()) -> list[str]:
    done, pushed = _push_image(clone, event, tag, published)
    assert done.returncode == 0, done.stderr
    return pushed


@pytest.mark.parametrize(
    ("released_meanwhile", "pushed"),
    [
        ((), ["1.0.0", "1.0", "latest"]),
        (("v1.0.1",), ["1.0.0"]),
        (("v1.2.0",), ["1.0.0", "1.0"]),
        (("v1.2.0-rc.1",), ["1.0.0", "1.0", "latest"]),
    ],
)
def test_a_release_tagged_during_the_build_keeps_the_moving_tags(
    clone: Path, released_meanwhile: tuple[str, ...], pushed: list[str]
) -> None:
    _release(clone, *released_meanwhile)
    assert _pushed(clone, "push", "v1.0.0") == pushed


@pytest.mark.parametrize(
    ("published", "pushed"),
    [(("1.2.0",), []), (("1.2.0@1.0.0",), ["1.0.0"]), ((), ["1.0.0", "1.0", "latest"])],
)
def test_a_dispatch_never_pushes_over_a_release_published_during_its_build(
    clone: Path, published: tuple[str, ...], pushed: list[str]
) -> None:
    """While v1.2.0 has no image yet, the rebuild goes ahead: v1.2.0's own run moves `latest` after it."""
    _release(clone, "v1.2.0")
    assert _pushed(clone, "repository_dispatch", "v1.0.0", published) == pushed


def test_a_dispatch_pushes_nothing_when_the_registry_lookup_fails(clone: Path) -> None:
    """An outage is not "v1.2.0 has no image": taking it for one would move `latest` back."""
    _release(clone, "v1.2.0")
    done, pushed = _push_image(clone, "repository_dispatch", "v1.0.0", missing="503 Service Unavailable")
    assert done.returncode == 1 and "503 Service Unavailable" in done.stdout
    assert pushed == []
