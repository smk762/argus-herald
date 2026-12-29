"""Verify tests/bombadil/run.sh uses safe SERVE_ARGS expansion for bash < 4.4.

On bash < 4.4, expanding an empty array as "${SERVE_ARGS[@]}" with set -u
raises "unbound variable". The safe form is "${SERVE_ARGS[@]+"${SERVE_ARGS[@]}"}"
or a conditional approach.
"""

from pathlib import Path

SAFE_FORM = '${SERVE_ARGS[@]+"${SERVE_ARGS[@]}"}'


def _bare_expansions(script: str) -> list[str]:
    """Lines of code (not comments) that expand SERVE_ARGS outside the safe form."""
    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    return [line for line in code if "${SERVE_ARGS[@]" in line.replace(SAFE_FORM, "")]


def test_a_bare_expansion_is_found_beside_the_safe_form():
    safe = f'serve "{SAFE_FORM}"'
    bare = 'serve "${SERVE_ARGS[@]}"'
    assert _bare_expansions(f"{safe}\n# {bare}") == []
    assert _bare_expansions(f"{safe}\n{bare}\n{safe} {bare}") == [bare, f"{safe} {bare}"]


def test_serve_args_expansion_is_safe():
    """The run.sh script must not use bare "${SERVE_ARGS[@]}" which aborts
    under set -u when the array is empty on bash < 4.4."""
    run_sh = Path(__file__).parent / "bombadil" / "run.sh"
    content = run_sh.read_text()

    code = "\n".join(line for line in content.splitlines() if not line.lstrip().startswith("#"))
    assert SAFE_FORM in code, f'Expected the safe default-expansion form "{SAFE_FORM}" in run.sh but found none.'
    assert _bare_expansions(content) == []
