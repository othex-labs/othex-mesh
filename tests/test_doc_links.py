"""Relative links in the public Markdown pages point at files and headings that exist.

Cheap and offline: web links are not fetched. Covers every Markdown file in the
repository root, docs/, .github/, othex/ and frontend/ (Markdown links, images and HTML
href/src attributes), and the #anchors they name, using GitHub's heading slugs.

Run alone with ``python tests/test_doc_links.py`` (prints each broken link).
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
SCAN_DIRS = ("docs", ".github", "othex", "frontend")
SKIP_PARTS = {"node_modules", ".venv", "dist", "data", "__pycache__"}

MD_LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
HTML_LINK = re.compile(r"""\b(?:href|src)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
HTML_ANCHOR = re.compile(r"""<a\s[^>]*\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.IGNORECASE)
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
INLINE_CODE = re.compile(r"`[^`]*`")


def markdown_files() -> list[Path]:
    files = sorted(ROOT.glob("*.md"))
    for name in SCAN_DIRS:
        files += sorted(
            p
            for p in (ROOT / name).rglob("*.md")
            if not SKIP_PARTS & set(p.relative_to(ROOT).parts)
        )
    return files


def _prose_lines(text: str) -> list[str]:
    """Lines outside fenced code blocks, with inline code removed."""
    out: list[str] = []
    fenced = False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            continue
        out.append("" if fenced else INLINE_CODE.sub("", line))
    return out


def slug(heading: str) -> str:
    """GitHub's anchor for a heading."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # links -> their text
    text = re.sub(r"<[^>]+>", "", text).replace("`", "")
    text = re.sub(r"[^\w\- ]", "", text.strip().lower())
    return text.replace(" ", "-")


def anchors(path: Path) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    for line in _prose_lines(path.read_text(encoding="utf-8")):
        found.update(HTML_ANCHOR.findall(line))
        m = HEADING.match(line)
        if not m:
            continue
        base = slug(m.group(2))
        n = counts.get(base, 0)
        counts[base] = n + 1
        found.add(base if n == 0 else f"{base}-{n}")
    return found


def links(path: Path) -> list[str]:
    out: list[str] = []
    for line in _prose_lines(path.read_text(encoding="utf-8")):
        out += MD_LINK.findall(line)
        out += HTML_LINK.findall(line)
    return out


def broken_links() -> list[str]:
    problems: list[str] = []
    cache: dict[Path, set[str]] = {}
    for page in markdown_files():
        rel_page = page.relative_to(ROOT)
        for target in links(page):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE) or target.startswith("//"):
                continue  # web, mailto and other schemes are not checked here
            file_part, _, anchor = target.partition("#")
            file_part = unquote(file_part.split("?", 1)[0])
            dest = page if not file_part else (page.parent / file_part).resolve()
            if not file_part.startswith("/") and ROOT not in (dest, *dest.parents):
                problems.append(f"{rel_page}: {target} (outside the repository)")
                continue
            if file_part.startswith("/"):
                dest = (ROOT / file_part.lstrip("/")).resolve()
            if not dest.exists():
                problems.append(f"{rel_page}: {target} (no such file)")
                continue
            if anchor and dest.suffix.lower() == ".md":
                if dest not in cache:
                    cache[dest] = anchors(dest)
                if unquote(anchor).lower() not in cache[dest]:
                    problems.append(f"{rel_page}: {target} (no such heading)")
    return problems


def test_markdown_files_are_found():
    names = {p.relative_to(ROOT).as_posix() for p in markdown_files()}
    assert {"README.md", "docs/OTHEX.md", "docs/SETUP.md", "CONTRIBUTING.md"} <= names


def test_relative_links_resolve():
    assert broken_links() == []


def test_slugs_follow_github():
    assert slug("Radio link (othex-radio-link)") == "radio-link-othex-radio-link"
    assert slug("LLM for `ask`") == "llm-for-ask"
    assert slug("What's inside") == "whats-inside"
    assert slug("Bot (ships OFF)") == "bot-ships-off"


if __name__ == "__main__":
    bad = broken_links()
    print("\n".join(bad) or "All relative links resolve.")
    sys.exit(1 if bad else 0)
