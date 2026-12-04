"""Fake `aws` for the backup-script tests.

Serves `aws s3 ls|cp` and `aws s3api put-object|get-object` from the folder $FAKE_S3 (one
sub-folder per bucket). It enforces the permissions of the two profiles in DEPLOY.md, and the
S3 behaviour the scripts rely on:
  * conditional writes: If-None-Match "*" and If-Match <ETag>, checked and applied atomically;
  * an upload with --checksum-sha256 is refused (BadDigest) when the bytes that arrive differ;
  * a missing key is NoSuchKey only for a caller allowed to list, AccessDenied otherwise;
  * ETag = quoted MD5 of the bytes (a single-part upload).

Test controls (environment):
  FAKE_FAIL_AT=3,5     calls number 3 and 5 of this test fail with a 503 (ServiceUnavailable)
  FAKE_S3_FAIL=1       every upload fails
  FAKE_S3_GET_FAIL=1   every download is denied
  FAKE_S3_CORRUPT_PUT=1  uploaded bytes are damaged on the way
  FAKE_GATE=<file>     wait while <file> exists (touching <file>.arrived first) ...
  FAKE_GATE_ON=<glob>  ... only before uploads to a key whose last part matches <glob>
                       (unset: before every call)
"""
from __future__ import annotations

import base64
import fcntl
import fnmatch
import hashlib
import os
import sys
import time
from pathlib import Path

PERMISSIONS = {
    "nisye-offsite": {"PutObject", "GetObject", "ListBucket"},
    "nisye-restore": {"GetObject"},
}

root = Path(os.environ["FAKE_S3"])
profile = os.environ.get("AWS_PROFILE", "default")
args = sys.argv[1:]


def log(name: str, text: str) -> None:
    with open(f"{root}.{name}", "a") as f:
        f.write(text + "\n")


def error(code: str, operation: str, message: str, rc: int = 254):
    sys.stderr.write(f"\nAn error occurred ({code}) when calling the {operation} operation: {message}\n")
    sys.exit(rc)


def need(permission: str, operation: str) -> None:
    if permission not in PERMISSIONS.get(profile, set()):
        error("AccessDenied", operation, "Access Denied")


def split_s3(url: str) -> tuple[str, str]:
    bucket, _, key = url[len("s3://"):].partition("/")
    return bucket, key


def path_of(bucket: str, key: str) -> Path:
    return root / bucket / key


def etag(data: bytes) -> str:
    return '"' + hashlib.md5(data).hexdigest() + '"'


def options(rest: list[str]) -> tuple[dict[str, str], list[str]]:
    opts: dict[str, str] = {}
    positional: list[str] = []
    i = 0
    while i < len(rest):
        if rest[i].startswith("--"):
            opts[rest[i][2:]] = rest[i + 1] if i + 1 < len(rest) else ""
            i += 2
        else:
            positional.append(rest[i])
            i += 1
    return opts, positional


def gate(key: str | None) -> None:
    g = os.environ.get("FAKE_GATE")
    if not g or not os.path.exists(g):
        return
    pattern = os.environ.get("FAKE_GATE_ON")
    if pattern and (key is None or not fnmatch.fnmatch(key.rsplit("/", 1)[-1], pattern)):
        return
    Path(f"{g}.arrived").touch()
    deadline = time.time() + 60
    while os.path.exists(g) and time.time() < deadline:
        time.sleep(0.05)


class Locked:
    """One S3 request at a time: the check of a condition and the write are one step."""

    def __enter__(self):
        root.parent.mkdir(parents=True, exist_ok=True)
        self.f = open(f"{root}.lock", "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def call_number() -> int:
    counter = Path(f"{root}.count")
    n = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(n))
    return n


def injected_failure(n: int, operation: str) -> None:
    wanted = {int(x) for x in os.environ.get("FAKE_FAIL_AT", "").split(",") if x.strip()}
    if n in wanted:
        error("ServiceUnavailable", f"{operation} (reached max retries: 0)",
              "Please reduce your request rate.")


def received(data: bytes) -> bytes:
    if os.environ.get("FAKE_S3_CORRUPT_PUT") and data:
        return bytes([data[0] ^ 0xFF]) + data[1:]
    return data


def store(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.part")
    tmp.write_bytes(data)
    os.replace(tmp, target)


def write_key() -> str | None:
    """The key a call writes to, for FAKE_GATE_ON."""
    if args[:2] == ["s3api", "put-object"]:
        return options(args[2:])[0].get("key")
    if args[:2] == ["s3", "cp"] and len(args) > 3 and args[3].startswith("s3://"):
        return split_s3(args[3])[1]
    return None


def main() -> None:
    log("calls", f"{profile} {args[0] if args else ''} {args[1] if len(args) > 1 else ''}")
    gate(write_key())
    with Locked():
        n = call_number()
        run(n)


def run(n: int) -> None:
    cmd = args[:2]
    if cmd == ["s3", "ls"]:
        injected_failure(n, "ListObjectsV2")
        need("ListBucket", "ListObjectsV2")
        f = path_of(*split_s3(args[2]))
        if not f.is_file():
            sys.exit(1)  # like the real `aws s3 ls`: nothing found is exit code 1
        print(f"2026-12-03 10:00:00 {f.stat().st_size} {f.name}")
        sys.exit(0)

    if cmd == ["s3", "cp"]:
        src, dst = args[2], args[3]
        if src.startswith("s3://"):
            injected_failure(n, "GetObject")
            log("profiles", profile)
            need("GetObject", "GetObject")
            if os.environ.get("FAKE_S3_GET_FAIL"):
                error("AccessDenied", "GetObject", "Access Denied", 1)
            f = path_of(*split_s3(src))
            if not f.is_file():
                error("404", "HeadObject", "Not Found", 1)
            Path(dst).write_bytes(f.read_bytes())
            sys.exit(0)
        injected_failure(n, "PutObject")
        need("PutObject", "PutObject")
        if os.environ.get("FAKE_S3_FAIL"):
            error("InternalError", "PutObject", "upload failed", 1)
        store(path_of(*split_s3(dst)), received(Path(src).read_bytes()))
        sys.exit(0)

    if cmd == ["s3api", "put-object"]:
        opts, _ = options(args[2:])
        injected_failure(n, "PutObject")
        need("PutObject", "PutObject")
        if "if-match" in opts:
            need("GetObject", "PutObject")
        if os.environ.get("FAKE_S3_FAIL"):
            error("InternalError", "PutObject", "We encountered an internal error. Please try again.")
        target = path_of(opts["bucket"], opts["key"])
        if opts.get("if-none-match") == "*" and target.is_file():
            error("PreconditionFailed", "PutObject",
                  "At least one of the pre-conditions you specified did not hold")
        if "if-match" in opts:
            if not target.is_file():
                error("NoSuchKey", "PutObject", "The specified key does not exist.")
            if etag(target.read_bytes()).strip('"') != opts["if-match"].strip('"'):
                error("PreconditionFailed", "PutObject",
                      "At least one of the pre-conditions you specified did not hold")
        data = received(Path(opts["body"]).read_bytes())
        if "checksum-sha256" in opts:
            got = base64.b64encode(hashlib.sha256(data).digest()).decode()
            if got != opts["checksum-sha256"]:
                error("BadDigest", "PutObject",
                      "The SHA256 you specified did not match the calculated checksum.")
        store(target, data)
        print('{\n    "ETag": "\\"%s\\""\n}' % hashlib.md5(data).hexdigest())
        sys.exit(0)

    if cmd == ["s3api", "get-object"]:
        opts, positional = options(args[2:])
        injected_failure(n, "GetObject")
        log("profiles", profile)
        need("GetObject", "GetObject")
        if os.environ.get("FAKE_S3_GET_FAIL"):
            error("AccessDenied", "GetObject", "Access Denied")
        f = path_of(opts["bucket"], opts["key"])
        if not f.is_file():
            if "ListBucket" in PERMISSIONS.get(profile, set()):
                error("NoSuchKey", "GetObject", "The specified key does not exist.")
            error("AccessDenied", "GetObject", "Access Denied")
        data = f.read_bytes()
        Path(positional[0]).write_bytes(data)
        if opts.get("query") == "ETag" and opts.get("output") == "text":
            print(etag(data))
        else:
            print('{\n    "ETag": "\\"%s\\"",\n    "ContentLength": %d\n}'
                  % (hashlib.md5(data).hexdigest(), len(data)))
        sys.exit(0)

    sys.stderr.write(f"unexpected aws call: {' '.join(args)}\n")
    sys.exit(2)


if __name__ == "__main__":
    main()
