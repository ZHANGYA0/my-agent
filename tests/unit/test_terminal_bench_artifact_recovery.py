import hashlib
import json

import pytest

from scripts.recover_terminal_bench_artifact import TextEdits, UnsupportedEdit, recover


def row(i, command, output=""):
    return i, json.dumps({"command": command}), json.dumps({"stdout": output})


def test_literal_recovery_and_original_hash():
    data = b"new\n"
    rows = [
        row(1, "cat > /app/a.py <<'EOF'\nold\nEOF\n"),
        row(
            2,
            "python3 - <<'EOF'\np='/app/a.py'\ns=open(p).read()\n"
            "s=s.replace('old','new')\nopen(p,'w').write(s)\nEOF\n",
        ),
        row(3, "md5sum /app/a.py", hashlib.md5(data).hexdigest() + "  /app/a.py\n"),
    ]
    recovered, provenance = recover(rows, "/app/a.py")
    assert recovered == data
    assert provenance["edit_rpc_ids"] == [1, 2]


def test_never_execute_captured_python(tmp_path):
    target = tmp_path / "must-not-exist"
    source = f"import os\nos.system({'touch ' + str(target)!r})\nopen('/app/a','w').write('x')"
    with pytest.raises(UnsupportedEdit):
        TextEdits("/app/a", "old").apply(source)
    assert not target.exists()


def test_hash_mismatch_fails_closed():
    rows = [
        row(1, "cat > /app/a <<'EOF'\nx\nEOF\n"),
        row(2, "md5sum /app/a", "0" * 32 + "  /app/a\n"),
    ]
    with pytest.raises(UnsupportedEdit, match="checksum"):
        recover(rows, "/app/a")


def test_missing_checksum_fails_closed():
    with pytest.raises(UnsupportedEdit, match="checksum"):
        recover([row(1, "cat > /app/a <<'EOF'\nx\nEOF\n")], "/app/a")


def test_assertion_and_chained_read():
    script = (
        "p='/app/a'\ns=open(p).read().replace('old','new')\n"
        "needle='new'\nassert needle in s\nopen(p,'w').write(s)\n"
    )
    assert TextEdits("/app/a", "old").apply(script) == "new"


def test_debug_write_does_not_replace_target():
    digest = hashlib.md5(b"old\n").hexdigest()
    rows = [
        row(1, "cat > /app/a <<'EOF'\nold\nEOF\n"),
        row(
            2,
            "python3 - <<'EOF'\ns=open('/app/a').read()\n"
            "s=s.replace('old','debug')\nopen('/tmp/debug','w').write(s)\nEOF\n",
        ),
        row(3, "md5sum /app/a", digest + "  /app/a\n"),
    ]
    assert recover(rows, "/app/a")[0] == b"old\n"


def test_checksum_before_final_mutation_rejected():
    digest = hashlib.md5(b"old\n").hexdigest()
    rows = [
        row(1, "cat > /app/a <<'EOF'\nold\nEOF\n"),
        row(2, "md5sum /app/a", digest + "  /app/a\n"),
        row(3, "cat > /app/a <<'EOF'\nnew\nEOF\n"),
    ]
    with pytest.raises(UnsupportedEdit, match="Mutation"):
        recover(rows, "/app/a")
