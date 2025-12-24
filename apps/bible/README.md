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


