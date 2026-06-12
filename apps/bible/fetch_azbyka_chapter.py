#!/usr/bin/env python3
"""
Fetch per-verse markdown files for a given Bible chapter from azbyka.ru via `crwl`.

Example:
  python apps/bible/fetch_azbyka_chapter.py Mt.1

Outputs by default to:
  apps/output/<Book>/Ch<Chapter>/<Book>.<Chapter>.<Verse>.md
where filename is based on the query (e.g. "Mt.1:1" -> "Mt.1.1.md").
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import gzip
import random
import re
import time
import urllib.request
import zlib
from urllib.error import URLError, HTTPError
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from crawl4ai import AsyncWebCrawler, CacheMode, CrawlerRunConfig


AZBYKA_BASE = "https://azbyka.ru/biblia/in/"
DEFAULT_CSS_SELECTOR = "blockquote.interp-quote, div.interpretation"
DEFAULT_REQUEST_COOLDOWN_S = 8.0
DEFAULT_REQUEST_JITTER_S = 4.0
DEFAULT_LOCK_FILE = Path("/tmp/openclaw_azbyka_fetch.lock")


@dataclass(frozen=True)
class ChapterRef:
    book: str
    chapter: int

    @property
    def book_dir(self) -> str:
        return self.book

    @property
    def chapter_dir(self) -> str:
        # Folder name requested: "<Book>.<Chapter>" (e.g. "Mt.1") instead of "Ch<Chapter>"
        return f"{self.book}.{self.chapter}"


def parse_chapter_ref(s: str) -> ChapterRef:
    """
    Parse "Mt.1" into (book="Mt", chapter=1)
    """
    m = re.fullmatch(r"([A-Za-z0-9]{1,10})\.(\d{1,3})", s.strip())
    if not m:
        raise ValueError(f"Invalid chapter ref '{s}'. Expected format like 'Mt.1'.")
    book = m.group(1)
    chapter = int(m.group(2))
    if chapter <= 0:
        raise ValueError("Chapter must be >= 1")
    return ChapterRef(book=book, chapter=chapter)

def parse_chapter_and_optional_verses(s: str) -> Tuple[ChapterRef, str, Optional[str]]:
    """
    Accept either:
      - "Mt.1" (whole chapter)
      - "Mt.1.1,3-5" (chapter + verses spec)

    Returns (chapter_ref, chapter_ref_str, verses_spec_or_none)
    """
    s = s.strip()
    m = re.fullmatch(r"([A-Za-z0-9]{1,10})\.(\d{1,3})(?:\.(.+))?", s)
    if not m:
        raise ValueError(
            f"Invalid ref '{s}'. Expected 'Mt.1' or 'Mt.1.1,3-5'."
        )
    book = m.group(1)
    chapter = int(m.group(2))
    if chapter <= 0:
        raise ValueError("Chapter must be >= 1")
    chapter_ref_str = f"{book}.{chapter}"
    verses_spec = m.group(3)
    if verses_spec is not None:
        verses_spec = verses_spec.strip()
        if not verses_spec:
            raise ValueError(f"Invalid ref '{s}': empty verses spec after the second dot.")
    return ChapterRef(book=book, chapter=chapter), chapter_ref_str, verses_spec


def verse_url(ch: ChapterRef, verse: int) -> str:
    # Use the exact format the user provided, encoded as a query string.
    # Example: https://azbyka.ru/biblia/in/?Mt.1:1
    return f"{AZBYKA_BASE}?{ch.book}.{ch.chapter}:{verse}"


def verse_query_name(ch: ChapterRef, verse: int) -> str:
    # Based on url query "Mt.1:1", but replace ":" with "."
    return f"{ch.book}.{ch.chapter}.{verse}"


def fetch_html(url: str, *, timeout_s: int = 30) -> str:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "crawl4ai-chapter-script/1.0 (+https://github.com/unclecode/crawl4ai)",
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "gzip, deflate",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        raw = resp.read()
        encoding = resp.headers.get("Content-Encoding", "").lower()
    if encoding == "gzip":
        raw = gzip.decompress(raw)
    elif encoding == "deflate":
        raw = zlib.decompress(raw)
    return raw.decode("utf-8", errors="ignore")


def extract_html_title(html: str) -> str:
    m = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if not m:
        return ""
    title = re.sub(r"\s+", " ", m.group(1)).strip()
    return title


def fetch_page_title(url: str, *, timeout_s: int = 30) -> str:
    """
    Fetch <title> using a simple HTTP GET (no browser). This is intentionally separate from Crawl4AI
    because when css_selector is used, Crawl4AI's returned HTML is a reduced fragment without <head>.
    """
    try:
        html = fetch_html(url, timeout_s=timeout_s)
    except (HTTPError, URLError):
        return ""
    return extract_html_title(html)


@contextlib.contextmanager
def single_instance_lock(lock_file: Path) -> Iterator[None]:
    """
    Prevent concurrent Azbyka fetches from this machine. Parallel runs are risky because
    each chapter expands into many page requests and Azbyka blocks aggressively.
    """
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    with lock_file.open("w", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit(
                f"Another Azbyka fetch appears to be running; refusing parallel run. "
                f"Lock: {lock_file}"
            ) from exc
        fh.write(f"pid={__import__('os').getpid()} started={int(time.time())}\n")
        fh.flush()
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def cooldown_seconds(base_s: float, jitter_s: float) -> float:
    if base_s <= 0 and jitter_s <= 0:
        return 0.0
    return max(0.0, base_s) + random.uniform(0.0, max(0.0, jitter_s))


def discover_verse_numbers(ch: ChapterRef, *, timeout_s: int = 30) -> List[int]:
    """
    Discover verses for a chapter by parsing the chapter selector links on verse 1 page.

    This avoids hardcoding verse counts (Matthew 1 isn't 28 verses, for example).
    """
    html = fetch_html(verse_url(ch, 1), timeout_s=timeout_s)
    # Matches: href="/biblia/in/?Mt.1:25"
    pat = re.compile(r'href="/biblia/in/\?\s*' + re.escape(f"{ch.book}.{ch.chapter}:") + r'(\d{1,3})"')
    nums = {int(m.group(1)) for m in pat.finditer(html)}
    if not nums:
        # Fallback: some pages may use absolute URLs
        pat2 = re.compile(r'href="https?://azbyka\.ru/biblia/in/\?\s*' + re.escape(f"{ch.book}.{ch.chapter}:") + r'(\d{1,3})"')
        nums = {int(m.group(1)) for m in pat2.finditer(html)}
    if not nums:
        raise RuntimeError(
            f"Could not discover verse numbers for {ch.book}.{ch.chapter} from azbyka chapter selector."
        )
    return sorted(nums)

def strip_markdown_link(text: str) -> str:
    """
    Convert a markdown link like "[Text](url)" to "Text".
    """
    return re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)


async def crawl_markdown(
    crawler: AsyncWebCrawler,
    url: str,
    *,
    css_selector: str,
    timeout_s: int,
) -> str:
    """
    Return markdown body for the given URL using Crawl4AI library.
    """
    cfg = CrawlerRunConfig(
        css_selector=css_selector,
        cache_mode=CacheMode.BYPASS,
        page_timeout=int(timeout_s * 1000),
    )
    result = await asyncio.wait_for(crawler.arun(url=url, config=cfg), timeout=timeout_s + 10)

    md = ""
    if result.markdown is not None:
        md = result.markdown.raw_markdown or ""
    return md


def parse_verse_spec(spec: str) -> List[int]:
    """
    Parse a verse spec like "1,3-5" into a sorted unique list of verse numbers.
    """
    spec = spec.strip()
    if not spec:
        raise ValueError("Verse spec is empty")

    nums: set[int] = set()
    for raw_part in spec.split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"Invalid verse spec '{spec}': empty segment")

        if "-" in part:
            m = re.fullmatch(r"(\d{1,3})\s*-\s*(\d{1,3})", part)
            if not m:
                raise ValueError(f"Invalid range '{part}'. Expected like '3-5'.")
            a, b = int(m.group(1)), int(m.group(2))
            if a <= 0 or b <= 0:
                raise ValueError("Verse numbers must be >= 1")
            if a > b:
                raise ValueError(f"Invalid range '{part}': start > end")
            nums.update(range(a, b + 1))
        else:
            if not re.fullmatch(r"\d{1,3}", part):
                raise ValueError(f"Invalid verse '{part}'. Expected a number like '7'.")
            n = int(part)
            if n <= 0:
                raise ValueError("Verse numbers must be >= 1")
            nums.add(n)

    return sorted(nums)


def common_prefix_suffix_lines(all_lines: List[List[str]]) -> Tuple[int, int]:
    """
    Return (prefix_len, suffix_len) in lines, where prefix and suffix are common across all documents.
    """
    if not all_lines:
        return (0, 0)

    # Common prefix
    prefix_len = 0
    min_len = min(len(x) for x in all_lines)
    for i in range(min_len):
        line0 = all_lines[0][i]
        if all(line0 == doc[i] for doc in all_lines[1:]):
            prefix_len += 1
        else:
            break

    # Common suffix
    suffix_len = 0
    for i in range(1, min_len - prefix_len + 1):
        line0 = all_lines[0][-i]
        if all(line0 == doc[-i] for doc in all_lines[1:]):
            suffix_len += 1
        else:
            break

    return (prefix_len, suffix_len)


def strip_common_header_footer(markdowns: List[str]) -> List[str]:
    """
    Strip the common header and footer across all markdown documents (line-wise).
    """
    # With a single document, "common header/footer across verses" is undefined;
    # treat it as a no-op to avoid stripping the entire content.
    if len(markdowns) < 2:
        return markdowns
    all_lines = [md.splitlines(keepends=True) for md in markdowns]
    pre, suf = common_prefix_suffix_lines(all_lines)
    if pre == 0 and suf == 0:
        return markdowns
    stripped: List[str] = []
    for lines in all_lines:
        kept = lines[pre : (len(lines) - suf if suf else len(lines))]
        stripped.append("".join(kept))
    return stripped


def ensure_dir(p: Path) -> None:
    p.mkdir(parents=True, exist_ok=True)


def merged_filename(chapter_ref: str, *, verses_spec: Optional[str], is_full_chapter: bool) -> str:
    """
    - Full chapter: "Mt.1.md"
    - Selected verses: "Mt.1.1,3-5.md" (spaces removed)
    """
    if is_full_chapter or not verses_spec:
        return f"{chapter_ref}.md"
    normalized = re.sub(r"\s+", "", verses_spec)
    return f"{chapter_ref}.{normalized}.md"


def format_single_doc(title: str, url: str, body: str) -> str:
    # Title without link; URL under the title.
    body = body.strip("\n")
    return f"# {title}\n<{url}>\n\n{body}\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fetch per-verse markdown from azbyka.ru for a given chapter via Crawl4AI library."
    )
    parser.add_argument(
        "ref",
        help="Chapter ref like 'Mt.1' or 'Mt.1.1,3-5' (chapter + verses spec).",
    )
    parser.add_argument(
        "--output-base",
        default=str(Path("apps") / "output"),
        help="Base folder for outputs (default: apps/output).",
    )
    parser.add_argument(
        "--css-selector",
        default=DEFAULT_CSS_SELECTOR,
        help=f"CSS selector to extract verse + commentary (default: {DEFAULT_CSS_SELECTOR}).",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=120,
        help="Timeout seconds for each `crwl` invocation (default: 120).",
    )
    pick_group = parser.add_mutually_exclusive_group()
    pick_group.add_argument(
        "--verses",
        default=None,
        help='Optional verses to fetch, e.g. "1,3-5" (default: all verses in the chapter).',
    )
    pick_group.add_argument(
        "--max-verses",
        type=int,
        default=None,
        help="Optional cap on verses to fetch (useful for quick tests).",
    )
    parser.add_argument(
        "--no-strip",
        action="store_true",
        help="Do not strip common header/footer across verses.",
    )
    parser.add_argument(
        "--no-merge",
        action="store_true",
        help="Do not write the merged chapter markdown file.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-fetch and overwrite existing verse outputs instead of skipping them.",
    )
    parser.add_argument(
        "--request-cooldown",
        type=float,
        default=DEFAULT_REQUEST_COOLDOWN_S,
        help=f"Seconds to wait before each fetched verse after the first (default: {DEFAULT_REQUEST_COOLDOWN_S}).",
    )
    parser.add_argument(
        "--request-jitter",
        type=float,
        default=DEFAULT_REQUEST_JITTER_S,
        help=f"Additional random seconds added to each cooldown (default: 0-{DEFAULT_REQUEST_JITTER_S}).",
    )
    parser.add_argument(
        "--lock-file",
        default=str(DEFAULT_LOCK_FILE),
        help=f"Lock file used to prevent parallel Azbyka fetches (default: {DEFAULT_LOCK_FILE}).",
    )
    parser.add_argument(
        "--no-lock",
        action="store_true",
        help="Disable the single-instance lock. Use only for debugging; parallel Azbyka fetches risk blocking.",
    )

    args = parser.parse_args(argv)
    ch, chapter_ref_str, verses_from_ref = parse_chapter_and_optional_verses(args.ref)
    out_base = Path(args.output_base)

    discovered = discover_verse_numbers(ch)

    if verses_from_ref is not None and args.verses is not None:
        raise SystemExit("Provide verses either in the ref (e.g. 'Mt.1.1,3-5') or via --verses, not both.")
    if verses_from_ref is not None and args.max_verses is not None:
        raise SystemExit("Cannot combine a verses spec in the ref with --max-verses.")

    verses_spec = verses_from_ref if verses_from_ref is not None else args.verses

    if verses_spec is not None:
        requested = parse_verse_spec(verses_spec)
        discovered_set = set(discovered)
        missing = [v for v in requested if v not in discovered_set]
        if missing:
            raise SystemExit(
                f"Requested verse(s) not found for {ch.book}.{ch.chapter}: {missing}. "
                f"Available: {discovered[0]}-{discovered[-1]} (total {len(discovered)})."
            )
        # Preserve the chapter order as advertised by azbyka
        verse_nums = [v for v in discovered if v in set(requested)]
    else:
        verse_nums = discovered
        if args.max_verses is not None:
            verse_nums = verse_nums[: max(0, args.max_verses)]

    out_dir = out_base / ch.book_dir / ch.chapter_dir
    ensure_dir(out_dir)

    async def run() -> None:
        # We can skip verses that already have an output unless --force is set.
        # If any verses are skipped (existing files reused), we avoid re-stripping content
        # to prevent rewriting existing outputs unexpectedly.
        items = []
        reused_existing = False
        fetched_count = 0

        async with AsyncWebCrawler() as crawler:
            for v in verse_nums:
                url = verse_url(ch, v)
                name = verse_query_name(ch, v)
                out_file = out_dir / f"{name}.md"

                if out_file.exists() and not args.force:
                    reused_existing = True
                    items.append(
                        {
                            "verse": v,
                            "out_file": out_file,
                            "doc": out_file.read_text(encoding="utf-8", errors="ignore"),
                            "write": False,
                        }
                    )
                    continue

                if fetched_count > 0:
                    delay = cooldown_seconds(args.request_cooldown, args.request_jitter)
                    print(f"Cooling down {delay:.1f}s before fetching {name}...", flush=True)
                    await asyncio.sleep(delay)

                title = strip_markdown_link(fetch_page_title(url, timeout_s=30)).strip() or url
                body_md = await crawl_markdown(crawler, url, css_selector=args.css_selector, timeout_s=args.timeout)
                fetched_count += 1
                items.append(
                    {
                        "verse": v,
                        "out_file": out_file,
                        "title": title,
                        "url": url,
                        "body": body_md,
                        "write": True,
                    }
                )

        # Strip common header/footer only when we're generating all verse bodies fresh.
        if not args.no_strip and not reused_existing:
            bodies = [it["body"] for it in items]  # type: ignore[index]
            bodies = strip_common_header_footer(bodies)
            for it, body in zip(items, bodies):
                it["body"] = body

        docs: List[str] = []
        for it in items:
            if it.get("write"):
                doc = format_single_doc(title=it["title"], url=it["url"], body=it["body"])  # type: ignore[index]
                it["out_file"].write_text(doc, encoding="utf-8")  # type: ignore[index]
                docs.append(doc)
            else:
                docs.append(it["doc"])  # type: ignore[index]

        if not args.no_merge:
            is_full = verses_spec is None and args.max_verses is None
            merged_name = merged_filename(chapter_ref_str, verses_spec=verses_spec, is_full_chapter=is_full)
            # Write combined file outside the chapter folder (into the book folder).
            merged_path = out_base / ch.book_dir / merged_name
            merged_path.write_text("\n\n---\n\n".join(docs).rstrip() + "\n", encoding="utf-8")

    if args.no_lock:
        asyncio.run(run())
    else:
        with single_instance_lock(Path(args.lock_file)):
            asyncio.run(run())

    print(f"Wrote {len(verse_nums)} verses to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
