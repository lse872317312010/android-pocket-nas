#!/usr/bin/env python3
"""Retrieve one published file by upload attempt into a trusted POSIX directory."""

import argparse
from pathlib import Path
import sys
import tempfile

from drive_commit import publish
from drive_names import validate_record
from drive_reader import DriveReader, validate_attempt


def download(remote_root, attempt, destination, *, config=None, timeout=300, replace=False):
    validate_attempt(attempt)
    reader = DriveReader(remote_root, config, timeout)
    if destination.is_symlink() or not destination.is_dir():
        raise ValueError("Choose an existing local directory, not a symbolic link")
    destination = destination.resolve(strict=True)
    name, expected = validate_record(reader.receipt(attempt))
    size = reader.stat("files", name)
    # Always transfer to a fresh path. An old copy may have the same size and
    # mtime as the desired bytes. Only publish() may select the final name.
    with tempfile.TemporaryDirectory(dir=destination, prefix=".drive-commit-") as work:
        staged = Path(work) / "payload"
        reader.copy_file(name, staged)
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
