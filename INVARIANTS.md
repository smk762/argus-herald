# INVARIANTS.md — argus-herald

What must never happen in argus-herald, and the check that fails when it does: a failing test names its row.
[CLAUDE.md](CLAUDE.md) keeps only what no check catches. A rule about code shape (a banned import or API) can go in
argus-ci's suite-rules catalogue instead of a test here.

| Never | Enforced by |
|---|---|
| A draft is published without a person's approval | `tests/test_workflow.py::test_publish_requires_approval_and_patreon_is_a_handoff` |
| Approve or publish while the private deny-list is missing | `tests/test_privacy.py::test_fails_closed_without_the_denylist`, `tests/test_ui.py::test_missing_denylist_disables_approve_and_publish` |
| Tests read the real deny-list | `tests/conftest.py` (`private_denylist`) |
| The review UI renders a non-http(s) link as an `href` | `tests/test_ui.py::test_a_link_that_is_not_http_is_never_rendered_as_an_href` |
| Charts link a URL that is not `https://` | `tests/test_charts.py` |
| A digest and a headline with different `drafting.models` ask the same model | `tests/test_drafting.py::test_each_task_asks_its_own_model` |
| A `v*` tag publishes from a commit that is not on the release branch | `tests/test_release_workflow.py::test_a_tag_must_be_on_the_release_branch` |
| `main` is ahead of `dev`, or a PR into `main` comes from anywhere but `dev` | CI `branch-rules` |
