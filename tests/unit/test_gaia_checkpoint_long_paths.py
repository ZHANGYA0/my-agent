import os
from pathlib import Path

import pytest

from scripts.continue_gaia_checkpoint import checkpoint_filesystem_path, copy_checkpoint_workspace


@pytest.mark.skipif(os.name != "nt", reason="Windows MAX_PATH regression")
def test_checkpoint_copy_preserves_long_browser_paths(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "target-longer-than-source"
    relative = Path(".my-agent/browser") / ("a" * 36) / "Default/blob_storage"
    relative = relative / ("b" * 36) / ("nested-" * 10) / "evidence.txt"
    original = Path(checkpoint_filesystem_path(source / relative))
    original.parent.mkdir(parents=True)
    original.write_bytes(b"original long-path evidence")
    assert len(str(target / relative)) > 260
    copy_checkpoint_workspace(source, target)
    copied = Path(checkpoint_filesystem_path(target / relative))
    assert copied.read_bytes() == original.read_bytes() == b"original long-path evidence"


def test_checkpoint_copy_does_not_merge_or_overwrite(tmp_path: Path) -> None:
    source, target = tmp_path / "source", tmp_path / "existing"
    source.mkdir()
    target.mkdir()
    (source / "same.txt").write_bytes(b"source")
    (target / "same.txt").write_bytes(b"user-owned")
    with pytest.raises(FileExistsError):
        copy_checkpoint_workspace(source, target)
    assert (target / "same.txt").read_bytes() == b"user-owned"
