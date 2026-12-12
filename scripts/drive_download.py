#!/usr/bin/env python3
"""Retrieve one published file by upload attempt into a trusted POSIX directory."""

import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from drive_commit import publish
from drive_names import decode_record, validate_record


def download(remote_root, attempt, destination, *, config=None, timeout=300, replace=False):
    if not re.fullmatch(r"[0-9a-f]{32}", attempt):
        raise ValueError("Expected a 32-character lowercase hex upload attempt ID")
    if not remote_root or not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("Provide an rclone root and a finite, positive timeout")
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("Choose an existing local directory, not a symbolic link")
    destination = destination.resolve(strict=True)
    base = remote_root if remote_root.endswith((":", "/")) else remote_root + "/"
    command = ["rclone", "--retries", "1", "--low-level-retries", "1"]
    if config is not None:
        command += ["--config", str(config)]
    deadline = time.monotonic() + timeout

    def remote(action, *args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Download timed out")
        try:
            result = subprocess.run([*command, action, *args], capture_output=True,
                                    timeout=remaining, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TimeoutError("Download timed out") from None
        if result.returncode:
            raise RuntimeError(f"rclone {action} failed (exit {result.returncode})")
        return result.stdout

    def file_size(folder, name):
        # copyto also accepts directory trees. Only a single file is in scope.
        info = json.loads(remote("lsjson", "--stat", "--", f"{base}{folder}/{name}"))
        if (not isinstance(info, dict) or info.get("IsDir") is not False or
                info.get("Name") != name or type(info.get("Size")) is not int or info["Size"] < 0):
            raise ValueError("Expected a single published file with a known size")
        return info["Size"]

    receipt = attempt + ".json"
    size = file_size("receipts", receipt)
    if size > 8192:
        raise ValueError("Oversized receipt")
    raw = remote("cat", "--head", "8193", "--", f"{base}receipts/{receipt}")
    if len(raw) != size:
        raise ValueError("Receipt length changed during download")
    name, expected = validate_record(decode_record(raw))
    size = file_size("files", name)
    # Always transfer to a fresh path. An old copy may have the same size and
    # mtime as the desired bytes. Only publish() may select the final name.
    with tempfile.TemporaryDirectory(dir=destination, prefix=".drive-commit-") as work:
        staged = Path(work) / "payload"
        remote("copyto", "--", f"{base}files/{name}", str(staged))
        if staged.stat().st_size != size:
            raise ValueError("File length changed during download")
        return publish(staged, destination / name, expected, replace=replace)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("remote_root", help="rclone root with read-only files/ and receipts/")
    parser.add_argument("attempt", help="upload attempt ID from drive_upload.py")
    parser.add_argument("destination", type=Path, help="existing trusted local directory")
    parser.add_argument("--config", type=Path, help="private rclone configuration")
    parser.add_argument("--timeout", type=float, default=300, help="total seconds for remote reads")
    parser.add_argument("--replace", action="store_true",
                        help="replace the canonical local copy only after verification")
    args = parser.parse_args()
    try:
        path = download(args.remote_root, args.attempt, args.destination, config=args.config,
                        timeout=args.timeout, replace=args.replace)
    except (OSError, ValueError, RuntimeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
