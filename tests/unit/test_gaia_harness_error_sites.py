from pathlib import Path

from scripts.run_gaia_eval import PROJECT_ROOT, safe_harness_error_sites


def test_error_sites_do_not_expose_exception_or_locals() -> None:
    marker = "PRIVATE_CREDENTIAL_MARKER_DO_NOT_LOG"
    filename = str(PROJECT_ROOT / "scripts" / "controlled_error.py")
    try:
        exec(compile("raise MemoryError(marker)", filename, "exec"), {"marker": marker})
    except MemoryError as error:
        sites = safe_harness_error_sites(error)
    assert sites == [{"file": "scripts/controlled_error.py", "line": 1}]
    assert marker not in str(sites)
    assert str(Path.home()) not in str(sites)


def test_untrusted_external_trace_path_is_not_recorded() -> None:
    try:
        exec(compile("raise ValueError('private')", "untrusted-user-input.py", "exec"))
    except ValueError as error:
        assert safe_harness_error_sites(error) == []
