#!/usr/bin/env python3
"""Fetch a public WeChat Official Account article into a local cache."""

from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

import requests
from lxml import etree
from lxml import html as lxml_html


USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
TIMEOUT_SECONDS = 30
RETRY_DELAYS = (1, 2, 4)
MAX_ARTICLE_BYTES = 10 * 1024 * 1024
ARTICLE_CHUNK_BYTES = 64 * 1024
TRUSTED_ARTICLE_HOSTS = frozenset({"mp.weixin.qq.com"})
MAX_ASSET_BYTES = 20 * 1024 * 1024
MAX_TABLE_CELLS = 10_000
ASSET_CHUNK_BYTES = 64 * 1024
TRUSTED_ASSET_HOSTS = frozenset({"mmbiz.qpic.cn", "mp.weixin.qq.com"})
MARKDOWN_DESTINATION_SAFE = ":/?#@!$&'*+,;=%-._~"
CHINA_STANDARD_TIME = timezone(timedelta(hours=8), name="Asia/Shanghai")
SN_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,160}\Z")
ERROR_CODES = {
    "NOT_MP_URL",
    "DELETED",
    "NEEDS_VERIFY",
    "EXPIRED_LINK",
    "EMPTY_CONTENT",
    "NETWORK",
    "PARSE_FAILED",
}
PAGE_ERROR_MARKERS = (
    ("DELETED", ("该内容已被发布者删除", "内容已被删除")),
    (
        "NEEDS_VERIFY",
        (
            "环境异常",
            "访问过于频繁",
            "请进行验证",
            "请在微信客户端打开链接",
        ),
    ),
    ("EXPIRED_LINK", ("参数错误", "链接已过期", "链接已失效", "该链接已失效")),
)
SKIPPED_TAGS = {"script", "style", "noscript", "svg", "canvas"}
BLOCK_TAGS = {"article", "aside", "div", "main", "section"}
STRUCTURAL_TAGS = BLOCK_TAGS | {
    "blockquote",
    "br",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "hr",
    "img",
    "li",
    "ol",
    "p",
    "pre",
    "table",
    "ul",
}
UNSAFE_URL_SCHEMES = ("javascript:", "vbscript:", "data:")


class FetchError(Exception):
    """A contract-level failure safe to expose to downstream callers."""

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class Article:
    title: str
    account: str
    summary: str
    cover_url: str
    publish_timestamp: int
    publish_time: str
    char_count: int
    image_urls: list[str]
    content: Any


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise FetchError("PARSE_FAILED", f"Invalid command-line arguments: {message}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _JsonArgumentParser(
        description="Fetch a public mp.weixin.qq.com article into a local cache."
    )
    parser.add_argument("url", help="WeChat article URL")
    parser.add_argument(
        "--assets",
        action="store_true",
        help="Download body images into an assets directory.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass a complete cache entry and fetch the article again.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        help="Explicit output directory outside any project directory.",
    )
    return parser.parse_args(argv)


def parse_sn(url: str) -> str:
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise FetchError("NOT_MP_URL", f"Invalid URL: {exc}") from exc

    if (
        parsed.scheme.lower() != "https"
        or parsed.hostname != "mp.weixin.qq.com"
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
    ):
        raise FetchError(
            "NOT_MP_URL",
            "Expected an HTTPS URL on mp.weixin.qq.com without credentials.",
        )

    path = parsed.path.rstrip("/")
    sn = ""
    if path.startswith("/s/"):
        segment = path[3:]
        if "/" not in segment:
            sn = unquote(segment)
    elif path == "/s":
        sn = parse_qs(parsed.query, keep_blank_values=True).get("sn", [""])[0]

    if not SN_PATTERN.fullmatch(sn):
        raise FetchError(
            "NOT_MP_URL",
            "The URL does not contain a safe supported article sn.",
        )
    return sn


def _is_relative_to(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _inside_git_worktree(path: Path) -> bool:
    current = path
    while True:
        if (current / ".git").exists():
            return True
        if current.parent == current:
            return False
        current = current.parent


def choose_output_dir(sn: str, explicit_out: Path | None) -> Path:
    if explicit_out is None:
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = (
            Path(local_app_data)
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        output_dir = base / "mp-article-cache" / sn
    else:
        output_dir = explicit_out.expanduser()

    output_dir = output_dir.resolve()
    cwd = Path.cwd().resolve()
    if (
        explicit_out is not None
        and _is_relative_to(output_dir, cwd)
    ) or _inside_git_worktree(output_dir):
        raise FetchError(
            "PARSE_FAILED",
            "Refusing to write article output inside the current workspace or a Git worktree.",
        )
    return output_dir


def make_session() -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": (
                "text/html,application/xhtml+xml,application/xml;q=0.9,"
                "image/avif,image/webp,*/*;q=0.8"
            ),
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
        }
    )
    return session


def request_with_retries(
    session: requests.Session,
    url: str,
    *,
    stream: bool = False,
) -> requests.Response:
    last_message = "network request failed"
    attempts = len(RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            response = session.get(
                url,
                timeout=TIMEOUT_SECONDS,
                allow_redirects=True,
                stream=stream,
            )
        except requests.RequestException as exc:
            last_message = str(exc)
            if attempt < len(RETRY_DELAYS):
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise FetchError(
                "NETWORK",
                f"Network request failed after {attempts} attempts: {last_message}",
            ) from exc

        if 500 <= response.status_code <= 599:
            last_message = f"HTTP {response.status_code}"
            response.close()
            if attempt < len(RETRY_DELAYS):
                time.sleep(RETRY_DELAYS[attempt])
                continue
            raise FetchError(
                "NETWORK",
                f"Network request failed after {attempts} attempts: {last_message}",
            )
        return response

    raise FetchError("NETWORK", last_message)


def _validate_trusted_url(
    url: str,
    *,
    trusted_hosts: frozenset[str],
    label: str,
    host_description: str,
) -> None:
    try:
        parsed = urlsplit(url)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise FetchError("NETWORK", f"Invalid {label} URL: {exc}") from exc

    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or port not in {None, 443}
    ):
        raise FetchError(
            "NETWORK",
            f"{label.capitalize()} URL must use HTTPS on port 443 "
            "without credentials.",
        )

    hostname = hostname.lower()
    if hostname not in trusted_hosts:
        raise FetchError(
            "NETWORK",
            f"Refusing {label} destination outside {host_description}: {hostname}.",
        )


def _validate_asset_url(url: str) -> None:
    _validate_trusted_url(
        url,
        trusted_hosts=TRUSTED_ASSET_HOSTS,
        label="image",
        host_description="a trusted WeChat image host",
    )


def _validate_article_url(url: str) -> None:
    _validate_trusted_url(
        url,
        trusted_hosts=TRUSTED_ARTICLE_HOSTS,
        label="article",
        host_description="the trusted WeChat article host",
    )


def _request_asset_with_retries(
    session: requests.Session,
    url: str,
) -> tuple[requests.Response, str]:
    _validate_asset_url(url)
    response = request_with_retries(
        session,
        url,
        stream=True,
    )
    return response, str(response.url)


def _request_article_with_retries(
    session: requests.Session,
    url: str,
) -> requests.Response:
    _validate_article_url(url)
    return request_with_retries(
        session,
        url,
        stream=True,
    )


def _read_bounded_response(
    response: requests.Response,
    *,
    max_bytes: int,
    chunk_bytes: int,
    label: str,
    require_content: bool,
) -> bytes:
    raw_length = response.headers.get("Content-Length", "").strip()
    if raw_length:
        try:
            declared_length = int(raw_length)
        except ValueError:
            declared_length = -1
        if declared_length > max_bytes:
            raise FetchError(
                "NETWORK",
                f"{label.capitalize()} response exceeds the {max_bytes}-byte limit.",
            )

    payload = bytearray()
    for chunk in response.iter_content(chunk_size=chunk_bytes):
        if not chunk:
            continue
        if not isinstance(chunk, bytes):
            raise FetchError(
                "NETWORK",
                f"{label.capitalize()} response yielded a non-byte chunk.",
            )
        if len(payload) + len(chunk) > max_bytes:
            raise FetchError(
                "NETWORK",
                f"{label.capitalize()} response exceeds the "
                f"{max_bytes}-byte limit.",
            )
        payload.extend(chunk)

    if require_content and not payload:
        raise FetchError(
            "NETWORK",
            f"{label.capitalize()} request returned an empty response body.",
        )
    return bytes(payload)


def _read_bounded_asset(response: requests.Response) -> bytes:
    return _read_bounded_response(
        response,
        max_bytes=MAX_ASSET_BYTES,
        chunk_bytes=ASSET_CHUNK_BYTES,
        label="image",
        require_content=True,
    )


def _read_bounded_article(response: requests.Response) -> bytes:
    return _read_bounded_response(
        response,
        max_bytes=MAX_ARTICLE_BYTES,
        chunk_bytes=ARTICLE_CHUNK_BYTES,
        label="article",
        require_content=False,
    )


def fetch_html(session: requests.Session, url: str) -> bytes:
    response = _request_article_with_retries(session, url)
    try:
        if response.status_code in {404, 410}:
            raise FetchError("EXPIRED_LINK", f"Article URL returned HTTP {response.status_code}.")
        if response.status_code in {403, 429}:
            raise FetchError("NEEDS_VERIFY", f"WeChat returned HTTP {response.status_code}.")
        if response.status_code != 200:
            raise FetchError(
                "NETWORK",
                f"Article request returned HTTP {response.status_code}.",
            )
        return _read_bounded_article(response)
    except requests.RequestException as exc:
        raise FetchError(
            "NETWORK",
            f"Article response failed while streaming: {exc}",
        ) from exc
    finally:
        response.close()


def detect_page_error(raw_html: bytes) -> None:
    text = html_lib.unescape(raw_html.decode("utf-8", errors="replace"))
    for code, markers in PAGE_ERROR_MARKERS:
        for marker in markers:
            if marker in text:
                raise FetchError(code, f"WeChat page reported: {marker}")


def _meta_content(document: Any, property_name: str) -> str:
    values = document.xpath(
        "//meta[@property=$name]/@content",
        name=property_name,
    )
    if not values:
        return ""
    return str(values[0]).strip()


_JS_SIMPLE_ESCAPES = {
    "\\": "\\",
    "/": "/",
    '"': '"',
    "'": "'",
    "n": "\n",
    "r": "\r",
    "t": "\t",
    "b": "\b",
    "f": "\f",
}
_JS_ESCAPE_RE = re.compile(
    r"\\(?:u([0-9a-fA-F]{4})|x([0-9a-fA-F]{2})|([\\/\"'nrtbf]))"
)


def _decode_js_string(value: str) -> str:
    def _replace_escape(match: re.Match[str]) -> str:
        unicode_hex, latin_hex, simple = match.groups()
        if unicode_hex is not None:
            return chr(int(unicode_hex, 16))
        if latin_hex is not None:
            return chr(int(latin_hex, 16))
        return _JS_SIMPLE_ESCAPES[simple]

    value = _JS_ESCAPE_RE.sub(_replace_escape, value)
    value = html_lib.unescape(value)

    normalized: list[str] = []
    index = 0
    while index < len(value):
        codepoint = ord(value[index])
        if 0xD800 <= codepoint <= 0xDBFF and index + 1 < len(value):
            low = ord(value[index + 1])
            if 0xDC00 <= low <= 0xDFFF:
                normalized.append(
                    chr(0x10000 + ((codepoint - 0xD800) << 10) + (low - 0xDC00))
                )
                index += 2
                continue
        normalized.append("\ufffd" if 0xD800 <= codepoint <= 0xDFFF else value[index])
        index += 1
    return "".join(normalized).strip()


def _extract_account(source: str, document: Any | None = None) -> str:
    patterns = (
        r"\bvar\s+nickname\s*=\s*htmlDecode\(\s*([\"'])((?:\\.|(?!\1).)*)\1\s*\)",
        r"\bnick_name\s*:\s*JsDecode\(\s*([\"'])((?:\\.|(?!\1).)*)\1\s*\)",
        r"[\"']nick_name[\"']\s*:\s*([\"'])((?:\\.|(?!\1).)*)\1",
    )
    for pattern in patterns:
        match = re.search(pattern, source, flags=re.DOTALL)
        if match:
            decoded = _decode_js_string(match.group(2))
            if decoded:
                return decoded
    if document is not None and hasattr(document, "xpath"):
        values = document.xpath("//*[@id='js_name']//text()")
        fallback = "".join(str(value) for value in values).strip()
        if fallback:
            return fallback
    return ""


def _extract_timestamp(source: str) -> int | None:
    for pattern in (
        r"\bvar\s+ct\s*=\s*[\"']?(\d{9,12})[\"']?",
        r"\bcreate_time\s*[:=]\s*JsDecode\(\s*[\"'](\d{9,12})[\"']\s*\)",
        r"[\"']?create_time[\"']?\s*[:=]\s*[\"']?(\d{9,12})[\"']?",
    ):
        match = re.search(pattern, source)
        if match:
            try:
                return int(match.group(1))
            except ValueError:
                continue
    return None


def _is_unsafe_url(value: str) -> bool:
    compact = re.sub(r"\s+", "", value).lower()
    return compact.startswith(UNSAFE_URL_SCHEMES)


def _safe_urljoin(base_url: str, target: str) -> str:
    try:
        return urljoin(base_url, target)
    except ValueError:
        return ""


def _normalize_image_url(value: str, article_url: str = "") -> str:
    value = value.strip()
    if not value or _is_unsafe_url(value):
        return ""
    if article_url:
        return _safe_urljoin(article_url, value)
    if value.startswith("//"):
        return f"https:{value}"
    return value


def _tag_name(node: Any) -> str:
    tag = node.tag
    if not isinstance(tag, str):
        return ""
    tag = tag.rsplit("}", 1)[-1].lower()
    return tag.rsplit(":", 1)[-1]


def _image_source(image: Any, article_url: str = "") -> str:
    lazy_source = _normalize_image_url(
        str(image.get("data-src") or ""),
        article_url,
    )
    if lazy_source:
        return lazy_source
    return _normalize_image_url(str(image.get("src") or ""), article_url)


def _has_class(node: Any, class_name: str) -> bool:
    raw = str(node.get("class") or "") if hasattr(node, "get") else ""
    return class_name in raw.split()


def _is_skipped_node(node: Any, tag: str) -> bool:
    if not tag or tag in SKIPPED_TAGS:
        return True
    return tag == "ul" and _has_class(node, "code-snippet__line-index")


def _renderable_text_content(node: Any) -> str:
    pieces = [str(node.text or "")]
    for child in node:
        tag = _tag_name(child)
        if _is_skipped_node(child, tag):
            pass
        elif tag in {"pre", "code"}:
            pieces.append("".join(str(value) for value in child.itertext()))
        else:
            pieces.append(_renderable_text_content(child))
        pieces.append(str(child.tail or ""))
    return "".join(pieces)


def _renderable_image_urls(node: Any, article_url: str) -> list[str]:
    image_urls: list[str] = []
    for child in node:
        tag = _tag_name(child)
        if _is_skipped_node(child, tag):
            continue
        if tag == "img" and (source := _image_source(child, article_url)):
            image_urls.append(source)
        if tag not in {"pre", "code"}:
            image_urls.extend(_renderable_image_urls(child, article_url))
    return image_urls


def parse_article(raw_html: bytes, article_url: str) -> Article:
    source = raw_html.decode("utf-8", errors="replace")
    try:
        parser_cls = getattr(lxml_html, "HTMLParser", None)
        if parser_cls is not None:
            document = lxml_html.fromstring(
                raw_html,
                parser=parser_cls(encoding="utf-8"),
            )
        else:
            document = lxml_html.fromstring(raw_html)
    except (etree.ParserError, ValueError) as exc:
        detect_page_error(raw_html)
        raise FetchError("PARSE_FAILED", f"Could not parse article HTML: {exc}") from exc

    contents = document.xpath("//div[@id='js_content']")
    if not contents:
        detect_page_error(raw_html)
        raise FetchError("EMPTY_CONTENT", "No div#js_content article body was found.")
    content = contents[0]
    visible_text = _renderable_text_content(content)
    char_count = len(re.sub(r"\s+", "", visible_text))
    image_urls = _renderable_image_urls(content, article_url)
    if char_count == 0 and not image_urls:
        detect_page_error(raw_html)
        raise FetchError("EMPTY_CONTENT", "The div#js_content article body is empty.")

    title = _meta_content(document, "og:title")
    if not title:
        title_values = document.xpath(
            "//h1[@id='activity-name']//*[contains("
            "concat(' ', normalize-space(@class), ' '), ' js_title_inner ')]//text()"
        )
        title = "".join(str(value) for value in title_values).strip()
    if not title:
        title_values = document.xpath("//h1[@id='activity-name']//text()")
        title = "".join(str(value) for value in title_values).strip()

    account = _extract_account(source, document)
    timestamp = _extract_timestamp(source)
    missing = [
        name
        for name, value in (
            ("title", title),
            ("account", account),
            ("publish timestamp", timestamp),
        )
        if not value
    ]
    if missing:
        raise FetchError(
            "PARSE_FAILED",
            f"Missing required article metadata: {', '.join(missing)}.",
        )

    try:
        publish_time = datetime.fromtimestamp(
            int(timestamp),
            tz=CHINA_STANDARD_TIME,
        ).isoformat(timespec="seconds")
    except (OSError, OverflowError, ValueError) as exc:
        raise FetchError("PARSE_FAILED", f"Invalid publish timestamp: {timestamp}.") from exc

    return Article(
        title=title,
        account=account,
        summary=_meta_content(document, "og:description"),
        cover_url=_meta_content(document, "og:image"),
        publish_timestamp=int(timestamp),
        publish_time=publish_time,
        char_count=char_count,
        image_urls=image_urls,
        content=content,
    )


def _escape_plain_line_markers(value: str) -> str:
    lines: list[str] = []
    for line in value.splitlines(keepends=True) or [value]:
        body = line.rstrip("\r\n")
        ending = line[len(body) :]
        if re.fullmatch(r"\s*(?:-\s*){3,}", body):
            body = body.replace("-", r"\-")
        elif re.fullmatch(r"\s*={3,}\s*", body):
            body = body.replace("=", r"\=")
        body = re.sub(r"^(\s*)([-+])(?=\s)", r"\1\\\2", body)
        body = re.sub(r"^(\s*)(\d+)([.)])(?=\s)", r"\1\2\\\3", body)
        lines.append(body + ending)
    return "".join(lines)


def _plain_text(value: str | None) -> str:
    if not value:
        return ""
    normalized = re.sub(r"\s+", " ", value.replace("\xa0", " "))
    escaped = normalized.replace("\\", "\\\\")
    escaped = re.sub(r"([`*_\[\]<>#~])", r"\\\1", escaped)
    return _escape_plain_line_markers(escaped)


def _markdown_destination(value: str) -> str:
    return quote(value, safe=MARKDOWN_DESTINATION_SAFE)


def _integer_attribute(node: Any, name: str, default: int) -> int:
    value = node.get(name)
    if value is None:
        return default
    try:
        return int(str(value).strip())
    except ValueError:
        return default


def _split_boundary_whitespace(value: str) -> tuple[str, str, str]:
    match = re.fullmatch(r"(\s*)(.*?)(\s*)", value, flags=re.DOTALL)
    if not match:
        return "", value, ""
    return match.group(1), match.group(2), match.group(3)


def _wrap_inline(content: str, opening: str, closing: str) -> str:
    leading, core, trailing = _split_boundary_whitespace(content)
    if not core:
        return content
    return f"{leading}{opening}{core}{closing}{trailing}"


class MarkdownConverter:
    """Small, purpose-built converter for common WeChat article markup."""

    def __init__(self, asset_map: dict[str, str], article_url: str = "") -> None:
        self.asset_map = asset_map
        self.article_url = article_url

    def convert(self, root: Any) -> str:
        rendered = self._render_children(root)
        return self._cleanup(rendered)

    def _render_children(self, node: Any) -> str:
        pieces: list[str] = []
        inline_pieces = [_plain_text(node.text)]

        def flush_inline() -> None:
            if inline_pieces:
                pieces.append(
                    _escape_plain_line_markers("".join(inline_pieces))
                )
                inline_pieces.clear()

        for child in node:
            rendered = self._render_node(child)
            if _tag_name(child) in STRUCTURAL_TAGS:
                flush_inline()
                pieces.append(rendered)
            else:
                inline_pieces.append(rendered)
            inline_pieces.append(_plain_text(child.tail))
        flush_inline()
        return "".join(pieces)

    def _render_node(self, node: Any) -> str:
        tag = _tag_name(node)
        if _is_skipped_node(node, tag):
            return ""
        if tag == "img":
            return self._render_image(node)
        if tag == "br":
            return "\ue000BR\ue001"
        if tag == "hr":
            return "\n\n---\n\n"
        if tag == "pre":
            return self._render_pre(node)
        if tag == "table":
            return self._render_table(node)
        if tag in {"ul", "ol"}:
            return self._render_list(node, ordered=tag == "ol")

        content = self._render_children(node)
        stripped = content.strip()
        if tag in {"h1", "h2", "h3", "h4", "h5", "h6"}:
            level = int(tag[1])
            heading_parts = [
                part.strip()
                for part in re.split(r"(?:\ue000BR\ue001|[\r\n])+", stripped)
                if part.strip()
            ]
            heading_text = " ".join(heading_parts)
            return f"\n\n{'#' * level} {heading_text}\n\n" if heading_text else ""
        if tag == "p":
            return f"\n\n{stripped}\n\n" if stripped else "\n\n"
        if tag in BLOCK_TAGS:
            return f"\n\n{stripped}\n\n" if stripped else ""
        if tag in {"strong", "b"}:
            return _wrap_inline(content, "**", "**")
        if tag in {"em", "i"}:
            return _wrap_inline(content, "*", "*")
        if tag in {"del", "s", "strike"}:
            return _wrap_inline(content, "~~", "~~")
        if tag == "blockquote":
            normalized_quote = self._cleanup(stripped, finalize_breaks=False)
            lines = normalized_quote.splitlines()
            quoted = "\n".join(f"> {line}" if line else ">" for line in lines)
            return f"\n\n{quoted}\n\n" if quoted else ""
        if tag == "a":
            href = str(node.get("href") or "").strip()
            if not href or _is_unsafe_url(href):
                return content
            if self.article_url and not href.startswith("#"):
                target = _safe_urljoin(self.article_url, href)
                if not target:
                    return content
            else:
                target = href
            destination = _markdown_destination(target)
            leading, label, trailing = _split_boundary_whitespace(content)
            if not label:
                return f"[{_plain_text(href)}]({destination})"
            return f"{leading}[{label}]({destination}){trailing}"
        if tag == "code":
            return self._render_inline_code(node)
        if tag == "li":
            return stripped
        return content

    def _render_image(self, node: Any) -> str:
        source = _image_source(node, self.article_url)
        if not source:
            return ""
        target = self.asset_map.get(source, source)
        alt = _plain_text(str(node.get("alt") or "")).strip()
        return f"\n\n![{alt}]({_markdown_destination(target)})\n\n"

    def _extract_code_text(self, node: Any) -> str:
        if not hasattr(node, "__iter__"):
            return "".join(str(value) for value in node.itertext())
        pieces = [str(getattr(node, "text", None) or "")]
        for child in node:
            tag = _tag_name(child)
            if tag == "br":
                pieces.append("\n")
            elif tag and tag not in SKIPPED_TAGS:
                pieces.append(self._extract_code_text(child))
            pieces.append(str(getattr(child, "tail", None) or ""))
        return "".join(pieces)

    def _render_pre(self, node: Any) -> str:
        direct_code_children = (
            [child for child in node if _tag_name(child) == "code"]
            if hasattr(node, "__iter__")
            else []
        )
        if (
            len(direct_code_children) > 1
            and not (getattr(node, "text", None) or "").strip()
        ):
            raw_code = "\n".join(
                self._extract_code_text(child).rstrip("\r\n")
                for child in direct_code_children
            )
        else:
            raw_code = self._extract_code_text(node)
        code = raw_code.replace("\r\n", "\n").replace("\r", "\n").strip("\n")

        language = ""
        raw_lang = (
            str(node.get("data-lang") or "").strip()
            if hasattr(node, "get")
            else ""
        )
        if re.fullmatch(r"[A-Za-z0-9_+-]+", raw_lang):
            language = raw_lang
        if not language:
            candidates = list(node.xpath(".//code[1]")) + [node]
            for candidate in candidates:
                class_name = (
                    str(candidate.get("class") or "")
                    if hasattr(candidate, "get")
                    else ""
                )
                match = re.search(
                    r"(?:language-|lang-)([A-Za-z0-9_+-]+)",
                    class_name,
                )
                if match:
                    language = match.group(1)
                    break
        max_run = max((len(run) for run in re.findall(r"`+", code)), default=0)
        fence = "`" * max(3, max_run + 1)
        return f"\n\n{fence}{language}\n{code}\n{fence}\n\n"

    def _render_inline_code(self, node: Any) -> str:
        content = re.sub(r"[\r\n]+", " ", "".join(node.itertext()))
        leading, code, trailing = _split_boundary_whitespace(content)
        if not code:
            return content
        max_run = max((len(run) for run in re.findall(r"`+", code)), default=0)
        fence = "`" * max(1, max_run + 1)
        padding = " " if code.startswith("`") or code.endswith("`") else ""
        return f"{leading}{fence}{padding}{code}{padding}{fence}{trailing}"

    def _render_list(self, node: Any, *, ordered: bool) -> str:
        rows: list[str] = []
        items = [child for child in node if _tag_name(child) == "li"]
        next_number = _integer_attribute(node, "start", 1) if ordered else 1
        for item in items:
            body_parts: list[str] = []
            inline_parts = [_plain_text(item.text)]

            def flush_inline() -> None:
                if inline_parts:
                    body_parts.append(
                        _escape_plain_line_markers("".join(inline_parts))
                    )
                    inline_parts.clear()

            for child in item:
                child_tag = _tag_name(child)
                if child_tag in {"ul", "ol"}:
                    flush_inline()
                    nested = self._render_list(
                        child,
                        ordered=child_tag == "ol",
                    ).strip("\n")
                    if nested:
                        body_parts.append(f"\n{nested}\n")
                elif child_tag in STRUCTURAL_TAGS:
                    flush_inline()
                    body_parts.append(self._render_node(child))
                else:
                    inline_parts.append(self._render_node(child))
                inline_parts.append(_plain_text(child.tail))
            flush_inline()
            body = self._cleanup("".join(body_parts), finalize_breaks=False).strip()
            if ordered:
                item_number = _integer_attribute(item, "value", next_number)
                marker = f"{item_number}. "
                next_number = item_number + 1
            else:
                marker = "- "
            continuation = " " * len(marker)
            body_lines = body.splitlines() or [""]
            rows.append(marker + body_lines[0])
            rows.extend(continuation + line for line in body_lines[1:])
        rendered_rows = "\n".join(rows)
        return f"\n\n{rendered_rows}\n\n" if rows else ""

    def _render_table(self, node: Any) -> str:
        rows: list[tuple[list[str], bool]] = []
        for row in node.xpath(".//tr"):
            cells = [
                cell
                for cell in row
                if _tag_name(cell) in {"th", "td"}
            ]
            if not cells:
                continue
            values: list[str] = []
            for cell in cells:
                value = self._render_children(cell)
                value = self._cleanup(value).strip().replace("|", r"\|")
                value = re.sub(r"\s*\n\s*", "<br>", value)
                values.append(value)
            rows.append((values, any(_tag_name(cell) == "th" for cell in cells)))
        if not rows:
            return ""

        width = max(len(values) for values, _ in rows)
        if len(rows) * width > MAX_TABLE_CELLS:
            raise FetchError(
                "PARSE_FAILED",
                f"Table exceeds the {MAX_TABLE_CELLS}-cell rendering limit.",
            )
        normalized = [values + [""] * (width - len(values)) for values, _ in rows]
        first_row_is_header = rows[0][1]
        header = normalized[0] if first_row_is_header else [""] * width
        data_rows = normalized[1:] if first_row_is_header else normalized
        lines = [
            "| " + " | ".join(header) + " |",
            "| " + " | ".join("---" for _ in range(width)) + " |",
        ]
        lines.extend("| " + " | ".join(values) + " |" for values in data_rows)
        rendered_lines = "\n".join(lines)
        return f"\n\n{rendered_lines}\n\n"

    def _cleanup(self, markdown: str, *, finalize_breaks: bool = True) -> str:
        markdown = markdown.replace("\r\n", "\n").replace("\r", "\n")
        markdown = markdown.replace("\ue000BR\ue001", "\ue000HARDBR\ue001\n")
        cleaned: list[str] = []
        blank = False
        in_fence = False
        fence_marker = ""
        fence_prefix = ""
        for raw_line in markdown.splitlines():
            fence_match = re.match(
                r"^(?P<prefix>\s*(?:>\s*)*)(?P<marker>`{3,})(?P<info>[^`]*)$",
                raw_line,
            )
            if fence_match:
                prefix = re.sub(r"\s+", "", fence_match.group("prefix"))
                marker = fence_match.group("marker")
                info = fence_match.group("info")
                if not in_fence:
                    in_fence = True
                    fence_marker = marker
                    fence_prefix = prefix
                    cleaned.append(raw_line.rstrip())
                    blank = False
                    continue
                if (
                    prefix == fence_prefix
                    and len(marker) >= len(fence_marker)
                    and not info.strip()
                ):
                    in_fence = False
                    fence_marker = ""
                    fence_prefix = ""
                    cleaned.append(raw_line.rstrip())
                    blank = False
                    continue
            if in_fence:
                cleaned.append(raw_line)
                continue

            line = raw_line.rstrip()
            if not line.strip():
                if cleaned and not blank:
                    cleaned.append("")
                blank = True
                continue
            if not re.match(
                r"^(?: {2,}\S|\s*(?:[-*+] |\d+\. |>|```|\|))",
                line,
            ):
                line = line.strip()
            cleaned.append(line)
            blank = False

        finalized: list[str] = []
        break_suffix = "  " if finalize_breaks else "\ue000HARDBR\ue001"
        total = len(cleaned)
        for idx, line in enumerate(cleaned):
            if "\ue000HARDBR\ue001" in line:
                has_next_content = (
                    idx + 1 < total
                    and bool(cleaned[idx + 1].replace("\ue000HARDBR\ue001", "").strip())
                )
                core = line.replace("\ue000HARDBR\ue001", "").rstrip()
                if core and core != ">" and has_next_content:
                    finalized.append(core + break_suffix)
                elif core:
                    finalized.append(core)
                elif finalized and finalized[-1] != "":
                    finalized.append("")
            else:
                finalized.append(line)
        return "\n".join(finalized).strip()


def _response_content_type(response: requests.Response) -> str:
    return response.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()


def _image_extension(response: requests.Response, url: str) -> str:
    content_type = _response_content_type(response)
    by_type = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/gif": ".gif",
        "image/webp": ".webp",
        "image/avif": ".avif",
        "image/svg+xml": ".svg",
        "image/bmp": ".bmp",
    }
    if content_type in by_type:
        return by_type[content_type]
    allowed_suffixes = {
        ".jpg",
        ".jpeg",
        ".png",
        ".gif",
        ".webp",
        ".avif",
        ".svg",
        ".bmp",
    }
    parsed = urlsplit(url)
    suffix = Path(parsed.path).suffix.lower()
    if suffix in allowed_suffixes:
        return ".jpg" if suffix == ".jpeg" else suffix
    wx_fmt = parse_qs(parsed.query).get("wx_fmt", [""])[0].strip().lower()
    if wx_fmt:
        fmt_suffix = f".{wx_fmt.lstrip('.')}"
        if fmt_suffix in allowed_suffixes:
            return ".jpg" if fmt_suffix == ".jpeg" else fmt_suffix
    return ".img"


def _is_reparse_link(path: Path) -> bool:
    return path.is_symlink() or (
        hasattr(path, "is_junction") and path.is_junction()
    )


def atomic_write_bytes(path: Path, data: bytes) -> None:
    if _is_reparse_link(path):
        raise OSError(f"Refusing to overwrite symlink or junction target: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    temporary = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    finally:
        if os.path.lexists(temporary):
            temporary.unlink()


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def invalidate_asset_cache(output_dir: Path) -> None:
    assets_dir = output_dir / "assets"
    if not os.path.lexists(assets_dir):
        return
    if _is_reparse_link(assets_dir) or not assets_dir.is_dir():
        assets_dir.unlink()
        return
    shutil.rmtree(assets_dir)


def download_assets(
    session: requests.Session,
    image_urls: list[str],
    assets_dir: Path,
    *,
    reuse_existing: bool,
) -> tuple[dict[str, str], list[str]]:
    if os.path.lexists(assets_dir) and (
        _is_reparse_link(assets_dir) or not assets_dir.is_dir()
    ):
        raise FetchError(
            "PARSE_FAILED",
            "Refusing to use a symlinked or non-directory assets path.",
        )
    assets_dir.mkdir(parents=True, exist_ok=True)
    asset_map: dict[str, str] = {}
    warnings: list[str] = []
    unique_urls = list(dict.fromkeys(image_urls))
    for index, url in enumerate(unique_urls, start=1):
        if reuse_existing:
            existing = [
                path
                for path in assets_dir.glob(f"{index:03d}.*")
                if not path.is_symlink()
                and path.is_file()
                and path.stat().st_size > 0
            ]
            if len(existing) == 1:
                asset_map[url] = f"assets/{existing[0].name}"
                continue

        response: requests.Response | None = None
        try:
            response, final_url = _request_asset_with_retries(session, url)
            if response.status_code != 200:
                raise FetchError(
                    "NETWORK",
                    f"Image request returned HTTP {response.status_code}.",
                )
            content_type = _response_content_type(response)
            if content_type and not content_type.startswith("image/"):
                raise FetchError(
                    "NETWORK",
                    f"Image request returned non-image Content-Type {content_type}.",
                )
            payload = _read_bounded_asset(response)
            extension = _image_extension(response, final_url)
            destination = assets_dir / f"{index:03d}{extension}"
            atomic_write_bytes(destination, payload)
            asset_map[url] = f"assets/{destination.name}"
        except (FetchError, requests.RequestException, OSError) as exc:
            warnings.append(f"Image download failed: {url} ({exc})")
        finally:
            if response is not None:
                response.close()
    return asset_map, warnings


def _yaml_scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def render_article_markdown(
    article: Article,
    result: dict[str, Any],
    source_url: str,
    asset_map: dict[str, str],
) -> str:
    frontmatter_fields = (
        "ok",
        "url",
        "sn",
        "title",
        "account",
        "summary",
        "cover_url",
        "publish_timestamp",
        "publish_time",
        "char_count",
        "image_count",
        "cached",
        "warnings",
    )
    lines = ["---"]
    for key in frontmatter_fields:
        lines.append(f"{key}: {_yaml_scalar(result[key])}")
        if key == "url":
            lines.append(f"source_url: {_yaml_scalar(source_url)}")
    lines.append("---")
    body = MarkdownConverter(asset_map, source_url).convert(article.content)
    lines.extend(["", body, "", f"原文链接：{source_url}", ""])
    return "\n".join(lines)


def build_success(
    *,
    url: str,
    sn: str,
    article: Article,
    markdown_path: Path,
    raw_html_path: Path,
    assets_dir: Path | None,
    cached: bool,
    warnings: list[str],
) -> dict[str, Any]:
    return {
        "ok": True,
        "url": url,
        "sn": sn,
        "title": article.title,
        "account": article.account,
        "summary": article.summary,
        "cover_url": article.cover_url,
        "publish_timestamp": article.publish_timestamp,
        "publish_time": article.publish_time,
        "char_count": article.char_count,
        "image_count": len(article.image_urls),
        "markdown_path": str(markdown_path),
        "raw_html_path": str(raw_html_path),
        "assets_dir": str(assets_dir) if assets_dir is not None else None,
        "cached": cached,
        "warnings": warnings,
    }


def _cached_markdown_matches_sn(markdown_path: Path, sn: str) -> bool:
    try:
        lines = markdown_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return False
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        if line.strip() == "---":
            return False
        key, separator, raw_value = line.partition(":")
        if separator and key.strip() == "sn":
            try:
                cached_sn = json.loads(raw_value.strip())
            except (json.JSONDecodeError, TypeError):
                return False
            return isinstance(cached_sn, str) and cached_sn == sn
    return False


def run(args: argparse.Namespace) -> dict[str, Any]:
    original_url = args.url
    sn = parse_sn(original_url)
    output_dir = choose_output_dir(sn, args.out)
    raw_html_path = output_dir / "raw.html"
    markdown_path = output_dir / "article.md"
    cache_hit = (
        not args.refresh
        and raw_html_path.is_file()
        and markdown_path.is_file()
        and _cached_markdown_matches_sn(markdown_path, sn)
    )

    session: requests.Session | None = None
    try:
        if cache_hit:
            try:
                raw_html = raw_html_path.read_bytes()
            except OSError as exc:
                raise FetchError("PARSE_FAILED", f"Could not read cached HTML: {exc}") from exc
        else:
            session = make_session()
            raw_html = fetch_html(session, original_url)

        article = parse_article(raw_html, original_url)
        if not cache_hit:
            try:
                if os.path.lexists(markdown_path):
                    markdown_path.unlink()
                invalidate_asset_cache(output_dir)
                atomic_write_bytes(raw_html_path, raw_html)
            except OSError as exc:
                raise FetchError(
                    "PARSE_FAILED",
                    f"Could not publish refreshed article cache: {exc}",
                ) from exc

        assets_dir: Path | None = None
        asset_map: dict[str, str] = {}
        warnings: list[str] = []
        if args.assets:
            assets_dir = output_dir / "assets"
            if session is None:
                session = make_session()
            asset_map, warnings = download_assets(
                session,
                article.image_urls,
                assets_dir,
                reuse_existing=cache_hit,
            )

        result = build_success(
            url=original_url,
            sn=sn,
            article=article,
            markdown_path=markdown_path,
            raw_html_path=raw_html_path,
            assets_dir=assets_dir,
            cached=cache_hit,
            warnings=warnings,
        )
        markdown = render_article_markdown(
            article,
            result,
            original_url,
            asset_map,
        )
        try:
            atomic_write_text(markdown_path, markdown)
        except OSError as exc:
            raise FetchError("PARSE_FAILED", f"Could not write Markdown: {exc}") from exc
        return result
    finally:
        if session is not None:
            session.close()


def emit_json(payload: dict[str, Any]) -> None:
    encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    binary_stdout = getattr(sys.stdout, "buffer", None)
    if binary_stdout is not None:
        binary_stdout.write(encoded)
        binary_stdout.flush()
        return
    sys.stdout.write(encoded.decode("utf-8"))
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    url = ""
    try:
        args = parse_args(argv)
        url = args.url
        emit_json(run(args))
        return 0
    except FetchError as exc:
        emit_json(
            {
                "ok": False,
                "error_code": exc.code,
                "message": exc.message,
                "url": url,
            }
        )
        return 1
    except Exception as exc:
        print(f"Unexpected parser failure: {exc}", file=sys.stderr)
        emit_json(
            {
                "ok": False,
                "error_code": "PARSE_FAILED",
                "message": str(exc),
                "url": url,
            }
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
