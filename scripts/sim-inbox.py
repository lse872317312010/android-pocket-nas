"""Check worker restarts at staging, publication, and receipt boundaries."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest.mock import patch

from drive_upload import upload

WORKER = Path(__file__).with_name("drive_inbox.py")


def scan(root):
    return subprocess.run([sys.executable, WORKER, root, "--once"], check=False)


def check_unpublishable_names(root):
    data = b"synthetic upload"
    digest = hashlib.sha256(data).hexdigest()
    # The second name is representable as POSIX bytes but not in a UTF-8 receipt.
    for i, (name, reason) in enumerate([
        (".drive-commit-reserved", "invalid destination filename"),
        ("bad-\udcff.bin", "destination filename must be valid UTF-8"),
    ]):
        source = root / name
        source.write_bytes(data)
        with patch("drive_upload.subprocess.run") as transfer:
            try:
                upload(source, "home:drive", None, 10)
            except ValueError as error:
                assert str(error) == reason
            else:
                raise AssertionError("unpublishable name passed upload preflight")
            transfer.assert_not_called()
        assert source.read_bytes() == data

        # A different client can bypass preflight. Reject before linking any file.
        job = root / "incoming" / f"{i:032x}"
        job.mkdir()
        (job / "payload").write_bytes(data)
        (job / "request.json").write_text(json.dumps({"name": name, "sha256": digest}))
        assert scan(root).returncode == 1
        receipt = root / "receipts" / (job.name + ".json")
        assert json.loads(receipt.read_bytes()) == {"error": reason}
        assert not job.exists() and not any((root / "files").iterdir())
        assert scan(root).returncode == 0

        reply = subprocess.CompletedProcess([], 0, stdout=receipt.read_bytes())
        with patch("drive_upload.subprocess.run", return_value=reply) as lookup:
            try:
                upload(source, "home:drive", None, 10, check_attempt=job.name)
            except RuntimeError as error:
                assert reason in str(error)
            else:
                raise AssertionError("a rejection receipt was accepted")
            lookup.assert_called_once()
            assert "cat" in lookup.call_args.args[0]
    print("PASS: invalid names rejected before transfer and before publication")


def check_ambiguous_requests(root):
    data = b"synthetic duplicate keys"
    digest = hashlib.sha256(data).hexdigest()
    record = json.dumps({"name": "chosen.bin", "sha256": digest})
    # After unescaping, both keys are "name". Last-key-wins would publish.
    raw = (r'{"na\u006de":"other.bin",' + record[1:]).encode()
    job = root / "incoming" / ("c" * 32)
    job.mkdir()
    (job / "payload").write_bytes(data)
    (job / "request.json").write_bytes(raw)
    assert scan(root).returncode == 1, "worker accepted conflicting destination names"
    receipt = root / "receipts" / (job.name + ".json")
    assert "duplicate" in json.loads(receipt.read_bytes())["error"]
    assert not job.exists() and not any((root / "files").iterdir())

    # A malformed pre-existing receipt cannot authorize staging cleanup.
    job = root / "incoming" / ("d" * 32)
    job.mkdir()
    (job / "payload").write_bytes(data)
    (job / "request.json").write_text(record)
    receipt = root / "receipts" / (job.name + ".json")
    receipt.write_bytes(raw)
    assert scan(root).returncode == 1
    assert receipt.read_bytes() == raw and (job / "payload").read_bytes() == data
    assert (job / "request.json").read_text() == record
    assert not any((root / "files").iterdir())
    print("PASS: ambiguous requests cannot publish or confirm cleanup")


def simulate(root):
    assert scan(root).returncode == 0
    check_unpublishable_names(root)
    with tempfile.TemporaryDirectory() as isolated:
        assert scan(Path(isolated)).returncode == 0
        check_ambiguous_requests(Path(isolated))
    name = "game.zip"
    data = b"new contents"
    digest = hashlib.sha256(data).hexdigest()
    original = root / "files" / name
    original.write_bytes(b"original")
    expected = root / "files" / "game (2).zip"
    job = root / "incoming" / ("a" * 32)
    receipt = root / "receipts" / (job.name + ".json")
    job.mkdir()
    (job / "payload").write_bytes(data)
    record = json.dumps({"name": name, "sha256": digest})
    (job / "request.tmp").write_text(record)
    assert scan(root).returncode == 0 and not receipt.exists() and not expected.exists()
    (job / "request.tmp").rename(job / "request.json")

    # Reconstruct the durable state after publication but before receipt creation.
    expected.write_bytes(data)
    assert scan(root).returncode == 0
    assert json.loads(receipt.read_bytes()) == {"name": expected.name, "sha256": digest}
    assert not job.exists()
    # Reconstruct receipt written, staging cleanup pending.
    job.mkdir()
    (job / "payload").write_bytes(data)
    (job / "request.json").write_text(record)
    assert scan(root).returncode == 0 and not job.exists()
    assert set(original.parent.iterdir()) == {original, expected}

    bad = root / "incoming" / ("b" * 32)
    bad.mkdir()
    (bad / "payload").write_bytes(b"truncated")
    (bad / "request.json").write_text(record)
    assert scan(root).returncode == 1
    error = root / "receipts" / (bad.name + ".json")
    rejected = error.read_bytes()
    assert "SHA-256 mismatch" in json.loads(rejected)["error"]
    assert not bad.exists()
    assert scan(root).returncode == 0

    # Replay durable rejection states from an older worker or interrupted cleanup.
    for entries in (("payload", "request.json"), ("request.json",), ()):
        bad.mkdir()
        for entry in entries:
            (bad / entry).write_bytes(b"invalid")
        assert scan(root).returncode == 0
        assert not bad.exists() and error.read_bytes() == rejected

    # A payload alone may still be in flight. Never claim or discard it here.
    bad.mkdir()
    (bad / "payload").write_bytes(b"unfinished")
    assert scan(root).returncode == 0
    assert (bad / "payload").read_bytes() == b"unfinished"
    assert error.read_bytes() == rejected
    assert original.read_bytes() == b"original" and expected.read_bytes() == data
    assert set(original.parent.iterdir()) == {original, expected}
    print("PASS: readiness marker, publication replay, cleanup replay, rejection receipt")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        simulate(Path(temp))
