#!/usr/bin/env python3
"""Sandbox entrypoint for the predicted-crypto-race-01 entry.

The grader runs this file with no network and no arguments
(``python3 -P -s /bot/main.py``).  Its whole job is to copy the
bind-by-receipt file ``PREDICTED.json`` that sits beside it into the
output directory, byte for byte, so the house scorer can verify the
signed receipt and read the agent's window snapshot itself.

Output directory resolution, in order:
  1. ``$MAKEFUN_OUTPUT_DIR`` when the harness sets it;
  2. ``/output`` (the grader's writable mount);
  3. ``./out`` beside this file, only as a local-development fallback
     when neither of the above is usable.

The source path is resolved from ``__file__`` (never from the current
working directory, which the grader does not guarantee), the output
directory itself is never removed or re-permissioned, and a missing
argument list is the normal grader mode, not an error: the process
exits 0 after writing the copy.
"""

import os
import sys


def source_path() -> str:
    """Absolute path of PREDICTED.json beside this entrypoint."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "PREDICTED.json")


def output_dir() -> str:
    """Pick the first usable output directory without touching /output."""
    env_dir = os.environ.get("MAKEFUN_OUTPUT_DIR", "").strip()
    if env_dir:
        return env_dir
    if os.path.isdir("/output"):
        return "/output"
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "out")


def copy_bind_file(src: str, dst_dir: str) -> str:
    """Copy src into dst_dir byte-identically; return the destination."""
    os.makedirs(dst_dir, exist_ok=True)
    dst = os.path.join(dst_dir, "PREDICTED.json")
    with open(src, "rb") as handle:
        payload = handle.read()
    # Write via a temp name inside the same directory, then rename, so
    # a reader never observes a half-written bind file.
    tmp = dst + ".tmp"
    with open(tmp, "wb") as handle:
        handle.write(payload)
    os.replace(tmp, dst)
    return dst


def main(argv: list) -> int:
    # argv is accepted for symmetry with local runs; the grader passes
    # none and that must still succeed.
    _ = argv
    src = source_path()
    if not os.path.isfile(src):
        print(f"PREDICTED.json not found beside entrypoint: {src}", file=sys.stderr)
        return 1
    dst = copy_bind_file(src, output_dir())
    print(f"wrote {dst} ({os.path.getsize(dst)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
