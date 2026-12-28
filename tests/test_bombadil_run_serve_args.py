"""Verify tests/bombadil/run.sh uses safe SERVE_ARGS expansion for bash < 4.4.

On bash < 4.4, expanding an empty array as "${SERVE_ARGS[@]}" with set -u
raises "unbound variable". The safe form is "${SERVE_ARGS[@]+"${SERVE_ARGS[@]}"}"
or a conditional approach.
"""

from pathlib import Path


def test_serve_args_expansion_is_safe():
    """The run.sh script must not use bare "${SERVE_ARGS[@]}" which aborts
    under set -u when the array is empty on bash < 4.4."""
    run_sh = Path(__file__).parent / "bombadil" / "run.sh"
    content = run_sh.read_text()

    # The safe default-expansion form should be present
    safe_form = '${SERVE_ARGS[@]+"${SERVE_ARGS[@]}"}'
    assert safe_form in content, f'Expected the safe default-expansion form "{safe_form}" in run.sh but found none.'
