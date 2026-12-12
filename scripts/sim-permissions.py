"""Exercise the split SFTP exports with a single trusted writer and synthetic files."""

import configparser
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time


SCRIPTS = Path(__file__).resolve().parent


def start(stack, command):
    process = subprocess.Popen(command, stdin=subprocess.DEVNULL)

    def stop():
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    stack.callback(stop)
    return process


def serve(stack, share, host_key, client_key, config, *, readonly):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    args = ["rclone", "--config", config, "serve", "sftp", share,
            "--addr", f"127.0.0.1:{port}", "--key", host_key,
            "--authorized-keys", client_key.with_suffix(".pub"),
            "--dir-cache-time", "0s"]
    if readonly:
        args.append("--read-only")
    process = start(stack, args)
    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("SFTP export failed to start")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return port
        except OSError:
            time.sleep(0.05)
    raise TimeoutError("SFTP export did not become ready")


def readback(source, config, attempt, *, name=None):
    result = subprocess.run([sys.executable, SCRIPTS / "drive_verify.py", source, "view:", attempt,
                             "--config", config, "--timeout", "25"],
                            capture_output=True, text=True, timeout=35)
    if name is None:
        assert result.returncode == 1 and not result.stdout and "Traceback" not in result.stderr, result
        return result.stderr
    assert result.returncode == 0, result
    assert json.loads(result.stdout) == {
        "attempt": attempt, "name": name, "size_bytes": source.stat().st_size,
        "sha256": hashlib.sha256(source.read_bytes()).hexdigest(), "contents_verified": True,
    }


def check_listing(root, config, receipt, source):
    def page(*args, success=True, view="view:"):
        result = subprocess.run([sys.executable, SCRIPTS / "drive_list.py", view,
                                 "--config", config, "--timeout", "25", *args],
                                capture_output=True, text=True, timeout=35)
        assert result.returncode == (0 if success else 1), result
        if not success:
            assert not result.stdout and "Traceback" not in result.stderr, result
            return
        assert "private-rejection" not in result.stdout + result.stderr
        return json.loads(result.stdout)

    existing = {"attempt": receipt.stem, "name": source.name, "size_bytes": source.stat().st_size,
                "expected_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
    single = page()
    assert single == {"files": [existing], "skipped": [], "contents_verified": False,
                      "next_after": None}, single
    assert page("--after", receipt.stem)["files"] == []
    for flags in [("--after", "../bad"), ("--limit", "0"), ("--limit", "101"),
                  ("--timeout", "nan"), ("--timeout", "0")]:
        page(*flags, success=False)

    page(view="view:missing-directory", success=False)

    # These belong to the synthetic home fixture. The reader has no write endpoint.
    published = root / "files" / "相册 (2).zip"
    published.write_bytes(b"selected")
    orphan = root / "files" / "unconfirmed"
    orphan.write_bytes(b"no receipt")
    extra = {"name": published.name, "sha256": hashlib.sha256(b"selected").hexdigest()}
    first, missing, invalid, oversized = [f"{i:032x}" for i in range(4)]
    last = "f" * 32
    assert oversized < receipt.stem < last
    records = {
        first + ".json": b'{"error":"private-rejection"}',
        missing + ".json": json.dumps({**extra, "name": "missing"}).encode(),
        invalid + ".json": b'{"name":"wrong",' + receipt.read_bytes()[1:],
        oversized + ".json": b"x" * 8193,
        last + ".json": json.dumps(extra, ensure_ascii=False).encode(),
        ".receipt-temporary": b"pending",
    }
    for name, raw in records.items():
        (receipt.parent / name).write_bytes(raw)
    cursor = page("--limit", "2")
    assert cursor == {
        "files": [], "next_after": missing, "contents_verified": False,
        "skipped": [{"attempt": first, "reason": "rejected"},
                    {"attempt": missing, "reason": "missing_file"}],
    }, cursor
    middle = page("--after", cursor["next_after"], "--limit", "3")
    assert middle["files"] == [existing] and middle["next_after"] == receipt.stem, middle
    assert middle["skipped"] == [{"attempt": key, "reason": "invalid_receipt"}
                                 for key in (invalid, oversized)]
    final = page("--after", middle["next_after"], "--limit", "1")
    assert final["next_after"] is None and not final["skipped"]
    assert final["files"] == [{"attempt": last, "name": extra["name"], "size_bytes": 8,
                               "expected_sha256": extra["sha256"]}]
    original = source.with_name("相册.zip")
    original.write_bytes(b"selected")
    readback(original, config, last, name=published.name)
    renamed = original.with_name("renamed.zip")
    renamed.write_bytes(b"selected")
    assert "filename" in readback(renamed, config, last)
    original.write_bytes(b"modified")
    assert "digest" in readback(original, config, last)
    assert "private-rejection" not in readback(source, config, first)
    assert published.read_bytes() == b"selected" and orphan.read_bytes() == b"no receipt"
    for name, raw in records.items():
        path = receipt.parent / name
        assert path.read_bytes() == raw
        path.unlink()
    published.unlink()
    orphan.unlink()
    print("PASS: receipt discovery over read-only SFTP, cursor, UTF-8 and skipped records")
    return middle["files"][0]["attempt"]


def check_downloads(temp, config, root, receipt, source):
    # Use a separate client config with no write endpoint.
    entries = configparser.ConfigParser(interpolation=None)
    entries.read(config)
    reader = configparser.ConfigParser(interpolation=None)
    reader["view"] = entries["view"]
    read_config = temp / "reader.conf"
    with read_config.open("w") as stream:
        reader.write(stream)
    destination = temp / "downloads"
    destination.mkdir()
    target = destination / source.name
    numbered = destination / "sample (2).bin"
    expected = source.read_bytes()
    old = b"x" * len(expected)
    target.write_bytes(old)
    published = root / "files" / source.name
    stamp = published.stat().st_mtime_ns
    os.utime(target, ns=(stamp, stamp))

    def fetch(attempt, *flags, success=True):
        result = subprocess.run([sys.executable, SCRIPTS / "drive_download.py", "view:", attempt,
                                 destination, "--config", read_config, "--timeout", "25", *flags],
                                capture_output=True, text=True, timeout=35)
        assert result.returncode == (0 if success else 1), result
        assert not list(destination.glob(".drive-commit-*"))
        if not success:
            assert not result.stdout
        return result

    selected = check_listing(root, read_config, receipt, source)
    readback(source, read_config, selected, name=source.name)
    assert set(destination.iterdir()) == {target}
    assert fetch(selected).stdout.strip() == str(numbered)
    assert target.read_bytes() == old and numbered.read_bytes() == expected
    inode = numbered.stat().st_ino
    assert fetch(receipt.stem).stdout.strip() == str(numbered)
    assert numbered.stat().st_ino == inode

    # Simulate a damaged home copy of the same length. Even explicit replacement
    # must leave existing downloads alone if the advertised digest no longer fits.
    published.write_bytes(b"!" * len(expected))
    os.utime(published, ns=(stamp, stamp))
    assert "SHA-256" in readback(source, read_config, selected)
    assert published.read_bytes() == b"!" * len(expected) and source.read_bytes() == expected
    rejected = fetch(receipt.stem, "--replace", success=False)
    assert "SHA-256 mismatch" in rejected.stderr, rejected
    assert target.read_bytes() == old and numbered.read_bytes() == expected
    published.write_bytes(expected[:-1])
    assert "length" in readback(source, read_config, selected)
    published.write_bytes(expected)
    print("PASS: read-only origin/receipt/SFTP byte check, numbered UTF-8, corruption and truncation")

    bad_id = "0" * 32
    bad_receipt = root / "receipts" / (bad_id + ".json")
    assert not bad_receipt.exists()
    fetch(bad_id, success=False)
    bad_receipt.write_text(json.dumps({"name": "../escape", "sha256": "0" * 64}))
    assert "invalid destination filename" in fetch(bad_id, success=False).stderr
    bad_receipt.write_bytes(b"x" * 8193)
    assert "Oversized receipt" in fetch(bad_id, success=False).stderr
    def lookup(attempt):
        return subprocess.run([sys.executable, SCRIPTS / "drive_upload.py", source, "view:",
                               "--check-attempt", attempt, "--config", read_config, "--timeout", "25"],
                              capture_output=True, text=True, timeout=35)

    valid = lookup(receipt.stem)
    assert valid.returncode == 0 and valid.stdout.strip() == source.name
    # The trailing name and digest are correct in every example. All three
    # clients must reject these ambiguous records.
    good = receipt.read_bytes()
    for raw in (b'{"name":"other.bin",' + good[1:],
                b'{"extra":true,' + good[1:],
                good.decode("utf-8").encode("utf-16")):
        bad_receipt.write_bytes(raw)
        readback(source, read_config, bad_id)
        checked = lookup(bad_id)
        assert checked.returncode == 1 and not checked.stdout, "ambiguous receipt confirmed an upload"
        assert "Traceback" not in checked.stderr
        rejected = fetch(bad_id, "--replace", success=False)
        assert "Traceback" not in rejected.stderr
        assert bad_receipt.read_bytes() == raw
        assert target.read_bytes() == old and numbered.read_bytes() == expected
    assert receipt.read_bytes() == good
    print("PASS: all three read-only clients rejected duplicate keys, extra keys and UTF-16")
    bad_receipt.unlink()
    assert "attempt ID" in fetch("../escape", success=False).stderr
    assert target.read_bytes() == old and numbered.read_bytes() == expected
    assert set(destination.iterdir()) == {target, numbered}

    assert fetch(receipt.stem, "--replace").stdout.strip() == str(target)
    assert target.read_bytes() == expected and numbered.read_bytes() == expected
    assert target.stat().st_mode & 0o077 == 0
    numbered.unlink()
    assert published.read_bytes() == expected

    empty = root / "files" / "empty.bin"
    assert not empty.exists() and not bad_receipt.exists()
    empty.write_bytes(b"")
    bad_receipt.write_text(json.dumps({"name": empty.name, "sha256": hashlib.sha256(b"").hexdigest()}))
    try:
        local_empty = temp / empty.name
        local_empty.write_bytes(b"")
        readback(local_empty, read_config, bad_id, name=empty.name)
        assert fetch(bad_id).stdout.strip() == str(destination / empty.name)
        assert (destination / empty.name).read_bytes() == b""
        assert empty.read_bytes() == b""
    finally:
        bad_receipt.unlink()
        empty.unlink()
    print("PASS: zero-byte file via read-only SFTP")
    print("PASS: read-only SFTP download, keep-both, retry, damaged bytes and verified replace")


def simulate(temp):
    root = temp / "drive"
    worker = [sys.executable, SCRIPTS / "drive_inbox.py", root]
    subprocess.run([*worker, "--once"], check=True)
    host_key, client_key = temp / "host", temp / "client"
    for key in (host_key, client_key):
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key], check=True)

    config = temp / "client.conf"
    server_config = temp / "server.conf"
    server_config.write_text("[public]\ntype = combine\n"
                             f'upstreams = "files=:local:{root}/files" '
                             f'"receipts=:local:{root}/receipts"\n')
    known = temp / "known_hosts"
    host_public = " ".join(host_key.with_suffix(".pub").read_text().split()[:2])
    with ExitStack() as stack:
        for alias, share, readonly in [("stage", root / "incoming", False),
                                       ("view", "public:", True)]:
            port = serve(stack, share, host_key, client_key, server_config, readonly=readonly)
            with known.open("a") as f:
                f.write(f"[127.0.0.1]:{port} {host_public}\n")
            with config.open("a") as f:
                f.write(f"[{alias}]\ntype = sftp\nhost = 127.0.0.1\nport = {port}\n"
                        f"user = client\nkey_file = {client_key}\nknown_hosts_file = {known}\n"
                        "disable_hashcheck = true\nshell_type = none\n")
        with config.open("a") as f:
            f.write("[drive]\ntype = combine\n"
                    "upstreams = incoming=stage: files=view:files receipts=view:receipts\n")

        cli = ["rclone", "--config", config, "--retries", "1", "--low-level-retries", "1"]

        def remote(*args, check=True):
            return subprocess.run([*cli, *args], capture_output=True, timeout=15, check=check)

        start(stack, [*worker, "--interval", "0.1"])
        source = temp / "sample.bin"
        source.write_bytes(b"published bytes")
        upload = subprocess.run([sys.executable, SCRIPTS / "drive_upload.py", source, "drive:",
                                 "--config", config, "--timeout", "30"],
                                check=True, capture_output=True, text=True, timeout=35)
        assert upload.stdout.strip() == source.name
        receipt, = (root / "receipts").glob("*.json")
        original = receipt.read_bytes()
        assert json.loads(original)["name"] == source.name
        assert remote("cat", f"drive:files/{source.name}").stdout == source.read_bytes()
        assert remote("cat", f"drive:receipts/{receipt.name}").stdout == original
        assert set(remote("lsf", "view:").stdout.splitlines()) == {b"files/", b"receipts/"}

        check_downloads(temp, config, root, receipt, source)
        assert receipt.read_bytes() == original

        # Address the server directly as well, independent of the client's combine config.
        probe = temp / "probe"
        probe.write_bytes(b"distinct test data")
        for directory, filename in [("files", source.name), ("receipts", receipt.name)]:
            target = f"view:{directory}/{filename}"
            for args in [("copyto", "--ignore-times", probe, target),
                         ("deletefile", target), ("moveto", target, f"view:{directory}/moved"),
                         ("copyto", probe, f"view:{directory}/new")]:
                result = remote(*args, check=False)
                if result.returncode == 0:
                    raise AssertionError(f"Public export accepted {args}")
            assert set(remote("lsf", f"view:{directory}").stdout.splitlines()) == {filename.encode()}
        remote("copyto", probe, "stage:probe")
        assert (root / "incoming/probe").read_bytes() == probe.read_bytes()
        remote("deletefile", "stage:probe")
        assert remote("cat", f"view:files/{source.name}").stdout == source.read_bytes()
        assert remote("cat", f"view:receipts/{receipt.name}").stdout == original
        print("PASS: inbox upload, published reads, and server-enforced read-only files and receipts")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="pocket-nas-permissions-") as temp:
        simulate(Path(temp))
