#!/usr/bin/env python3
"""End-to-end acceptance test for the feishu skill.

This test hits the real Feishu API and modifies a real doc. It's gated
behind environment variables so it doesn't accidentally fire against the
wrong target:

    FEISHU_TEST_WIKI_URL   required — the URL of a Feishu docx or wiki
                            node you OWN and are happy to overwrite
    FEISHU_TEST_FIXTURE    optional — path to a markdown file to port
                            (defaults to tests/fixtures/acceptance.md)
    FEISHU_TEST_IMAGES     optional — expected image count in fixture
    FEISHU_TEST_MERMAIDS   optional — expected mermaid block count

Run:
    FEISHU_TEST_WIKI_URL=https://yourdomain.feishu.cn/wiki/ABC \\
    FEISHU_TEST_FIXTURE=./my-test.md \\
    python3 tests/test_acceptance.py
"""
import json
import os
import subprocess
import sys
from pathlib import Path

SKILL_ROOT = Path(__file__).resolve().parent.parent
SKILL_BIN = SKILL_ROOT / "bin" / "feishu"

TARGET = os.environ.get("FEISHU_TEST_WIKI_URL", "").strip()
FIXTURE = Path(
    os.environ.get("FEISHU_TEST_FIXTURE", str(SKILL_ROOT / "tests/fixtures/acceptance.md"))
)
EXPECTED_IMAGES = int(os.environ.get("FEISHU_TEST_IMAGES", "0"))
EXPECTED_MERMAIDS = int(os.environ.get("FEISHU_TEST_MERMAIDS", "0"))


def _require(env: bool, msg: str) -> None:
    if not env:
        print(f"[skip] {msg}", file=sys.stderr)
        sys.exit(0)


def run(args: list) -> dict:
    r = subprocess.run([str(SKILL_BIN)] + args, capture_output=True, text=True)
    if r.returncode != 0:
        print("STDERR:", r.stderr, file=sys.stderr)
        raise SystemExit(f"exit {r.returncode}")
    return json.loads(r.stdout)


def test_write():
    _require(bool(TARGET), "set FEISHU_TEST_WIKI_URL to run the write test")
    assert FIXTURE.exists(), (
        f"fixture missing: {FIXTURE}. Set FEISHU_TEST_FIXTURE to a valid path."
    )
    result = run(["write", TARGET, "--from", str(FIXTURE)])
    assert result["ok"] is True, f"write failed: {result}"
    assert result["blocks_created"] > 0, "no blocks created"
    if EXPECTED_IMAGES:
        assert result["images_uploaded"] == EXPECTED_IMAGES, (
            f"expected {EXPECTED_IMAGES} images, got {result['images_uploaded']}"
        )
    if EXPECTED_MERMAIDS:
        assert result["mermaids_converted"] == EXPECTED_MERMAIDS, (
            f"expected {EXPECTED_MERMAIDS} mermaids, "
            f"got {result['mermaids_converted']}"
        )
    print(
        f"[ok] ported {result['blocks_created']} blocks, "
        f"{result['images_uploaded']} images, "
        f"{result['mermaids_converted']} mermaids"
    )
    print(f"     snapshot: {result['snapshot_path']}")
    print(f"     url:      {result['url']}")


def test_read_back():
    _require(bool(TARGET), "set FEISHU_TEST_WIKI_URL to run the read test")
    r = subprocess.run(
        [str(SKILL_BIN), "read", TARGET], capture_output=True, text=True
    )
    if r.returncode != 0:
        print("STDERR:", r.stderr, file=sys.stderr)
        raise SystemExit(f"read exit {r.returncode}")
    md = r.stdout
    assert len(md) > 0, "read output is empty"
    print(f"[ok] read back {len(md)} chars of markdown")


if __name__ == "__main__":
    test_write()
    test_read_back()
    print("\nAll acceptance tests passed.")
