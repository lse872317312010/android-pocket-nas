"""Read published metadata from a configured rclone view under one deadline."""

import math
import re
import subprocess
import time

from drive_names import decode_record


def validate_attempt(attempt):
    if not isinstance(attempt, str) or not re.fullmatch(r"[0-9a-f]{32}", attempt):
        raise ValueError("Expected a 32-character lowercase hex upload attempt ID")


def file_size(info, name):
    if (not isinstance(info, dict) or info.get("IsDir") is not False or
            info.get("Name") != name or type(info.get("Size")) is not int or info["Size"] < 0):
        raise ValueError("Expected a single published file with a known size")
    return info["Size"]


class DriveReader:
    def __init__(self, remote_root, config, timeout):
        if not remote_root or not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("Provide an rclone root and a finite, positive timeout")
        self.base = remote_root if remote_root.endswith((":", "/")) else remote_root + "/"
        self.command = ["rclone", "--retries", "1", "--low-level-retries", "1"]
        if config is not None:
            self.command += ["--config", str(config)]
        self.deadline = time.monotonic() + timeout

    def _run(self, action, *args, stdout=subprocess.PIPE):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Drive read timed out")
        try:
            result = subprocess.run([*self.command, action, *args], stdout=stdout,
                                    stderr=subprocess.PIPE, timeout=remaining, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            raise TimeoutError("Drive read timed out") from None
        if result.returncode:
            raise RuntimeError(f"rclone {action} failed (exit {result.returncode})")
        return result.stdout

    def sizes(self, folder):
        result = self._run("lsjson", "--files-only", "--no-modtime", "--no-mimetype",
                           "--", self.base + folder)
        rows = decode_record(result)
        if not isinstance(rows, list):
            raise ValueError("Expected a directory listing")
        files = {}
        for row in rows:
            name = row.get("Name") if isinstance(row, dict) else None
            if not name or not isinstance(name, str) or row.get("Path") != name or name in files:
                raise ValueError("Ambiguous directory listing")
            files[name] = file_size(row, name)
        return files

    def stat(self, folder, name):
        # rclone cat also accepts directory trees.
        raw = self._run("lsjson", "--stat", "--", f"{self.base}{folder}/{name}")
        return file_size(decode_record(raw), name)

    def receipt(self, attempt, *, listed_size=None):
        validate_attempt(attempt)
        name = attempt + ".json"
        size = self.stat("receipts", name) if listed_size is None else listed_size
        if size > 8192:
            raise ValueError("Oversized receipt")
        raw = self._run("cat", "--head", "8193", "--", f"{self.base}receipts/{name}")
        if len(raw) != size:
            raise ValueError("Receipt length changed during download")
        return decode_record(raw)

    def copy_file(self, name, output, size):
        # One extra byte exposes growth, including an empty file becoming nonempty.
        # Hand the private file descriptor to rclone without buffering the payload.
        self._run("cat", "--head", str(size + 1), "--", f"{self.base}files/{name}", stdout=output)

    def verify_file(self, name, size, expected):
        # Hash freshly downloaded bytes. Require the exact single-file output,
        # including both spaces and the unmodified basename.
        if self.stat("files", name) != size:
            raise ValueError("Published length does not match source")
        raw = self._run("hashsum", "SHA-256", "--download", "--max-depth", "1",
                        "--", f"{self.base}files/{name}")
        if raw != f"{expected}  {name}\n".encode("utf-8"):
            raise ValueError("Published SHA-256 or filename does not match source")
        if self.stat("files", name) != size:
            raise ValueError("Published length changed during verification")
