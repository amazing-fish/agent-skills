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
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import textwrap
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urljoin, urlsplit

def _is_missing_target_module(exc: ImportError, target: str) -> bool:
    if not isinstance(exc, ModuleNotFoundError):
        return False
    missing_name = exc.name or ""
    return missing_name == target or missing_name.startswith(f"{target}.")


_DEPENDENCY_IMPORT_ERRORS: dict[str, tuple[bool, str]] = {}

try:
    import requests
except ImportError as exc:
    requests = None  # type: ignore[assignment]
    _DEPENDENCY_IMPORT_ERRORS["requests"] = (
        _is_missing_target_module(exc, "requests"),
        str(exc),
    )

try:
    from lxml import etree
    from lxml import html as lxml_html
except ImportError as exc:
    etree = None  # type: ignore[assignment]
    lxml_html = None  # type: ignore[assignment]
    _DEPENDENCY_IMPORT_ERRORS["lxml"] = (
        _is_missing_target_module(exc, "lxml"),
        str(exc),
    )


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
ASSET_DOWNLOAD_WORKERS = 4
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
LINE_MARKER_BLOCK_TAGS = BLOCK_TAGS | {"p", "blockquote", "li"}
CODE_LINE_BLOCK_TAGS = BLOCK_TAGS | {
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "li",
    "p",
    "pre",
}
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
CODE_MONOSPACE_FONT_RE = re.compile(
    r"font-family\s*:[^;]*(?:"
    r"monospace|consolas|menlo|monaco|courier|sf\s*mono|fira\s*code|"
    r"jetbrains\s*mono|source\s*code\s*pro|ubuntu\s*mono|dejavu\s*sans\s*mono|"
    r"roboto\s*mono|lucida\s*console|inconsolata|cascadia|liberation\s*mono|"
    r"andale\s*mono|droid\s*sans\s*mono|pt\s*mono|noto\s*sans\s*mono|"
    r"operator\s*mono|hack"
    r")",
    re.IGNORECASE,
)
CODE_WHITESPACE_PRE_RE = re.compile(
    r"white-space\s*:\s*(?:pre|pre-wrap|pre-line|break-spaces)\b",
    re.IGNORECASE,
)
CODE_WHITESPACE_NOWRAP_RE = re.compile(
    r"white-space\s*:\s*nowrap\b",
    re.IGNORECASE,
)
CODE_CLASS_TOKEN_RE = re.compile(
    r"^(?:hljs(?:-[A-Za-z0-9_-]+)?|highlight|code-snippet(?:__[A-Za-z0-9_-]+)?|"
    r"prism|language-[A-Za-z0-9_+-]+|lang-[A-Za-z0-9_+-]+|code-block|codeblock|"
    r"sourceCode|prettyprint|shiki|rouge|blob-code(?:-[A-Za-z0-9_-]+)?)$",
    re.IGNORECASE,
)
GUTTER_CLASS_TOKEN_RE = re.compile(
    r"^(?:gutter|linenos|line-numbers|hljs-ln-numbers|"
    r"code-snippet__line-index|blob-num)$",
    re.IGNORECASE,
)
_WHITESPACE_RE = re.compile(r"\s+")
_MD_ESCAPE_RE = re.compile(r"([`*_\[\]<>#~])")
_DASH_SPACED_RULE_RE = re.compile(r"\s*(?:-\s*){3,}")
_DASH_RULE_RE = re.compile(r"\s*-+\s*")
_EQ_RULE_RE = re.compile(r"\s*=+\s*")
_LIST_BULLET_RE = re.compile(r"^(\s*)([-+])(?=\s)")
_LIST_ORDERED_RE = re.compile(r"^(\s*)(\d+)([.)])(?=\s)")
_BOUNDARY_WS_RE = re.compile(r"(\s*)(.*?)(\s*)", re.DOTALL)
_HTML_FMT_WS_RE = re.compile(r"[ \t\r\n]+")
_BACKTICK_RUN_RE = re.compile(r"`+")
_CODE_LANG_VALUE_RE = re.compile(r"[A-Za-z0-9_+-]+")
_CODE_LANG_CLASS_RE = re.compile(r"(?:language-|lang-)([A-Za-z0-9_+-]+)")
_HEADING_BREAK_RE = re.compile(r"(?:\ue000BR\ue001|[\r\n])+")
_INLINE_CODE_NL_RE = re.compile(r"[\r\n]+")
_DIGITS_RE = re.compile(r"\d+")
_TABLE_NEWLINE_RE = re.compile(r"\s*\n\s*")
_FENCE_LINE_RE = re.compile(
    r"^(?P<prefix>\s*(?:>\s*)*)(?P<marker>`{3,})(?P<info>[^`]*)$"
)
_INDENT_PRESERVE_RE = re.compile(r"^(?: {2,}\S|\s*(?:[-*+] |\d+\. |>|```|\|))")
_ACCOUNT_VAR_NICKNAME_KEY_RE = re.compile(r"var\s+nickname\s*=\s*htmlDecode\(\s*")
_ACCOUNT_JSDECODE_KEY_RE = re.compile(r"nick_name\s*:\s*JsDecode\(\s*")
_ACCOUNT_QUOTED_KEY_PREFIX_RE = re.compile(r"nick_name([\"'])\s*:\s*")
_JS_STRING_CALL_ARG_RE = re.compile(
    r"([\"'])((?:\\.|(?!\1)[^\\])*)\1\s*\)",
    re.DOTALL,
)
_JS_STRING_LITERAL_RE = re.compile(
    r"([\"'])((?:\\.|(?!\1)[^\\])*)\1",
    re.DOTALL,
)
_TIMESTAMP_VAR_CT_RE = re.compile(r"var\s+ct\s*=\s*[\"']?(\d{9,12})[\"']?")
_TIMESTAMP_JSDECODE_RE = re.compile(
    r"create_time\s*[:=]\s*JsDecode\(\s*[\"'](\d{9,12})[\"']\s*\)"
)
_TIMESTAMP_PLAIN_RE = re.compile(
    r"create_time[\"']?\s*[:=]\s*[\"']?(\d{9,12})[\"']?"
)


class FetchError(Exception):
    """A contract-level failure safe to expose to downstream callers."""

    def __init__(self, code: str, message: str) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown error code: {code}")
        super().__init__(message)
        self.code = code
        self.message = message


def _ensure_runtime_dependencies() -> None:
    missing: list[str] = []
    failed: list[str] = []
    for name, unavailable in (
        ("requests", requests is None),
        ("lxml", etree is None or lxml_html is None),
    ):
        if not unavailable:
            continue
        recorded = _DEPENDENCY_IMPORT_ERRORS.get(name)
        if recorded is None or recorded[0]:
            missing.append(name)
        else:
            failed.append(f"{name} ({recorded[1]})")

    if not missing and not failed:
        return

    parts: list[str] = []
    if missing:
        joined = ", ".join(missing)
        install_args = " ".join(missing)
        parts.append(
            f"Missing required Python dependencies: {joined}. "
            f"Install them with: python -m pip install {install_args}"
        )
    if failed:
        parts.append(
            f"Failed to import required Python dependencies: {'; '.join(failed)}."
        )
    raise FetchError("PARSE_FAILED", " ".join(parts))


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


def _default_cache_root() -> Path:
    override = os.environ.get("MP_ARTICLE_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
        base = (
            Path(local_app_data).expanduser()
            if local_app_data
            else Path.home() / "AppData" / "Local"
        )
        return base / "mp-article-cache"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "mp-article-cache"

    xdg_cache = os.environ.get("XDG_CACHE_HOME", "").strip()
    xdg_path = Path(xdg_cache) if xdg_cache else None
    base = (
        xdg_path
        if xdg_path is not None and xdg_path.is_absolute()
        else Path.home() / ".cache"
    )
    return base / "mp-article-cache"


def choose_output_dir(sn: str, explicit_out: Path | None) -> Path:
    if explicit_out is None:
        output_dir = _default_cache_root() / sn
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


def _is_word_char(ch: str) -> bool:
    return ch == "_" or ch == "$" or ch.isalnum()


def _has_leading_word_boundary(source: str, start: int) -> bool:
    return start == 0 or not _is_word_char(source[start - 1])


def _extract_account(source: str, document: Any | None = None) -> str:
    for key_pattern in (_ACCOUNT_VAR_NICKNAME_KEY_RE, _ACCOUNT_JSDECODE_KEY_RE):
        for key_match in key_pattern.finditer(source):
            if not _has_leading_word_boundary(source, key_match.start()):
                continue
            value_match = _JS_STRING_CALL_ARG_RE.match(source, key_match.end())
            if value_match is None:
                continue
            decoded = _decode_js_string(value_match.group(2))
            if decoded:
                return decoded
            break
    for key_match in _ACCOUNT_QUOTED_KEY_PREFIX_RE.finditer(source):
        start = key_match.start()
        if start == 0 or source[start - 1] != key_match.group(1):
            continue
        if start > 1 and _is_word_char(source[start - 2]):
            continue
        value_match = _JS_STRING_LITERAL_RE.match(source, key_match.end())
        if value_match is None:
            continue
        decoded = _decode_js_string(value_match.group(2))
        if decoded:
            return decoded
        break
    if document is not None and hasattr(document, "xpath"):
        values = document.xpath("//*[@id='js_name']//text()")
        fallback = "".join(str(value) for value in values).strip()
        if fallback:
            return fallback
    return ""


def _extract_timestamp(source: str) -> int | None:
    for pattern, check_boundary in (
        (_TIMESTAMP_VAR_CT_RE, True),
        (_TIMESTAMP_JSDECODE_RE, True),
        (_TIMESTAMP_PLAIN_RE, False),
    ):
        for match in pattern.finditer(source):
            start = match.start()
            if check_boundary:
                if not _has_leading_word_boundary(source, start):
                    continue
            elif start > 0 and source[start - 1] not in "\"'" and _is_word_char(source[start - 1]):
                continue
            try:
                return int(match.group(1))
            except ValueError:
                continue
    return None


def _is_unsafe_url(value: str) -> bool:
    compact = _WHITESPACE_RE.sub("", value).lower()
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


def _renderable_text_content(
    node: Any,
    skipped_nodes: set[Any] | None = None,
) -> str:
    pieces = [str(node.text or "")]
    for child in node:
        tag = _tag_name(child)
        if _is_skipped_node(child, tag) or (
            skipped_nodes is not None and child in skipped_nodes
        ):
            pass
        elif tag in {"pre", "code"}:
            pieces.append("".join(str(value) for value in child.itertext()))
        elif tag == "table":
            gutter_nodes = _code_table_gutter_nodes(child)
            if gutter_nodes:
                child_skipped = (
                    gutter_nodes
                    if skipped_nodes is None
                    else skipped_nodes | gutter_nodes
                )
                pieces.append(_renderable_text_content(child, child_skipped))
            else:
                pieces.append(_renderable_text_content(child, skipped_nodes))
        else:
            pieces.append(_renderable_text_content(child, skipped_nodes))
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
    char_count = len(_WHITESPACE_RE.sub("", visible_text))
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
    parts = value.split("\ue000BR\ue001")
    escaped_parts: list[str] = []
    for part in parts:
        lines: list[str] = []
        for line in part.splitlines(keepends=True) or [part]:
            body = line.rstrip("\r\n")
            ending = line[len(body) :]
            if _DASH_SPACED_RULE_RE.fullmatch(body) or _DASH_RULE_RE.fullmatch(body):
                body = body.replace("-", r"\-")
            elif _EQ_RULE_RE.fullmatch(body):
                body = body.replace("=", r"\=")
            body = _LIST_BULLET_RE.sub(r"\1\\\2", body)
            body = _LIST_ORDERED_RE.sub(r"\1\2\\\3", body)
            lines.append(body + ending)
        escaped_parts.append("".join(lines))
    return "\ue000BR\ue001".join(escaped_parts)


def _plain_text(
    value: str | None,
    *,
    escape_line_markers: bool = True,
) -> str:
    if not value:
        return ""
    normalized = _WHITESPACE_RE.sub(" ", value.replace("\xa0", " "))
    escaped = normalized.replace("\\", "\\\\")
    escaped = _MD_ESCAPE_RE.sub(r"\\\1", escaped)
    if escape_line_markers:
        return _escape_plain_line_markers(escaped)
    return escaped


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
    match = _BOUNDARY_WS_RE.fullmatch(value)
    if not match:
        return "", value, ""
    return match.group(1), match.group(2), match.group(3)


def _wrap_inline(content: str, opening: str, closing: str) -> str:
    leading, core, trailing = _split_boundary_whitespace(content)
    if not core:
        return content
    return f"{leading}{opening}{core}{closing}{trailing}"


def _node_attr(node: Any, name: str) -> str:
    if not hasattr(node, "get"):
        return ""
    value = node.get(name)
    return "" if value is None else str(value)


def _node_has_attr(node: Any, name: str) -> bool:
    return hasattr(node, "get") and node.get(name) is not None


def _walk_elements(node: Any):
    yield node
    if not hasattr(node, "__iter__"):
        return
    for child in node:
        tag = _tag_name(child)
        if _is_skipped_node(child, tag):
            continue
        yield from _walk_elements(child)


def _walk_unique_elements(roots: tuple[Any, ...]):
    seen: set[Any] = set()

    def _visit(node: Any):
        if node in seen:
            return
        seen.add(node)
        yield node
        if not hasattr(node, "__iter__"):
            return
        for child in node:
            if child in seen:
                continue
            tag = _tag_name(child)
            if _is_skipped_node(child, tag):
                continue
            yield from _visit(child)

    for root in roots:
        if root is not None:
            yield from _visit(root)


def _has_monospace_style(node: Any) -> bool:
    return bool(CODE_MONOSPACE_FONT_RE.search(_node_attr(node, "style")))


def _has_pre_ws(node: Any) -> bool:
    return bool(CODE_WHITESPACE_PRE_RE.search(_node_attr(node, "style")))


def _has_nowrap_or_pre_ws(node: Any) -> bool:
    if _node_has_attr(node, "nowrap"):
        return True
    style = _node_attr(node, "style")
    return bool(
        CODE_WHITESPACE_NOWRAP_RE.search(style)
        or CODE_WHITESPACE_PRE_RE.search(style)
    )


def _has_code_class(node: Any) -> bool:
    tokens = _node_attr(node, "class").split()
    return any(CODE_CLASS_TOKEN_RE.match(token) for token in tokens)


def _has_gutter_class(node: Any) -> bool:
    tokens = _node_attr(node, "class").split()
    return any(GUTTER_CLASS_TOKEN_RE.match(token) for token in tokens)


def _is_html_formatting_ws(text: str) -> bool:
    return ("\n" in text or "\r" in text) and bool(_HTML_FMT_WS_RE.fullmatch(text))


def _cell_contains_disqualifying_element(cell: Any) -> bool:
    for element in _walk_elements(cell):
        if element is cell:
            continue
        if _tag_name(element) in {"table", "img"}:
            return True
    return False


def _cell_is_wrapped_in_tag(cell: Any, target_tag: str) -> bool:
    found_target = False

    def _inspect(node: Any, *, inside_target: bool) -> bool:
        nonlocal found_target
        tag = _tag_name(node)
        now_inside = inside_target or (node is not cell and tag == target_tag)
        if now_inside and node is not cell and tag == target_tag:
            found_target = True
        text = str(getattr(node, "text", None) or "")
        if not now_inside and text.strip():
            return False
        if not hasattr(node, "__iter__"):
            return True
        for child in node:
            child_tag = _tag_name(child)
            if not _is_skipped_node(child, child_tag):
                if not _inspect(child, inside_target=now_inside):
                    return False
            tail = str(getattr(child, "tail", None) or "")
            if not now_inside and tail.strip():
                return False
        return True

    return _inspect(cell, inside_target=False) and found_target


def _cell_has_monospace_code_signal(
    cell: Any,
    *,
    inherited_monospace: bool = False,
    inherited_code_class: bool = False,
    allow_inline_code: bool = True,
) -> bool:
    if inherited_monospace or inherited_code_class:
        return True
    for element in _walk_elements(cell):
        tag = _tag_name(element)
        if tag == "pre":
            return True
        if _has_monospace_style(element) or _has_code_class(element):
            return True
    return allow_inline_code and _cell_is_wrapped_in_tag(cell, "code")


def _normalize_code_block(raw_code: str) -> str:
    text = raw_code.replace("\xa0", " ").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    end = len(lines)
    while end > start and not lines[end - 1].strip():
        end -= 1
    lines = lines[start:end]
    if not lines:
        return ""
    lines = ["" if not line.strip() else line for line in lines]
    return textwrap.dedent("\n".join(lines))


def _format_fenced_code(code: str, language: str = "") -> str:
    max_run = max((len(run) for run in _BACKTICK_RUN_RE.findall(code)), default=0)
    fence = "`" * max(3, max_run + 1)
    return f"\n\n{fence}{language}\n{code}\n{fence}\n\n"


def _detect_code_language(*roots: Any) -> str:
    best_priority = 3
    best_class_lang = ""
    for element in _walk_unique_elements(roots):
        raw_lang = _node_attr(element, "data-lang").strip()
        if raw_lang and _CODE_LANG_VALUE_RE.fullmatch(raw_lang):
            return raw_lang
        if best_priority > 0:
            class_name = _node_attr(element, "class")
            if class_name and ("language-" in class_name or "lang-" in class_name):
                match = _CODE_LANG_CLASS_RE.search(class_name)
                if match:
                    tag = _tag_name(element)
                    priority = 0 if tag == "code" else 1 if tag == "pre" else 2
                    if priority < best_priority:
                        best_priority = priority
                        best_class_lang = match.group(1)
    return best_class_lang


def _extract_code_fragment(
    node: Any,
    *,
    preserve_ws: bool = False,
) -> str:
    if not hasattr(node, "__iter__"):
        return "".join(str(value) for value in node.itertext()).replace(
            "\xa0",
            " ",
        )
    tag = _tag_name(node)
    node_preserve_ws = preserve_ws or tag == "pre" or _has_pre_ws(node)
    if tag == "pre":
        direct_code_children = [
            child for child in node if _tag_name(child) == "code"
        ]
        if (
            len(direct_code_children) > 1
            and not (getattr(node, "text", None) or "").strip()
        ):
            return "\n".join(
                _extract_code_fragment(
                    child,
                    preserve_ws=True,
                ).rstrip("\r\n")
                for child in direct_code_children
            )

    children = list(node)
    pieces: list[str] = []
    raw_text = str(getattr(node, "text", None) or "")
    if raw_text:
        if (
            not node_preserve_ws
            and children
            and _is_html_formatting_ws(raw_text)
        ):
            pass
        else:
            pieces.append(raw_text.replace("\xa0", " "))

    total_children = len(children)
    for idx, child in enumerate(children):
        child_tag = _tag_name(child)
        raw_tail = str(getattr(child, "tail", None) or "")
        is_last = idx == total_children - 1
        next_is_block = (
            not is_last
            and _tag_name(children[idx + 1]) in CODE_LINE_BLOCK_TAGS
        )

        if _is_skipped_node(child, child_tag):
            if raw_tail and not (
                not node_preserve_ws and _is_html_formatting_ws(raw_tail)
            ):
                pieces.append(raw_tail.replace("\xa0", " "))
            continue

        if child_tag == "br":
            pieces.append("\n")
            if raw_tail:
                if not node_preserve_ws and _is_html_formatting_ws(raw_tail):
                    pass
                elif not node_preserve_ws and raw_tail.startswith("\r\n"):
                    pieces.append(raw_tail[2:].replace("\xa0", " "))
                elif not node_preserve_ws and raw_tail.startswith("\n"):
                    pieces.append(raw_tail[1:].replace("\xa0", " "))
                else:
                    pieces.append(raw_tail.replace("\xa0", " "))
            continue

        if child_tag in CODE_LINE_BLOCK_TAGS:
            child_text = _extract_code_fragment(
                child,
                preserve_ws=node_preserve_ws,
            )
            if child_tag != "pre" and child_text == "\n":
                child_text = ""
            if pieces and not pieces[-1].endswith("\n"):
                pieces.append("\n")
            pieces.append(child_text)
            if not child_text.endswith("\n"):
                pieces.append("\n")
            if raw_tail and not (
                not node_preserve_ws and _is_html_formatting_ws(raw_tail)
            ):
                pieces.append(raw_tail.replace("\xa0", " "))
            continue

        pieces.append(
            _extract_code_fragment(
                child,
                preserve_ws=node_preserve_ws,
            )
        )
        if raw_tail:
            if not node_preserve_ws and _is_html_formatting_ws(raw_tail):
                if not is_last and not next_is_block:
                    pieces.append(" ")
            else:
                pieces.append(raw_tail.replace("\xa0", " "))

    return "".join(pieces)


def _extract_gutter_numbers(cell: Any) -> list[int] | None:
    if _cell_contains_disqualifying_element(cell):
        return None
    raw = _extract_code_fragment(cell, preserve_ws=False)
    tokens = [
        line.strip()
        for line in raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        if line.strip()
    ]
    if not tokens:
        for element in _walk_elements(cell):
            line_num = _node_attr(element, "data-line-number").strip()
            if line_num:
                tokens.append(line_num)
    if not tokens:
        return None
    if any(not _DIGITS_RE.fullmatch(token) for token in tokens):
        return None
    try:
        numbers = [int(token) for token in tokens]
    except ValueError:
        return None
    if numbers[0] < 1:
        return None
    expected = list(range(numbers[0], numbers[0] + len(numbers)))
    if numbers != expected:
        return None
    return numbers


def _classify_code_table(
    table: Any,
    raw_rows: list[tuple[Any, list[Any]]],
    *,
    extract_output: bool = True,
) -> tuple[str, str, set[Any]] | None:
    table_monospace = _has_monospace_style(table)
    table_code_class = _has_code_class(table)
    table_pre_ws = _has_pre_ws(table)
    table_nowrap_or_pre = _has_nowrap_or_pre_ws(table)

    # Category C: single-cell <pre> or nowrap/pre monospace code block
    if len(raw_rows) == 1 and len(raw_rows[0][1]) == 1:
        if not extract_output:
            return None
        row_node, cells = raw_rows[0]
        cell = cells[0]
        if _cell_contains_disqualifying_element(cell):
            return None
        row_monospace = table_monospace or _has_monospace_style(row_node)
        row_code_class = table_code_class or _has_code_class(row_node)
        row_pre_ws = table_pre_ws or _has_pre_ws(row_node)
        row_nowrap_or_pre = table_nowrap_or_pre or _has_nowrap_or_pre_ws(
            row_node
        )
        wrapped_pre = _cell_is_wrapped_in_tag(cell, "pre")
        has_nowrap_signal = row_nowrap_or_pre or any(
            _has_nowrap_or_pre_ws(el) for el in _walk_elements(cell)
        )
        has_mono_signal = _cell_has_monospace_code_signal(
            cell,
            inherited_monospace=row_monospace,
            inherited_code_class=row_code_class,
        )
        if not (wrapped_pre or (has_nowrap_signal and has_mono_signal)):
            return None
        raw_code = _extract_code_fragment(cell, preserve_ws=row_pre_ws)
        code = _normalize_code_block(raw_code)
        language = _detect_code_language(cell, row_node, table) if code else ""
        return code, language, set()

    # Category A: single-row two-column line-number gutter + monospace code
    if len(raw_rows) == 1 and len(raw_rows[0][1]) == 2:
        row_node, cells = raw_rows[0]
        left_cell, right_cell = cells
        gutter_nums = _extract_gutter_numbers(left_cell)
        if gutter_nums is None or _cell_contains_disqualifying_element(
            right_cell
        ):
            return None
        row_monospace = table_monospace or _has_monospace_style(row_node)
        row_code_class = table_code_class or _has_code_class(row_node)
        row_pre_ws = table_pre_ws or _has_pre_ws(row_node)
        has_code_signal = (
            _cell_has_monospace_code_signal(
                right_cell,
                inherited_monospace=row_monospace,
                inherited_code_class=row_code_class,
                allow_inline_code=len(gutter_nums) >= 2,
            )
            or row_pre_ws
            or any(_has_pre_ws(el) for el in _walk_elements(right_cell))
            or any(_has_gutter_class(el) for el in _walk_elements(left_cell))
        )
        if not has_code_signal:
            return None
        gutter_nodes: set[Any] = {left_cell}
        if not extract_output:
            return "", "", gutter_nodes
        raw_code = _extract_code_fragment(right_cell, preserve_ws=row_pre_ws)
        code = _normalize_code_block(raw_code)
        language = (
            _detect_code_language(right_cell, row_node, table) if code else ""
        )
        return code, language, gutter_nodes

    # Category B: multi-row two-column per-line number + monospace code
    if len(raw_rows) >= 2 and all(len(cells) == 2 for _, cells in raw_rows):
        line_numbers: list[int] = []
        code_cells: list[tuple[Any, Any, Any]] = []
        for row_node, cells in raw_rows:
            left_cell, right_cell = cells
            gutter_nums = _extract_gutter_numbers(left_cell)
            if gutter_nums is None or len(gutter_nums) != 1:
                return None
            if _cell_contains_disqualifying_element(right_cell):
                return None
            line_numbers.append(gutter_nums[0])
            code_cells.append((row_node, left_cell, right_cell))

        expected = list(
            range(line_numbers[0], line_numbers[0] + len(line_numbers))
        )
        if line_numbers != expected:
            return None

        has_table_signal = (
            table_monospace
            or table_code_class
            or table_pre_ws
            or any(
                _has_gutter_class(el)
                for _, left_cell, _ in code_cells
                for el in _walk_elements(left_cell)
            )
        )
        extracted_lines: list[str] = []
        non_empty_rows = 0
        explicit_signal_rows = 0
        for row_node, _, right_cell in code_cells:
            row_monospace = table_monospace or _has_monospace_style(row_node)
            row_code_class = table_code_class or _has_code_class(row_node)
            row_pre_ws = table_pre_ws or _has_pre_ws(row_node)
            line_text = _extract_code_fragment(
                right_cell,
                preserve_ws=row_pre_ws,
            )
            if line_text.endswith("\n") and line_text.count("\n") == 1:
                line_text = line_text[:-1]
            extracted_lines.append(line_text)
            if line_text.strip():
                non_empty_rows += 1
                if (
                    has_table_signal
                    or _cell_has_monospace_code_signal(
                        right_cell,
                        inherited_monospace=row_monospace,
                        inherited_code_class=row_code_class,
                        allow_inline_code=False,
                    )
                    or row_pre_ws
                    or any(
                        _has_pre_ws(el) for el in _walk_elements(right_cell)
                    )
                ):
                    explicit_signal_rows += 1

        if not has_table_signal:
            if non_empty_rows == 0:
                return None
            min_explicit_rows = (
                1
                if non_empty_rows == 1
                else max(2, (non_empty_rows * 2 + 2) // 3)
            )
            if explicit_signal_rows < min_explicit_rows:
                return None

        gutter_nodes = {left_cell for _, left_cell, _ in code_cells}
        if not extract_output:
            return "", "", gutter_nodes
        code = _normalize_code_block("\n".join(extracted_lines))
        language = (
            _detect_code_language(
                *(right_cell for _, _, right_cell in code_cells),
                table,
            )
            if code
            else ""
        )
        return code, language, gutter_nodes

    return None


def _own_table_rows(table: Any) -> list[Any]:
    if not hasattr(table, "__iter__"):
        return list(table.xpath(".//tr")) if hasattr(table, "xpath") else []
    rows: list[Any] = []
    for child in table:
        tag = _tag_name(child)
        if tag == "tr":
            rows.append(child)
        elif tag in {"thead", "tbody", "tfoot"} and hasattr(child, "__iter__"):
            rows.extend(
                grandchild
                for grandchild in child
                if _tag_name(grandchild) == "tr"
            )
    return rows


def _code_table_gutter_nodes(table: Any) -> set[Any]:
    rows = _own_table_rows(table)
    if not rows:
        return set()
    raw_rows: list[tuple[Any, list[Any]]] = []
    width = 0
    for row in rows:
        cells = [cell for cell in row if _tag_name(cell) in {"th", "td"}]
        if not cells:
            continue
        if any(_tag_name(cell) == "th" for cell in cells):
            return set()
        width = max(width, len(cells))
        raw_rows.append((row, cells))
    if not raw_rows or width != 2 or len(raw_rows) * width > MAX_TABLE_CELLS:
        return set()
    classified = _classify_code_table(table, raw_rows, extract_output=False)
    return classified[2] if classified is not None else set()


class MarkdownConverter:
    """Small, purpose-built converter for common WeChat article markup."""

    def __init__(self, asset_map: dict[str, str], article_url: str = "") -> None:
        self.asset_map = asset_map
        self.article_url = article_url

    def convert(self, root: Any) -> str:
        rendered = self._render_children(root, escape_line_markers=True)
        return self._cleanup(rendered)

    def _render_children(
        self,
        node: Any,
        *,
        escape_line_markers: bool | None = None,
    ) -> str:
        if escape_line_markers is None:
            escape_line_markers = _tag_name(node) in LINE_MARKER_BLOCK_TAGS
        pieces: list[str] = []
        inline_pieces = [_plain_text(node.text, escape_line_markers=False)]

        def flush_inline() -> None:
            if inline_pieces:
                joined = "".join(inline_pieces)
                pieces.append(
                    _escape_plain_line_markers(joined)
                    if escape_line_markers
                    else joined
                )
                inline_pieces.clear()

        for child in node:
            rendered = self._render_node(child)
            if _tag_name(child) in STRUCTURAL_TAGS:
                flush_inline()
                pieces.append(rendered)
            else:
                inline_pieces.append(rendered)
            inline_pieces.append(
                _plain_text(child.tail, escape_line_markers=False)
            )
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
                for part in _HEADING_BREAK_RE.split(stripped)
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
                return (
                    f"[{_plain_text(href, escape_line_markers=False)}]"
                    f"({destination})"
                )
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
        alt = _plain_text(
            str(node.get("alt") or ""),
            escape_line_markers=False,
        ).strip()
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

    def _try_render_code_table(
        self,
        table: Any,
        raw_rows: list[tuple[Any, list[Any]]],
    ) -> str | None:
        classified = _classify_code_table(table, raw_rows, extract_output=True)
        if classified is None:
            return None
        code, language, _ = classified
        if not code:
            return ""
        return _format_fenced_code(code, language)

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
        if raw_lang and _CODE_LANG_VALUE_RE.fullmatch(raw_lang):
            language = raw_lang
        if not language:
            candidates = list(node.xpath(".//code[1]")) + [node]
            for candidate in candidates:
                class_name = (
                    str(candidate.get("class") or "")
                    if hasattr(candidate, "get")
                    else ""
                )
                match = _CODE_LANG_CLASS_RE.search(class_name)
                if match:
                    language = match.group(1)
                    break
        return _format_fenced_code(code, language)

    def _render_inline_code(self, node: Any) -> str:
        content = _INLINE_CODE_NL_RE.sub(" ", "".join(node.itertext()))
        leading, code, trailing = _split_boundary_whitespace(content)
        if not code:
            return content
        max_run = max((len(run) for run in _BACKTICK_RUN_RE.findall(code)), default=0)
        fence = "`" * max(1, max_run + 1)
        padding = " " if code.startswith("`") or code.endswith("`") else ""
        return f"{leading}{fence}{padding}{code}{padding}{fence}{trailing}"

    def _render_list(self, node: Any, *, ordered: bool) -> str:
        rows: list[str] = []
        items = [child for child in node if _tag_name(child) == "li"]
        next_number = _integer_attribute(node, "start", 1) if ordered else 1
        for item in items:
            body_parts: list[str] = []
            inline_parts = [_plain_text(item.text, escape_line_markers=False)]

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
                inline_parts.append(
                    _plain_text(child.tail, escape_line_markers=False)
                )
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
        raw_rows: list[tuple[Any, list[Any]]] = []
        has_th = False
        width = 0
        for row in _own_table_rows(node):
            cells = [
                cell
                for cell in row
                if _tag_name(cell) in {"th", "td"}
            ]
            if not cells:
                continue
            if any(_tag_name(cell) == "th" for cell in cells):
                has_th = True
            width = max(width, len(cells))
            raw_rows.append((row, cells))
        if not raw_rows:
            return ""

        if len(raw_rows) * width > MAX_TABLE_CELLS:
            raise FetchError(
                "PARSE_FAILED",
                f"Table exceeds the {MAX_TABLE_CELLS}-cell rendering limit.",
            )

        if not has_th:
            code_block = self._try_render_code_table(node, raw_rows)
            if code_block is not None:
                return code_block

        rows: list[tuple[list[str], bool]] = []
        for _, cells in raw_rows:
            values: list[str] = []
            for cell in cells:
                value = self._render_children(cell)
                value = self._cleanup(value).strip().replace("|", r"\|")
                value = _TABLE_NEWLINE_RE.sub("<br>", value)
                values.append(value)
            rows.append((values, any(_tag_name(cell) == "th" for cell in cells)))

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
            fence_match = _FENCE_LINE_RE.match(raw_line)
            if fence_match:
                prefix = _WHITESPACE_RE.sub("", fence_match.group("prefix"))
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
            if not _INDENT_PRESERVE_RE.match(line):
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


def _download_single_asset(
    session: requests.Session | None,
    index: int,
    url: str,
    assets_dir: Path,
    *,
    isolated_session: bool,
) -> tuple[int, str, str | None, str | None]:
    task_session: requests.Session | None = None
    response: requests.Response | None = None
    request_errors = (
        (requests.RequestException,) if requests is not None else ()
    )
    try:
        if isolated_session:
            task_session = make_session()
            active_session = task_session
        else:
            if session is None:
                raise FetchError("PARSE_FAILED", "No HTTP session available for image download.")
            active_session = session
        response, final_url = _request_asset_with_retries(active_session, url)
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
        return index, url, f"assets/{destination.name}", None
    except (FetchError, OSError, *request_errors) as exc:
        return index, url, None, f"Image download failed: {url} ({exc})"
    finally:
        if response is not None:
            response.close()
        if task_session is not None:
            task_session.close()


def download_assets(
    session: requests.Session | None,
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
    unique_urls = list(dict.fromkeys(image_urls))
    results: dict[int, tuple[str, str | None, str | None]] = {}
    pending: list[tuple[int, str]] = []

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
                results[index] = (url, f"assets/{existing[0].name}", None)
                continue
        pending.append((index, url))

    use_isolated_sessions = session is None or (
        requests is not None and isinstance(session, requests.Session)
    )
    if len(pending) == 1:
        index, url = pending[0]
        _, _, rel_path, warning = _download_single_asset(
            session,
            index,
            url,
            assets_dir,
            isolated_session=session is None,
        )
        results[index] = (url, rel_path, warning)
    elif len(pending) > 1 and not use_isolated_sessions:
        for index, url in pending:
            _, _, rel_path, warning = _download_single_asset(
                session,
                index,
                url,
                assets_dir,
                isolated_session=False,
            )
            results[index] = (url, rel_path, warning)
    elif len(pending) > 1:
        workers = min(ASSET_DOWNLOAD_WORKERS, len(pending))
        thread_local = threading.local()
        worker_sessions: list[requests.Session] = []
        sessions_lock = threading.Lock()
        request_errors = (
            (requests.RequestException,) if requests is not None else ()
        )

        def _get_worker_session() -> requests.Session:
            worker_session = getattr(thread_local, "session", None)
            if worker_session is None:
                worker_session = make_session()
                thread_local.session = worker_session
                with sessions_lock:
                    worker_sessions.append(worker_session)
            return worker_session

        def _worker(index: int, url: str) -> tuple[int, str, str | None, str | None]:
            try:
                worker_session = _get_worker_session()
            except (FetchError, OSError, *request_errors) as exc:
                return index, url, None, f"Image download failed: {url} ({exc})"
            return _download_single_asset(
                worker_session,
                index,
                url,
                assets_dir,
                isolated_session=False,
            )

        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                futures = [
                    executor.submit(_worker, index, url)
                    for index, url in pending
                ]
                for future in futures:
                    index, url, rel_path, warning = future.result()
                    results[index] = (url, rel_path, warning)
        finally:
            for worker_session in worker_sessions:
                worker_session.close()

    asset_map: dict[str, str] = {}
    warnings: list[str] = []
    for index in range(1, len(unique_urls) + 1):
        url, rel_path, warning = results[index]
        if rel_path is not None:
            asset_map[url] = rel_path
        if warning is not None:
            warnings.append(warning)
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
        with markdown_path.open("r", encoding="utf-8") as handle:
            first_line = handle.readline()
            if first_line.strip() != "---":
                return False
            for line in handle:
                if line.strip() == "---":
                    return False
                key, separator, raw_value = line.partition(":")
                if separator and key.strip() == "sn":
                    try:
                        cached_sn = json.loads(raw_value.strip())
                    except (json.JSONDecodeError, TypeError):
                        return False
                    return isinstance(cached_sn, str) and cached_sn == sn
    except (OSError, UnicodeError):
        return False
    return False


def run(args: argparse.Namespace) -> dict[str, Any]:
    _ensure_runtime_dependencies()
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
