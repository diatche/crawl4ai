### Azbyka Bible chapter → per-verse Markdown

This utility uses the Crawl4AI **Python library** (`AsyncWebCrawler`) to fetch **verse + commentary** markdown from `azbyka.ru` and writes one `.md` file per verse, plus a merged chapter file.

### Usage

- **Matthew 1 (auto-discovers verse count)**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1
```

### Output layout

By default, files are written under:

- **`apps/output/<Book>/<Book>.<Chapter>/`**

For example:

- `apps/output/Mt/Mt.1/Mt.1.1.md`
- `apps/output/Mt/Mt.1/Mt.1.2.md`

Filename is based on the query (`Mt.1:1`) with `:` replaced by `.` → `Mt.1.1.md`.

### Merged output

The script also writes a merged markdown file **outside the chapter folder**, in the book folder:

- **Whole chapter**: `apps/output/Mt/Mt.1.md`
- **Selected verses**: `apps/output/Mt/Mt.1.1,3-5.md` (from `Mt.1.1,3-5` or `--verses "1,3-5"`)

### Options

- **Fetch specific verses**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1.1,3-5
```

You can also use the flag form:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1 --verses "1,3-5"
```

- **Change output base folder**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1 --output-base /absolute/path/to/output
```

- **Quick test (fetch first 3 verses only)**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1 --max-verses 3
```

- **Skip already-downloaded verses (default) / overwrite (force)**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1
python apps/bible/fetch_azbyka_chapter.py Mt.1 --force
```

- **Disable header/footer stripping (normally a no-op because we extract only the verse block)**:

```bash
python apps/bible/fetch_azbyka_chapter.py Mt.1 --no-strip
```

### Notes

- The default `--css-selector` is `blockquote.interp-quote, div.interpretation` (verse quote + commentary blocks).
- It still supports “strip common header/footer across verses” as a safety net (line-wise common prefix/suffix removal).

### Offline exact-pericope notes (Python 3.10+; stdlib only)

Capture only the requested verses into a fresh evidence directory. Use a fetcher
version with explicit-verse mode that skips chapter discovery (a deployment
prerequisite), and run fetches serially with `--no-strip --no-merge`. Keep the raw
captures; a previously stripped or merged file is not an unstripped witness.

```bash
python apps/bible/fetch_azbyka_chapter.py Hebr.13.20-21 --no-strip --no-merge --output-base /path/to/raw
python apps/bible/build_azbyka_pericope.py --pericope 'Hebr.13:20-21' \
  --input-base /path/to/raw --output-dir /path/to/new-notes
```

Use commas for disjoint ranges (`Lk.1:39-49,56`) and semicolons between
book-qualified chapter pieces (`Lk.10:38-42;Lk.11:27-28`). `Heb` and `Hebr`
normalize to `Hebr`; the saved URL spelling is preserved. Only explicitly
selected verses are read. The CLI never fetches or writes to the input root.

Consume explicit `notes[].path` entries in `inventory.json`, not the output
directory listing. Each note keeps literal bodies and all distinct credits and
witness URLs. The inventory binds raw page and note hashes, copied source spans,
and the treatment and paragraph interval for each occurrence, including omitted
duplicates. All spans/intervals are zero-based and half-open; byte spans refer to
UTF-8 captures (`pages[].path` relative to `--input-base`) or generated notes
(`notes[].path` relative to `--output-dir`), as labeled. A new overlap join may
add LF bytes to create a blank line; the copied pieces themselves are unchanged.

Exit `0` means no unresolved input gaps; `1` publishes an inventory with gaps
and any unaffected notes; `2` means invalid invocation or publication failure.
Review gaps before treating the packet as complete. Unsupported bylines and
ambiguous credit boundaries are not guessed; potentially affected works are
withheld. An unproven paragraph overlap keeps both variants. Language is unknown
when the capture has no explicit marker, not inferred from its script; distinct
work/edition URLs and conflicting unit markers remain separate. Do not treat the
tool as a proof of upstream capture completeness or use file mtimes as retrieval
dates: the current fetcher format does not record retrieval time.


