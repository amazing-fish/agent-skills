# Output contract

## Command

```text
python scripts/fetch_mp_article.py <url> [--assets] [--refresh] [--out <dir>]
```

The script requires Python 3.12, `requests`, and `lxml`. It introduces no other third-party dependencies and does not use a browser. If `requests` or `lxml` is missing at runtime, the script exits non-zero and emits the standard failure JSON object with `error_code: "PARSE_FAILED"` and exact `python -m pip install ...` instructions instead of a raw Python traceback. Publish times use a fixed UTC+08:00 offset, so stock Windows Python does not need an external IANA timezone database.

## Storage

The default output directory adapts to the host platform and supports override via `MP_ARTICLE_CACHE_DIR`:

- Override (`MP_ARTICLE_CACHE_DIR` set): `<MP_ARTICLE_CACHE_DIR>/<sn>/`
- Windows: `%LOCALAPPDATA%\mp-article-cache\<sn>\` (falls back to `~\AppData\Local\mp-article-cache\<sn>\` when unset)
- macOS: `~/Library/Caches/mp-article-cache/<sn>/`
- Linux / POSIX: `${XDG_CACHE_HOME:-~/.cache}/mp-article-cache/<sn>/`

Only HTTPS article URLs on `mp.weixin.qq.com` are accepted. URL credentials and ports other than 443 are rejected. `sn` is the final path segment for short links such as `/s/<sn>`, or the `sn` query value for `/s?__biz=...&sn=<sn>`.

Successful output contains:

- `article.md`: YAML frontmatter followed by Markdown article content and a final `原文链接：<url>` provenance line.
- `raw.html`: exact response bytes used for parsing. This file is never written to stdout.
- `assets/`: created only when `--assets` is requested. Successfully downloaded body images are referenced with relative POSIX-style paths from `article.md`.

An article body is non-empty when it contains visible text or at least one image URL. Body images prefer `data-src` and fall back to `src`, preserving image-only and non-lazy-loaded articles. Relative and protocol-relative image sources are resolved against the article URL before counting, downloading, or rendering.

The script rejects an explicit `--out` inside the current working directory or any output inside a detected Git worktree. The default `%LOCALAPPDATA%` cache remains valid when PowerShell starts in the user-profile directory, even though that directory is an ancestor of `%LOCALAPPDATA%`.

## Stdout

Stdout contains exactly one UTF-8 JSON object and a trailing newline. It is written as UTF-8 bytes through the binary stdout stream so Windows legacy text encodings cannot corrupt or reject metadata. Diagnostics belong on stderr.

Success schema:

```json
{
  "ok": true,
  "url": "<original input>",
  "sn": "<validated cache key>",
  "title": "<article title>",
  "account": "<official account name>",
  "summary": "<og:description or empty string>",
  "cover_url": "<og:image or empty string>",
  "publish_timestamp": 1785311401,
  "publish_time": "2026-07-29T15:50:01+08:00",
  "char_count": 15250,
  "image_count": 11,
  "markdown_path": "C:\\...\\article.md",
  "raw_html_path": "C:\\...\\raw.html",
  "assets_dir": null,
  "cached": false,
  "warnings": []
}
```

Failure schema:

```json
{
  "ok": false,
  "error_code": "NOT_MP_URL",
  "message": "<human-readable explanation>",
  "url": "<original input>"
}
```

Failures use a non-zero process exit code. `error_code` is one of:

```text
NOT_MP_URL
DELETED
NEEDS_VERIFY
EXPIRED_LINK
EMPTY_CONTENT
NETWORK
PARSE_FAILED
```

## Frontmatter

`article.md` frontmatter contains the success metadata using the same field names and values, except the path fields `markdown_path`, `raw_html_path`, and `assets_dir`. It also contains `source_url`, equal to the original input URL. JSON-compatible scalars and arrays are used so the block remains valid YAML.

Example:

```yaml
---
ok: true
url: "https://mp.weixin.qq.com/s/example"
source_url: "https://mp.weixin.qq.com/s/example"
sn: "example"
title: "Example"
account: "Example Account"
summary: ""
cover_url: ""
publish_timestamp: 1785311401
publish_time: "2026-07-29T15:50:01+08:00"
char_count: 15250
image_count: 11
cached: false
warnings: []
---
```

## Cache semantics

A normal call is a cache hit only when both `raw.html` and `article.md` exist and the frontmatter `sn` matches the requested cache key. The parser reuses `raw.html`, emits `cached: true`, and performs no article network request. Reusing an explicit `--out` directory for a different `sn` is a cache miss and refreshes the directory instead of relabeling old HTML. `--refresh` bypasses the cache.

The initial article URL must use HTTPS on port 443, contain no URL credentials, and use the exact trusted host `mp.weixin.qq.com`. Requests follows redirects with its native behavior.

Article response bodies use Requests' 30-second timeout and are streamed in 64 KiB chunks with a 10 MiB decoded-body limit. `Content-Length` is checked before reading when present, and the cumulative byte limit remains authoritative when it is absent or incorrect. A larger response fails with `NETWORK` before `raw.html` is published.

If `--assets` is added to a cache that does not already contain the requested images, image downloads may still make network requests. Each initial image URL must use HTTPS on port 443, contain no URL credentials, and use one of the trusted WeChat image hosts: CDN host `mmbiz.qpic.cn` or article host `mp.weixin.qq.com` for resolved relative sources. Requests follows redirects with its native behavior.

Multiple uncached body images are downloaded with bounded concurrency (`ThreadPoolExecutor(max_workers=4)` using one isolated `requests.Session` per worker thread for TCP/TLS keep-alive reuse, closed when the pool exits), while strictly preserving deterministic `001.<ext>` ordinal filenames and deterministic `warnings` order matching source image appearance order.

Image bodies use the same 30-second Requests timeout, are streamed in bounded chunks, and are limited to 20 MiB per response, including when `Content-Length` is absent or incorrect. Image failures do not fail the article; they remain remote Markdown URLs and add strings to `warnings`. An HTTP 200 response with a known non-image `Content-Type` is an image failure and is never cached as an asset. An empty image payload is an image failure under the same rule. An oversized payload is also rejected without writing a partial asset. Known negotiated formats, including AVIF, use an extension derived from `Content-Type`.

A successful article refresh invalidates the existing `assets/` directory before publishing the new `raw.html`, even when `--assets` is omitted. This prevents ordinal filenames from being reused for changed or reordered image URLs. On cache hits, `download_assets` refuses to traverse or write through a symlinked `assets/` directory, and atomic writes reject symlink targets.

Deletion, verification, rate-limit, and expired-link markers are evaluated only when the expected article body is missing or empty, or when the HTML cannot be parsed. Marker phrases inside a non-empty `div#js_content` are article text, not error-page evidence. Skipped subtrees do not contribute text or images to the emptiness predicate or output counts. Recognized code-table line-number gutter columns are likewise excluded from `char_count` and emptiness checks.

Plain article text escapes Markdown control syntax before structural Markdown is emitted. Line-start list and thematic-break marker escaping runs only after adjacent inline fragments are joined inside block-level containers (excluding ATX headings), so inline `<span>` boundaries and headings do not trigger spurious `1\.` escapes while markers split across transparent elements still cannot become lists or thematic breaks. Literal text such as `# heading`, `1. item`, `> quote`, `---`, `~~~`, or `~~text~~` therefore remains text instead of becoming a heading, list, blockquote, thematic break, code fence, or strikethrough; converter-generated headings, lists, links, and emphasis retain their intended structure.

Markdown link and image destinations percent-encode whitespace, parentheses, square brackets, angle brackets, quotes, backslashes, and other syntax-breaking characters while preserving URL separators and existing percent escapes. Non-fragment relative links and image sources resolve against the article URL before encoding. This applies to labeled links, empty-label link fallbacks, remote image URLs, and downloaded relative asset paths.

JavaScript Unicode escapes in metadata are decoded before UTF-8 publication. Valid UTF-16 surrogate pairs become one supplementary Unicode character; isolated surrogate code points become the Unicode replacement character instead of making `article.md` unwritable.

Inline emphasis, links, and code preserve boundary whitespace outside their Markdown delimiters. Fenced code preserves trailing spaces and tabs inside the fence. Nested lists remain at their source position inside a list item. Nested list rows are indented to the parent marker's content column, as are continuation paragraphs. Ordered lists preserve `<ol start>` and `<li value>` numbering. Common WeChat table-based code blocks (single-row two-column line-number gutter + monospace code, multi-row two-column per-line numbers + monospace code, and single-cell `<pre>`/`nowrap` monospace code blocks) are recognized and restored as standard fenced code blocks with `\xa0` converted to ordinary spaces and relative indentation preserved. Real data tables keep GFM table rendering: a table whose first row contains `<th>` cells uses that row as its GFM header; a `<td>`-only table receives an empty synthetic header so every source row remains data. Cell pipes are escaped, and cell line breaks become `<br>`.
