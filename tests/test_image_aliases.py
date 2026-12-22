"""Othex: which release :latest and the minor versions of the container image point at."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "build" / "move_image_aliases.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash"
)

GIT = """#!/usr/bin/env bash
for tag in $TAGS; do printf 'abc\\trefs/tags/%s\\n' "$tag"; done
"""
DOCKER = """#!/usr/bin/env bash
if [ "$3" = inspect ]; then
  [[ " $IMAGES " == *" ${4##*:} "* ]] && exit 0
  echo "ERROR: $4: $PROBLEM" >&2
  exit 1
fi
echo "${5##*:}=${6##*:}" >> "$LOG"
"""


def _run(tmp_path, tags: str, images: str, problem: str = "not found"):
    for name, text in (("git", GIT), ("docker", DOCKER)):
        tool = tmp_path / name
        tool.write_text(text)
        tool.chmod(0o755)
    log = tmp_path / "log"
    env = os.environ | {"TAGS": tags, "IMAGES": images, "PROBLEM": problem, "LOG": str(log)}
    env["PATH"] = f"{tmp_path}{os.pathsep}{env['PATH']}"
    done = subprocess.run(
        ["bash", str(SCRIPT), "ghcr.io/acme/mesh"], env=env, capture_output=True, text=True
    )
    return done, sorted(log.read_text().split()) if log.exists() else []


@pytest.mark.parametrize(
    "tags,images,moved",
    [
        # 1.1.6 has no image, as releases from before there were images
        ("v1.1.6 v1.1.7 v1.2.0", "1.1.7 1.2.0", ["1.1=1.1.7", "1.2=1.2.0", "latest=1.2.0"]),
        # numbers, not text; the other form of a tag; no pre-release and no other tag
        (
            "v1.10.0 v1.9.2 othex-mesh-1.9.10 v2.0.0-rc1 nightly",
            "1.10.0 1.9.2 1.9.10 2.0.0-rc1",
            ["1.10=1.10.0", "1.9=1.9.10", "latest=1.10.0"],
        ),
        # the newest one is still being built: its own run moves them
        ("v1.2.0 v1.2.1", "1.2.0", ["1.2=1.2.0", "latest=1.2.0"]),
    ],
)
def test_the_newest_release_with_an_image(tmp_path, tags, images, moved):
    done, got = _run(tmp_path, tags, images)
    assert done.returncode == 0, done.stderr
    assert got == moved


@pytest.mark.parametrize(
    "tags,images,problem",
    [
        ("v1.2.0 v1.2.1", "1.2.0", "503 Service Unavailable"),
        (
            "v1.2.0 v1.2.1",
            "1.2.0",
            "failed to authorize: failed to fetch token: 404 page not found",
        ),
        ("v1.2.0", "", "not found"),
    ],
)
def test_nothing_moves_when_it_is_not_clear(tmp_path, tags, images, problem):
    done, got = _run(tmp_path, tags, images, problem)
    assert done.returncode != 0
    assert got == []
