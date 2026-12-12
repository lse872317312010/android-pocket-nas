#!/usr/bin/env python3
"""Exercise the drive_commit.py CLI with disposable, synthetic files only."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier

CLI = Path(__file__).with_name("drive_commit.py").resolve()


def verify(condition, detail):
    if not condition:
        raise AssertionError(detail)


def publish(stage, target, expected, *, replace=False, error=None):
    command = [sys.executable, CLI, stage, target, hashlib.sha256(expected).hexdigest()]
    if replace:
        command.append("--replace")
    result = subprocess.run(command, text=True, capture_output=True, timeout=30,
                            env={**os.environ, "LC_ALL": "C"})
    if error:
        verify(result.returncode != 0 and error in result.stderr, str(result))
        return None
    verify(result.returncode == 0, str(result))
    published = Path(result.stdout.rstrip("\n"))
    verify(published.parent == target.parent, f"Unexpected publication path: {published}")
    verify(published.read_bytes() == expected, f"Publication mismatch: {published}")
    return published


def stages_with_timestamps(directory):
    # Same-sized distinct revisions with equal mtimes; one identical-content
    # duplicate at a different timestamp. All three must be decided by bytes.
    revisions = [b"A" * 65536, b"B" * 65536, b"A" * 65536]
    stages = []
    for i, payload in enumerate(revisions):
        path = directory / f"stage-{i}"
        path.write_bytes(payload)
        stamp = 1700000000 + (i == 2)
        os.utime(path, (stamp, stamp))
        stages.append(path)
    return stages, revisions


def simulate(root):
    uploads, published = root / "uploads", root / "drive"
    uploads.mkdir()
    published.mkdir()
    files, payloads = stages_with_timestamps(uploads)
    target = published / "archive.zip"
    numbered = published / "archive (2).zip"
    participants = [0, 2, 1, 0, 1, 2]
    gate = Barrier(len(participants))

    def compete(i):
        gate.wait(timeout=15)
        return publish(files[i], target, payloads[i])

    with ThreadPoolExecutor(max_workers=len(participants)) as pool:
        results = list(pool.map(compete, participants))
    verify(set(results) == {target, numbered}, "Expected canonical and one numbered path")
    verify(set(published.iterdir()) == set(results), "Leaked or duplicated publication")
    for i, actual in zip(participants, results):
        verify(actual.read_bytes() == payloads[i], "Concurrent publication lost content")
        verify(publish(files[i], target, payloads[i]) == actual, "Retry changed result")
        verify(files[i].read_bytes() == payloads[i], "Publication changed staged input")
    print("PASS six concurrent CLI uploads, distinct mtimes, equal-size revisions, idempotent retries")

    before = {path: path.read_bytes() for path in published.iterdir()}
    other = b"C" * len(payloads[0])
    pending = uploads / "replacement"
    for broken in (other[:-10], b"D" * len(other)):
        pending.write_bytes(broken)
        publish(pending, target, other, replace=True, error="SHA-256 mismatch")
        verify({p: p.read_bytes() for p in published.iterdir()} == before,
               "Corrupt or truncated replacement changed the destination directory")
        verify(pending.read_bytes() == broken, "Failed verification changed staging")
    pending.write_bytes(other)
    for _ in range(2):
        verify(publish(pending, target, other, replace=True) == target, "Unexpected replacement")
    verify(numbered.read_bytes() == before[numbered], "Replacement changed numbered copy")
    verify(set(published.iterdir()) == set(before), "Retry left extra files")
    print("PASS corrupt and truncated replacements, verified retry and canonical-only replacement")


def check_long_names(root):
    # At 251 bytes a one-digit marker fits. The transition to (10) needs a short name.
    dest = root / "long-names"
    dest.mkdir()
    target = dest / ("a" * 247 + ".zip")
    target.write_bytes(b"original")
    for n in range(2, 10):
        target.with_name(f"{target.stem} ({n}).zip").write_bytes(bytes([n]))
    stage = root / "long-stage"
    stage.write_bytes(b"revision")
    chosen = publish(stage, target, b"revision")
    verify(chosen.name.endswith(" (10).zip"), "Incorrect marker at digit rollover")
    verify(publish(stage, target, b"revision") == chosen, "Rollover retry changed result")

    # The suffix alone can exceed the short-name budget.
    for prefix in ("a", "b"):
        target = dest / (prefix + "." + "s" * 253)
        target.write_bytes(b"original")
        short = publish(stage, target, b"revision")
        verify(short.name.endswith(" (2)"), "Oversized suffix was not omitted")
        verify(publish(stage, target, b"revision") == short, "Long-suffix retry changed result")
        verify(target.read_bytes() == b"original", "Long-suffix original changed")
        if prefix == "a":
            first = short
        else:
            verify(first != short, "Distinct requested names shared a short name")
    print("PASS: collision digit rollover, oversized suffix and name isolation")


def interrupted_downloads(root):
    from drive_commit import publish_download

    directory = root / "receive"
    directory.mkdir()
    target = directory / "keep.bin"
    target.write_bytes(b"keep")
    digest = hashlib.sha256(b"new").hexdigest()

    def interrupt(output):
        output.write(b"ne")
        raise TimeoutError("synthetic transfer interruption")

    cases = [(interrupt, TimeoutError, "interruption"),
             (lambda out: out.write(b"ne"), ValueError, "length"),
             (lambda out: out.write(b"new!"), ValueError, "length"),
             (lambda out: out.write(b"old"), ValueError, "SHA-256")]
    for receive, error, marker in cases:
        try:
            publish_download(target, digest, 3, receive, replace=True)
        except error as exc:
            verify(marker in str(exc), f"Unexpected download failure: {exc}")
        else:
            raise AssertionError("Invalid download was published")
        verify(list(directory.iterdir()) == [target] and target.read_bytes() == b"keep",
               "Interrupted download changed the target or leaked temporary data")
    print("PASS: interrupted, short, growing and corrupt downloads preserve existing bytes")


def single_copy_download(source_root, destination, capacity):
    """Use real rclone with a local export and an isolated, capacity-limited target."""
    view = source_root / "download-view"
    (view / "files").mkdir(parents=True)
    (view / "receipts").mkdir()
    target = destination / "movie.bin"
    original = b"retain this older copy"
    target.write_bytes(original)

    def fetch(attempt, data, success):
        (view / "files" / target.name).write_bytes(data)
        receipt = {"name": target.name, "sha256": hashlib.sha256(data).hexdigest()}
        (view / "receipts" / (attempt + ".json")).write_text(json.dumps(receipt))
        result = subprocess.run(
            [sys.executable, CLI.with_name("drive_download.py"), view, attempt, destination,
             "--replace", "--timeout", "25"], capture_output=True, text=True, timeout=35)
        verify(not list(destination.glob(".drive-commit-*")), "Download leaked a temporary file")
        if success:
            verify(result.returncode == 0, f"One payload fits but download failed: {result.stderr}")
            verify(result.stdout.strip() == str(target) and target.read_bytes() == data,
                   "Downloaded path or content changed")
        else:
            verify(result.returncode != 0 and not result.stdout, "A full volume reported success")
            verify(target.read_bytes() == original, "Full volume damaged the original")

    fetch("1" * 32, b"!" * (capacity + 65536), False)
    payload = bytes(range(256)) * (capacity * 3 // 4 // 256)
    stats = os.statvfs(destination)
    available = stats.f_bavail * stats.f_frsize
    verify(len(payload) < available < 2 * len(payload), "Expected room for one copy, not two")
    fetch("2" * 32, payload, True)
    print(f"PASS: verified download of {len(payload)} bytes with {available} free after ENOSPC")

    # The original now fits on this volume, a second copy cannot.
    stats = os.statvfs(destination)
    remaining = stats.f_bavail * stats.f_frsize
    verify(remaining < len(payload), "Expected less than a full copy free")
    before = set(destination.iterdir())
    check = subprocess.run(
        [sys.executable, CLI.with_name("drive_verify.py"), target.resolve(), view.resolve(),
         "2" * 32, "--timeout", "25"], cwd=destination, env=dict(os.environ, TMPDIR=str(destination)),
        capture_output=True, text=True, timeout=35)
    verify(check.returncode == 0, check.stderr)
    record = json.loads(check.stdout)
    verify(record["contents_verified"] is True and record["size_bytes"] == len(payload)
           and record["sha256"] == hashlib.sha256(payload).hexdigest(), "Incorrect byte check")
    verify(before == set(destination.iterdir()) and target.read_bytes() == payload,
           "Readback changed the original or its directory")
    print(f"PASS: verified {len(payload)} bytes with {remaining} free and original retained")

    # A caller can rename a different file over the original while the remote
    # read is in progress. Even identical replacement bytes are a new inode.
    from unittest.mock import patch
    import drive_verify

    check_bytes = drive_verify.DriveReader.verify_file

    def swap_after_read(reader, name, size, expected):
        check_bytes(reader, name, size, expected)
        replacement = source_root / "new-source"
        replacement.write_bytes(payload)
        replacement.replace(source)

    source = source_root / target.name
    source.write_bytes(payload)
    with patch.object(drive_verify.DriveReader, "verify_file", swap_after_read):
        try:
            drive_verify.verify(source, str(view), "2" * 32)
        except ValueError as error:
            verify("Local source changed" in str(error), str(error))
        else:
            raise AssertionError("Replaced original was accepted")
    print("PASS: replacement of local original during remote verification rejected")


def simulate_full(source_root, volume):
    # Do not fill a shared filesystem. The caller supplies a dedicated, small mount.
    verify(volume.is_mount() and not any(volume.iterdir()), "Expected an empty dedicated mount")
    stats = os.statvfs(volume)
    verify(0 < stats.f_blocks * stats.f_frsize <= 8 * 1024 * 1024,
           "Expected a private mount of at most 8 MiB")
    with tempfile.TemporaryDirectory(dir=volume) as drive:
        target = Path(drive) / "archive.zip"
        original = b"previously committed bytes"
        target.write_bytes(original)
        incoming = b"X" * (stats.f_blocks * stats.f_frsize + 65536)
        stage = source_root / "large"
        stage.write_bytes(incoming)
        publish(stage, target, incoming, replace=True, error="[Errno 28]")
        verify(target.read_bytes() == original, "ENOSPC damaged original")
        verify(set(Path(drive).iterdir()) == {target}, "ENOSPC leaked publication files")
        verify(stage.read_bytes() == incoming, "ENOSPC damaged staging")
        small = b"verified smaller replacement"
        stage.write_bytes(small)
        publish(stage, target, small, replace=True)
        single_copy_download(source_root, Path(drive), stats.f_blocks * stats.f_frsize)
    print("PASS real ENOSPC on private volume, original preservation, staging cleanup and retry")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-volume", type=Path, help="empty private mount of at most 8 MiB")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="pocket-nas-faults-") as directory:
        root = Path(directory)
        simulate(root)
        check_long_names(root)
        interrupted_downloads(root)
        if args.full_volume:
            simulate_full(root, args.full_volume.resolve())
        else:
            print("SKIP real ENOSPC (no --full-volume supplied)")
