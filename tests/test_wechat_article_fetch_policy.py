import ast
from datetime import timedelta
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "skills" / "wechat-article-fetch"


def _load_fetch_module():
    requests_stub = types.ModuleType("requests")
    requests_stub.Session = type("Session", (), {})
    requests_stub.Response = type("Response", (), {})
    requests_stub.RequestException = type("RequestException", (Exception,), {})

    etree_stub = types.ModuleType("lxml.etree")
    etree_stub.ParserError = type("ParserError", (Exception,), {})
    html_stub = types.ModuleType("lxml.html")
    lxml_stub = types.ModuleType("lxml")
    lxml_stub.etree = etree_stub
    lxml_stub.html = html_stub

    module_name = "_wechat_article_fetch_policy_target"
    script_path = SKILL_ROOT / "scripts" / "fetch_mp_article.py"
    spec = importlib.util.spec_from_file_location(module_name, script_path)
    module = importlib.util.module_from_spec(spec)
    previous_bytecode_setting = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        with mock.patch.dict(
            sys.modules,
            {
                module_name: module,
                "requests": requests_stub,
                "lxml": lxml_stub,
                "lxml.etree": etree_stub,
                "lxml.html": html_stub,
            },
        ):
            spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous_bytecode_setting
    return module


class WechatArticleFetchPolicyTests(unittest.TestCase):
    def setUp(self):
        self.skill = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.contract = (
            SKILL_ROOT / "references" / "output-contract.md"
        ).read_text(encoding="utf-8")
        self.script = (
            SKILL_ROOT / "scripts" / "fetch_mp_article.py"
        ).read_text(encoding="utf-8")
        self.metadata = (
            SKILL_ROOT / "agents" / "openai.yaml"
        ).read_text(encoding="utf-8")

    def test_package_contains_only_declared_skill_files(self):
        files = {
            path.relative_to(SKILL_ROOT).as_posix()
            for path in SKILL_ROOT.rglob("*")
            if path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix != ".pyc"
        }
        self.assertEqual(
            {
                "SKILL.md",
                "agents/openai.yaml",
                "references/output-contract.md",
                "scripts/fetch_mp_article.py",
            },
            files,
        )

    def test_skill_keeps_fetching_separate_from_downstream_capture(self):
        for required_policy in (
            "data-acquisition layer",
            "Do not summarize, classify, interpret, or archive",
            "Delegate those downstream responsibilities to `kb-capture`",
            "parse its single JSON object",
            "read `markdown_path`",
        ):
            with self.subTest(required_policy=required_policy):
                self.assertIn(required_policy, self.skill)

    def test_failure_contract_is_complete_and_fail_closed(self):
        for error_code in (
            "NOT_MP_URL",
            "DELETED",
            "NEEDS_VERIFY",
            "EXPIRED_LINK",
            "EMPTY_CONTENT",
            "NETWORK",
            "PARSE_FAILED",
        ):
            with self.subTest(error_code=error_code):
                self.assertIn(error_code, self.skill)
                self.assertIn(f'"{error_code}"', self.script)
        self.assertIn(
            "Never weaken these error boundaries",
            self.skill,
        )

    def test_script_uses_only_declared_runtime_dependencies(self):
        tree = ast.parse(self.script)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".", 1)[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".", 1)[0])

        third_party = {"requests", "lxml"}
        disallowed = {"playwright", "selenium", "bs4"}
        self.assertTrue(third_party.issubset(imports))
        self.assertTrue(disallowed.isdisjoint(imports))
        self.assertNotIn("shell=True", self.script)

    def test_refresh_invalidation_removes_stale_assets(self):
        module = _load_fetch_module()
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary)
            assets_dir = output_dir / "assets"
            assets_dir.mkdir()
            (assets_dir / "001.png").write_bytes(b"stale")

            module.invalidate_asset_cache(output_dir)

            self.assertFalse(assets_dir.exists())
            module.invalidate_asset_cache(output_dir)

        self.assertIn("invalidate_asset_cache(output_dir)", self.script)

    def test_default_cache_is_allowed_when_profile_directory_is_cwd(self):
        module = _load_fetch_module()
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary)
            local_app_data = profile / "AppData" / "Local"
            with (
                mock.patch.object(module.sys, "platform", "win32"),
                mock.patch.dict(
                    module.os.environ,
                    {"LOCALAPPDATA": str(local_app_data)},
                    clear=False,
                ),
                mock.patch.object(module.Path, "cwd", return_value=profile),
            ):
                output_dir = module.choose_output_dir("safe-sn", None)
                self.assertEqual(
                    (local_app_data / "mp-article-cache" / "safe-sn").resolve(),
                    output_dir,
                )

                with self.assertRaises(module.FetchError) as raised:
                    module.choose_output_dir("safe-sn", profile / "explicit")
                self.assertEqual("PARSE_FAILED", raised.exception.code)

    def test_explicit_output_cache_requires_matching_sn(self):
        module = _load_fetch_module()

        class Session:
            def close(self):
                self.closed = True

        article = module.Article(
            title="New article",
            account="Account",
            summary="",
            cover_url="",
            publish_timestamp=1785311401,
            publish_time="2026-07-29T15:50:01+08:00",
            char_count=3,
            image_urls=[],
            content=None,
        )
        url = "https://mp.weixin.qq.com/s/new-sn"
        args = types.SimpleNamespace(
            url=url,
            assets=False,
            refresh=False,
            out=None,
        )
        with tempfile.TemporaryDirectory() as temporary:
            output_dir = Path(temporary)
            args.out = output_dir
            (output_dir / "raw.html").write_bytes(b"old article")
            (output_dir / "article.md").write_text(
                '---\nsn: "old-sn"\n---\n',
                encoding="utf-8",
            )
            session = Session()
            with (
                mock.patch.object(module, "make_session", return_value=session),
                mock.patch.object(
                    module,
                    "fetch_html",
                    return_value=b"new article",
                ) as fetch_html,
                mock.patch.object(
                    module,
                    "parse_article",
                    return_value=article,
                ) as parse_article,
                mock.patch.object(
                    module,
                    "render_article_markdown",
                    return_value='---\nsn: "new-sn"\n---\n',
                ),
            ):
                result = module.run(args)

            fetch_html.assert_called_once_with(session, url)
            parse_article.assert_called_once_with(b"new article", url)
            self.assertFalse(result["cached"])
            self.assertEqual(b"new article", (output_dir / "raw.html").read_bytes())
            self.assertTrue(session.closed)

    def test_error_markers_are_scoped_to_missing_or_invalid_content(self):
        tree = ast.parse(self.script)
        parse_article = next(
            node
            for node in tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "parse_article"
        )
        parents = {
            child: parent
            for parent in ast.walk(parse_article)
            for child in ast.iter_child_nodes(parent)
        }
        marker_calls = [
            node
            for node in ast.walk(parse_article)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "detect_page_error"
        ]

        self.assertEqual(3, len(marker_calls))
        for call in marker_calls:
            with self.subTest(line=call.lineno):
                ancestor = parents[call]
                is_scoped = False
                while ancestor is not parse_article:
                    if isinstance(ancestor, (ast.If, ast.ExceptHandler)):
                        is_scoped = True
                        break
                    ancestor = parents[ancestor]
                self.assertTrue(is_scoped)

    def test_publish_time_uses_windows_safe_fixed_china_offset(self):
        module = _load_fetch_module()

        self.assertEqual(timedelta(hours=8), module.CHINA_STANDARD_TIME.utcoffset(None))
        rendered = module.datetime.fromtimestamp(
            1785311401,
            tz=module.CHINA_STANDARD_TIME,
        ).isoformat(timespec="seconds")
        self.assertTrue(rendered.endswith("+08:00"))
        self.assertNotIn("ZoneInfo", self.script)

    def test_js_string_decoder_combines_utf16_surrogate_pairs(self):
        module = _load_fetch_module()

        decoded = module._decode_js_string(r"CSDN \uD83D\uDE00")
        self.assertEqual("CSDN 😀", decoded)
        self.assertEqual(b"CSDN \xf0\x9f\x98\x80", decoded.encode("utf-8"))
        self.assertEqual("\ufffd", module._decode_js_string(r"\uD83D"))

    def test_image_only_body_uses_src_fallback_and_is_not_empty(self):
        module = _load_fetch_module()

        class Image:
            tag = "img"
            text = None
            tail = None

            def get(self, name):
                return {"data-src": " ", "src": "//mmbiz.qpic.cn/poster.jpg"}.get(name)

            def __iter__(self):
                return iter(())

        class Content:
            tag = "div"
            text = None
            tail = None

            def text_content(self):
                return ""

            def xpath(self, expression):
                return [Image()] if expression == ".//img" else []

            def __iter__(self):
                return iter((Image(),))

        class Document:
            def xpath(self, expression, **kwargs):
                return [Content()] if expression == "//div[@id='js_content']" else []

        metadata = {
            "og:title": "Image-only article",
            "og:description": "",
            "og:image": "",
        }
        with (
            mock.patch.object(
                module.lxml_html,
                "fromstring",
                return_value=Document(),
                create=True,
            ),
            mock.patch.object(
                module,
                "_meta_content",
                side_effect=lambda document, name: metadata[name],
            ),
            mock.patch.object(module, "_extract_account", return_value="Account"),
            mock.patch.object(module, "_extract_timestamp", return_value=1785311401),
        ):
            article = module.parse_article(
                b"<html></html>",
                "https://mp.weixin.qq.com/s/example",
            )

        self.assertEqual(0, article.char_count)
        self.assertEqual(
            ["https://mmbiz.qpic.cn/poster.jpg"],
            article.image_urls,
        )
        self.assertEqual(
            "\n\n![](https://mmbiz.qpic.cn/poster.jpg)\n\n",
            module.MarkdownConverter({})._render_image(Image()),
        )

    def test_skipped_subtrees_do_not_make_an_empty_body_renderable(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), attrs=None, tail=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self.children = list(children)
                self.attrs = attrs or {}

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return self.attrs.get(name)

            def itertext(self):
                if self.text:
                    yield self.text
                for child in self.children:
                    yield from child.itertext()
                    if child.tail:
                        yield child.tail

        content = Node(
            "div",
            children=[
                Node("script", "placeholder"),
                Node(
                    "noscript",
                    children=[
                        Node(
                            "img",
                            attrs={"src": "https://mmbiz.qpic.cn/fallback.jpg"},
                        )
                    ],
                ),
                Node(
                    "pre",
                    children=[
                        Node(
                            "img",
                            attrs={"src": "https://mmbiz.qpic.cn/code-example.jpg"},
                        )
                    ],
                ),
            ],
        )

        class Document:
            def xpath(self, expression, **kwargs):
                return [content] if expression == "//div[@id='js_content']" else []

        with mock.patch.object(
            module.lxml_html,
            "fromstring",
            return_value=Document(),
            create=True,
        ):
            with self.assertRaises(module.FetchError) as raised:
                module.parse_article(
                    b"<html></html>",
                    "https://mp.weixin.qq.com/s/example",
                )

        self.assertEqual("EMPTY_CONTENT", raised.exception.code)

    def test_plain_text_escapes_markdown_without_escaping_converter_markup(self):
        module = _load_fetch_module()

        for source, expected in (
            ("# literal", r"\# literal"),
            ("1. version", r"1\. version"),
            ("> quoted", r"\> quoted"),
            ("---", r"\-\-\-"),
            ("- - -", r"\- \- \-"),
            ("~~~", r"\~\~\~"),
            ("~~text~~", r"\~\~text\~\~"),
            ("*stars* and [brackets]", r"\*stars\* and \[brackets\]"),
        ):
            with self.subTest(source=source):
                self.assertEqual(expected, module._plain_text(source))

        class Node:
            def __init__(self, tag, text):
                self.tag = tag
                self.text = text
                self.tail = None

            def __iter__(self):
                return iter(())

        converter = module.MarkdownConverter({})
        self.assertEqual("**bold**", converter._render_node(Node("strong", "bold")))
        self.assertEqual(
            "\n\n# \\# literal\n\n",
            converter._render_node(Node("h1", "# literal")),
        )

    def test_split_plain_text_markers_escape_after_inline_join(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), tail=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self.children = list(children)

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return None

        converter = module.MarkdownConverter({})
        examples = (
            (
                Node("p", children=[Node("span", "1", tail=". item")]),
                "\n\n1\\. item\n\n",
            ),
            (
                Node("p", children=[Node("span", "-", tail=" item")]),
                "\n\n\\- item\n\n",
            ),
            (
                Node(
                    "p",
                    children=[
                        Node("span", "-"),
                        Node("span", "-", tail="-"),
                    ],
                ),
                "\n\n\\-\\-\\-\n\n",
            ),
        )
        for node, expected in examples:
            with self.subTest(expected=expected):
                self.assertEqual(expected, converter._render_node(node))
        self.assertEqual(
            "\n\n- 1\\. item\n\n",
            converter._render_node(
                Node(
                    "ul",
                    children=[
                        Node(
                            "li",
                            children=[Node("span", "1", tail=". item")],
                        )
                    ],
                )
            ),
        )

    def test_inline_markup_preserves_boundary_whitespace(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), attrs=None, tail=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self.children = list(children)
                self.attrs = attrs or {}

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return self.attrs.get(name)

            def itertext(self):
                yield self.text or ""

        converter = module.MarkdownConverter({})
        paragraph = Node(
            "p",
            "Hello ",
            children=[
                Node("strong", "world ", tail="again "),
                Node("em", "with emphasis ", tail="and "),
                Node(
                    "a",
                    "a link ",
                    attrs={"href": "https://example.com/"},
                    tail="plus ",
                ),
                Node("code", "code ", tail="done"),
            ],
        )

        self.assertEqual(
            "\n\nHello **world** again *with emphasis* and "
            "[a link](https://example.com/) plus `code` done\n\n",
            converter._render_node(paragraph),
        )

    def test_markdown_destinations_escape_syntax_breaking_characters(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, attrs=None):
                self.tag = tag
                self.text = text
                self.tail = None
                self.attrs = attrs or {}

            def __iter__(self):
                return iter(())

            def get(self, name):
                return self.attrs.get(name)

        href = "https://example.com/a]b)c d?q=(x)"
        destination = "https://example.com/a%5Db%29c%20d?q=%28x%29"
        converter = module.MarkdownConverter({})

        self.assertEqual(
            f"[read]({destination})",
            converter._render_node(Node("a", "read", {"href": href})),
        )
        self.assertEqual(
            f"[https://example.com/a\\]b)c d?q=(x)]({destination})",
            converter._render_node(Node("a", "", {"href": href})),
        )
        article_converter = module.MarkdownConverter(
            {},
            "https://mp.weixin.qq.com/s/example",
        )
        self.assertEqual(
            "[next](https://mp.weixin.qq.com/s/next)",
            article_converter._render_node(
                Node("a", "next", {"href": "/s/next"}),
            ),
        )
        self.assertEqual(
            "[related](https://mp.weixin.qq.com/s/related.html)",
            article_converter._render_node(
                Node("a", "related", {"href": "related.html"}),
            ),
        )
        self.assertEqual(
            "[section](#section)",
            article_converter._render_node(
                Node("a", "section", {"href": "#section"}),
            ),
        )

        source = "https://mmbiz.qpic.cn/a)b c.png"
        converter = module.MarkdownConverter(
            {source: "assets/001 weird).png"},
        )
        self.assertEqual(
            "\n\n![](assets/001%20weird%29.png)\n\n",
            converter._render_node(Node("img", attrs={"data-src": source})),
        )

    def test_relative_image_sources_resolve_against_article_url(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, attrs=None, children=()):
                self.tag = tag
                self.text = None
                self.tail = None
                self.attrs = attrs or {}
                self.children = list(children)

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return self.attrs.get(name)

        article_url = "https://mp.weixin.qq.com/s/example"
        absolute_url = "https://mp.weixin.qq.com/images/picture.png"
        image = Node("img", {"src": "/images/picture.png"})
        content = Node("div", children=[image])

        self.assertEqual(
            [absolute_url],
            module._renderable_image_urls(content, article_url),
        )
        self.assertEqual(
            "\n\n![](assets/001.png)\n\n",
            module.MarkdownConverter(
                {absolute_url: "assets/001.png"},
                article_url,
            )._render_image(image),
        )
        self.assertIn("mp.weixin.qq.com", module.TRUSTED_ASSET_HOSTS)

    def test_nested_ordered_lists_indent_to_parent_content_column(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = None
                self.children = list(children)
                self.attrs = attrs or {}

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return self.attrs.get(name)

        nested = Node("ul", children=[Node("li", "child")])
        items = [Node("li", f"item {index}") for index in range(1, 10)]
        items.append(Node("li", "parent", children=[nested]))
        rendered = module.MarkdownConverter({})._render_list(
            Node("ol", children=items),
            ordered=True,
        )

        self.assertIn("10. parent\n    - child", rendered)

    def test_ordered_list_preserves_start_and_item_value(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = None
                self.children = list(children)
                self.attrs = attrs or {}

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return self.attrs.get(name)

        ordered = Node(
            "ol",
            attrs={"start": "5"},
            children=[
                Node("li", "five"),
                Node("li", "nine", attrs={"value": "9"}),
                Node("li", "ten"),
            ],
        )
        rendered = module.MarkdownConverter({})._render_list(
            ordered,
            ordered=True,
        )

        self.assertEqual("\n\n5. five\n9. nine\n10. ten\n\n", rendered)

    def test_nested_lists_and_continuations_keep_source_order_and_indentation(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=(), tail=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self.children = list(children)

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return None

        nested = Node("ul", children=[Node("li", "child")], tail="after")
        ordered_content = Node(
            "ul",
            children=[Node("li", "before", children=[nested])],
        )
        paragraphs = Node(
            "ul",
            children=[
                Node(
                    "li",
                    children=[
                        Node("p", "first"),
                        Node("p", "second"),
                    ],
                )
            ],
        )
        converter = module.MarkdownConverter({})

        self.assertEqual(
            "- before\n  - child\n  after",
            converter.convert(Node("div", children=[ordered_content])),
        )
        self.assertEqual(
            "- first\n\n  second",
            converter.convert(Node("div", children=[paragraphs])),
        )

    def test_td_only_table_retains_first_row_as_data(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text=None, children=()):
                self.tag = tag
                self.text = text
                self.tail = None
                self.children = list(children)

            def __iter__(self):
                return iter(self.children)

            def get(self, name):
                return None

            def xpath(self, expression):
                return self.children if expression == ".//tr" else []

        table = Node(
            "table",
            children=[
                Node("tr", children=[Node("td", "first"), Node("td", "row")]),
                Node("tr", children=[Node("td", "second"), Node("td", "row")]),
            ],
        )
        rendered = module.MarkdownConverter({})._render_table(table)

        self.assertEqual(
            "\n\n|  |  |\n| --- | --- |\n"
            "| first | row |\n| second | row |\n\n",
            rendered,
        )

    def test_fenced_code_preserves_trailing_spaces_and_tabs(self):
        module = _load_fetch_module()

        class Node:
            def itertext(self):
                return iter(("first  \n```  \nsecond\t\n",))

            def xpath(self, expression):
                return []

        converter = module.MarkdownConverter({})
        rendered = converter._cleanup(converter._render_pre(Node()))

        self.assertEqual(
            "````\nfirst  \n```  \nsecond\t\n````",
            rendered,
        )

    def test_article_fetch_requires_https_and_uses_native_redirects(self):
        module = _load_fetch_module()

        with self.assertRaises(module.FetchError) as rejected:
            module.parse_sn("http://mp.weixin.qq.com/s/example")
        self.assertEqual("NOT_MP_URL", rejected.exception.code)

        class Response:
            status_code = 200
            headers = {}

            def iter_content(self, *, chunk_size):
                self.chunk_size = chunk_size
                return iter((b"<html></html>",))

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.calls = []
                self.response = Response()

            def get(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return self.response

        session = Session()
        payload = module.fetch_html(
            session,
            "https://mp.weixin.qq.com/s/example",
        )

        self.assertEqual(b"<html></html>", payload)
        self.assertEqual(1, len(session.calls))
        self.assertTrue(session.calls[0][1]["stream"])
        self.assertTrue(session.calls[0][1]["allow_redirects"])
        self.assertTrue(session.response.closed)

    def test_oversized_streaming_article_is_rejected(self):
        module = _load_fetch_module()

        class Response:
            status_code = 200
            headers = {"Content-Type": "text/html"}

            def iter_content(self, *, chunk_size):
                self.chunk_size = chunk_size
                return iter((b"12345678", b"9"))

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.calls = []
                self.response = Response()

            def get(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return self.response

        with mock.patch.object(module, "MAX_ARTICLE_BYTES", 8):
            session = Session()
            with self.assertRaises(module.FetchError) as oversized:
                module.fetch_html(
                    session,
                    "https://mp.weixin.qq.com/s/example",
                )

        self.assertEqual("NETWORK", oversized.exception.code)
        self.assertIn("8-byte limit", oversized.exception.message)
        self.assertEqual(module.ARTICLE_CHUNK_BYTES, session.response.chunk_size)
        self.assertTrue(session.response.closed)

    def test_emit_json_uses_utf8_bytes_with_legacy_text_encoding(self):
        module = _load_fetch_module()

        class LegacyStdout:
            encoding = "cp1252"

            def __init__(self):
                self.buffer = io.BytesIO()

            def write(self, value):
                raise AssertionError("emit_json must bypass the legacy text encoding")

        stdout = LegacyStdout()
        with mock.patch.object(module.sys, "stdout", stdout):
            module.emit_json({"title": "中文😀"})

        encoded = stdout.buffer.getvalue()
        self.assertTrue(encoded.endswith(b"\n"))
        self.assertEqual(
            {"title": "中文😀"},
            json.loads(encoded.decode("utf-8")),
        )

    def test_non_image_200_response_is_not_cached_as_asset(self):
        module = _load_fetch_module()

        class Response:
            status_code = 200
            headers = {"Content-Type": "text/html; charset=utf-8"}
            content = b"<html>verification required</html>"
            url = "https://mmbiz.qpic.cn/example.jpg"

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, *args, **kwargs):
                return self.response

        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(
            module,
            "_validate_asset_url",
        ):
            session = Session()
            assets_dir = Path(temporary) / "assets"
            asset_map, warnings = module.download_assets(
                session,
                ["https://mmbiz.qpic.cn/example.jpg"],
                assets_dir,
                reuse_existing=False,
            )

            self.assertEqual({}, asset_map)
            self.assertEqual(1, len(warnings))
            self.assertIn("non-image Content-Type text/html", warnings[0])
            self.assertEqual([], list(assets_dir.iterdir()))
            self.assertTrue(session.response.closed)

    def test_empty_image_payload_is_not_cached_as_asset(self):
        module = _load_fetch_module()

        class Response:
            status_code = 200
            headers = {"Content-Type": "image/jpeg"}
            url = "https://mmbiz.qpic.cn/empty.jpg"

            def iter_content(self, *, chunk_size):
                self.chunk_size = chunk_size
                return iter(())

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, *args, **kwargs):
                return self.response

        with tempfile.TemporaryDirectory() as temporary, mock.patch.object(
            module,
            "_validate_asset_url",
        ):
            session = Session()
            assets_dir = Path(temporary) / "assets"
            asset_map, warnings = module.download_assets(
                session,
                ["https://mmbiz.qpic.cn/empty.jpg"],
                assets_dir,
                reuse_existing=False,
            )

            self.assertEqual({}, asset_map)
            self.assertEqual(1, len(warnings))
            self.assertIn("empty response body", warnings[0])
            self.assertEqual([], list(assets_dir.iterdir()))
            self.assertTrue(session.response.closed)

    def test_asset_download_validates_initial_url_and_uses_native_redirects(self):
        module = _load_fetch_module()

        for url in (
            "http://mmbiz.qpic.cn/image.jpg",
            "https://user@example.com/image.jpg",
            "https://mmbiz.qpic.cn:444/image.jpg",
            "https://example.com/image.jpg",
        ):
            with self.subTest(url=url), self.assertRaises(module.FetchError):
                module._validate_asset_url(url)

        class Response:
            status_code = 200
            headers = {"Content-Type": "image/jpeg"}
            url = "https://mmbiz.qpic.cn/redirected.jpg"

            def iter_content(self, *, chunk_size):
                self.chunk_size = chunk_size
                return iter((b"image",))

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.calls = []
                self.response = Response()

            def get(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return self.response

        with tempfile.TemporaryDirectory() as temporary:
            session = Session()
            asset_map, warnings = module.download_assets(
                session,
                ["https://mmbiz.qpic.cn/redirect.jpg"],
                Path(temporary) / "assets",
                reuse_existing=False,
            )

            self.assertEqual(
                {"https://mmbiz.qpic.cn/redirect.jpg": "assets/001.jpg"},
                asset_map,
            )
            self.assertEqual([], warnings)
            self.assertEqual(1, len(session.calls))
            self.assertTrue(session.calls[0][1]["stream"])
            self.assertTrue(session.calls[0][1]["allow_redirects"])
            self.assertTrue(session.response.closed)

    def test_image_extension_prefers_negotiated_avif_content_type(self):
        module = _load_fetch_module()

        class Response:
            headers = {"Content-Type": "image/avif"}

        self.assertEqual(
            ".avif",
            module._image_extension(
                Response(),
                "https://mmbiz.qpic.cn/image.jpg",
            ),
        )

    def test_oversized_streaming_image_is_not_cached_as_asset(self):
        module = _load_fetch_module()

        class Response:
            status_code = 200
            headers = {"Content-Type": "image/jpeg"}
            url = "https://mmbiz.qpic.cn/oversized.jpg"

            def iter_content(self, *, chunk_size):
                self.chunk_size = chunk_size
                return iter((b"12345678", b"9"))

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, *args, **kwargs):
                return self.response

        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.object(module, "_validate_asset_url"),
            mock.patch.object(module, "MAX_ASSET_BYTES", 8),
        ):
            session = Session()
            assets_dir = Path(temporary) / "assets"
            asset_map, warnings = module.download_assets(
                session,
                ["https://mmbiz.qpic.cn/oversized.jpg"],
                assets_dir,
                reuse_existing=False,
            )

            self.assertEqual({}, asset_map)
            self.assertEqual(1, len(warnings))
            self.assertIn("8-byte limit", warnings[0])
            self.assertEqual([], list(assets_dir.iterdir()))
            self.assertEqual(module.ASSET_CHUNK_BYTES, session.response.chunk_size)
            self.assertTrue(session.response.closed)

    def test_network_cache_and_provenance_contracts_remain_explicit(self):
        for required_script_contract in (
            "TIMEOUT_SECONDS = 30",
            "RETRY_DELAYS = (1, 2, 4)",
            "MAX_ARTICLE_BYTES = 10 * 1024 * 1024",
            'TRUSTED_ARTICLE_HOSTS = frozenset({"mp.weixin.qq.com"})',
            "MAX_ASSET_BYTES = 20 * 1024 * 1024",
            'TRUSTED_ASSET_HOSTS = frozenset({"mmbiz.qpic.cn", "mp.weixin.qq.com"})',
            "allow_redirects=True",
            "cached=cache_hit",
            '"cached": cached',
            'f"原文链接：{source_url}"',
            'image.get("data-src")',
            '"mp-article-cache"',
        ):
            with self.subTest(required_script_contract=required_script_contract):
                self.assertIn(required_script_contract, self.script)

        for required_output_contract in (
            "%LOCALAPPDATA%\\mp-article-cache\\<sn>\\",
            "source_url",
            "Stdout contains exactly one UTF-8 JSON object",
            "written as UTF-8 bytes",
            "performs no article network request",
            "Only HTTPS article URLs",
            "Article response bodies use Requests' 30-second timeout and are streamed",
            "10 MiB",
            "refresh invalidates the existing `assets/` directory",
            "Marker phrases inside a non-empty `div#js_content` are article text",
            "stock Windows Python does not need an external IANA timezone database",
            "Plain article text escapes Markdown control syntax",
            "Markdown link and image destinations",
            "default `%LOCALAPPDATA%` cache remains valid",
            "Valid UTF-16 surrogate pairs become one supplementary Unicode character",
            "known non-image `Content-Type` is an image failure",
            "empty image payload is an image failure",
            "HTTPS on port 443",
            "trusted WeChat image hosts",
            "Requests follows redirects",
            "20 MiB",
            "Skipped subtrees do not contribute",
            "Nested list rows are indented to the parent marker's content column",
            "a `<td>`-only table receives an empty synthetic header",
            "Cell pipes are escaped",
            "cell line breaks become `<br>`",
            "Fenced code preserves trailing spaces and tabs",
            "visible text or at least one image URL",
            "prefer `data-src` and fall back to `src`",
            "`~~~`, or `~~text~~`",
            "Ordered lists preserve `<ol start>` and `<li value>` numbering",
        ):
            with self.subTest(required_output_contract=required_output_contract):
                self.assertIn(required_output_contract, self.contract)

    def test_agent_metadata_matches_skill(self):
        for required_metadata in (
            'display_name: "WeChat Article Fetch"',
            "Fetch WeChat articles into structured Markdown files",
            "Use $wechat-article-fetch",
        ):
            with self.subTest(required_metadata=required_metadata):
                self.assertIn(required_metadata, self.metadata)



    def test_list_item_fenced_code_is_not_re_escaped(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//code[1]":
                    return [c for c in self._children if c.tag == "code"][:1]
                return []

            def itertext(self):
                if self.text:
                    yield self.text
                for child in self._children:
                    yield from child.itertext()
                    if child.tail:
                        yield child.tail

        root = Node(
            "div",
            children=[
                Node(
                    "ul",
                    children=[
                        Node(
                            "li",
                            text="Example:",
                            children=[
                                Node(
                                    "pre",
                                    children=[
                                        Node(
                                            "code",
                                            text="1. item\n---\n===\n",
                                            attrs={"class": "language-text"},
                                        )
                                    ],
                                )
                            ],
                        )
                    ],
                )
            ],
        )
        rendered = module.MarkdownConverter({}).convert(root)
        self.assertIn("  ```text\n  1. item\n  ---\n  ===\n  ```", rendered)
        self.assertNotIn(r"1\. item", rendered)
        self.assertNotIn(r"\-\-\-", rendered)

    def test_download_assets_rejects_symlinked_assets_dir_on_cache_hit(self):
        module = _load_fetch_module()

        class Session:
            def get(self, *args, **kwargs):
                raise AssertionError("network must not be called for symlinked assets_dir")

        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            outside = base / "outside"
            outside.mkdir()
            output_dir = base / "cache"
            output_dir.mkdir()
            assets_link = output_dir / "assets"
            try:
                assets_link.symlink_to(outside, target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(module.FetchError) as raised:
                module.download_assets(
                    Session(),
                    ["https://mmbiz.qpic.cn/mmbiz_png/a/640?wx_fmt=png"],
                    assets_link,
                    reuse_existing=True,
                )
            self.assertEqual("PARSE_FAILED", raised.exception.code)
            self.assertEqual([], list(outside.iterdir()))

    def test_atomic_write_bytes_rejects_symlink_target(self):
        module = _load_fetch_module()
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            target = base / "real.txt"
            target.write_bytes(b"original")
            link = base / "link.txt"
            try:
                link.symlink_to(target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest(f"symlinks unavailable: {exc}")

            with self.assertRaises(OSError):
                module.atomic_write_bytes(link, b"overwritten")
            self.assertEqual(b"original", target.read_bytes())

    def test_js_string_decoder_is_single_pass_for_escaped_backslashes(self):
        module = _load_fetch_module()
        self.assertEqual(r"foo\nbar", module._decode_js_string(r"foo\\nbar"))
        self.assertEqual(r"\u0041", module._decode_js_string(r"\\u0041"))

    def test_parse_sn_rejects_multi_segment_short_path(self):
        module = _load_fetch_module()
        self.assertEqual("abc_123", module.parse_sn("https://mp.weixin.qq.com/s/abc_123"))
        with self.assertRaises(module.FetchError) as raised:
            module.parse_sn("https://mp.weixin.qq.com/s/extra/abc_123")
        self.assertEqual("NOT_MP_URL", raised.exception.code)

    def test_image_extension_uses_wx_fmt_fallback(self):
        module = _load_fetch_module()

        class Response:
            headers = {"Content-Type": "application/octet-stream"}

        self.assertEqual(
            ".png",
            module._image_extension(
                Response(),
                "https://mmbiz.qpic.cn/mmbiz_png/abc/640?wx_fmt=png",
            ),
        )
        self.assertEqual(
            ".jpg",
            module._image_extension(
                Response(),
                "https://mmbiz.qpic.cn/mmbiz_jpg/abc/640?wx_fmt=jpeg",
            ),
        )

    def test_real_lxml_wechat_code_snippet_utf8_blockquote_and_fallbacks(self):
        try:
            import lxml.html  # noqa: F401
            import requests  # noqa: F401
        except ImportError:
            self.skipTest("lxml or requests not installed")

        script_path = SKILL_ROOT / "scripts" / "fetch_mp_article.py"
        spec = importlib.util.spec_from_file_location("_wechat_real_lxml_target", script_path)
        module = importlib.util.module_from_spec(spec)
        previous_bytecode_setting = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            with mock.patch.dict(sys.modules, {"_wechat_real_lxml_target": module}):
                spec.loader.exec_module(module)
        finally:
            sys.dont_write_bytecode = previous_bytecode_setting

        padding = "<!-- " + ("x" * 2048) + " -->"
        html_doc = f"""<!doctype html>
<html>
<head>{padding}<meta charset="utf-8"></head>
<body>
<h1 id="activity-name">微信中文标题</h1>
<a id="js_name">测试公众号</a>
<script>var cgiDataNew = {{create_time: '1785311401'}};</script>
<div id="js_content">
  <h5>五级标题</h5>
  <h6>六级标题</h6>
  <p><del>旧文本</del> 与 <a href="javascript:alert(1)">安全文本</a></p>
  <p>===</p>
  <img data-src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" />
  <blockquote>第一行<br>第二行</blockquote>
  <section class="code-snippet__fix">
    <ul class="code-snippet__line-index"><li>1</li><li>2</li></ul>
    <pre class="code-snippet__js" data-lang="python"><code>x = 1</code><code>print(x)</code></pre>
  </section>
</div>
</body>
</html>""".encode("utf-8")

        article = module.parse_article(html_doc, "https://mp.weixin.qq.com/s/test123")
        self.assertEqual("微信中文标题", article.title)
        self.assertEqual("测试公众号", article.account)
        self.assertEqual(1785311401, article.publish_timestamp)
        self.assertEqual([], article.image_urls)

        md = module.MarkdownConverter({}, "https://mp.weixin.qq.com/s/test123").convert(article.content)
        self.assertIn("##### 五级标题", md)
        self.assertIn("###### 六级标题", md)
        self.assertIn("~~旧文本~~ 与 安全文本", md)
        self.assertNotIn("javascript:", md)
        self.assertIn(r"\=\=\=", md)
        self.assertIn("> 第一行  \n> 第二行", md)
        self.assertIn("```python\nx = 1\nprint(x)\n```", md)
        self.assertNotIn("- 1\n- 2", md)

    def test_cli_usage_error_emits_failure_json(self):
        module = _load_fetch_module()
        buffer = io.BytesIO()
        fake_stdout = types.SimpleNamespace(buffer=buffer)
        with mock.patch.object(module.sys, "stdout", fake_stdout):
            exit_code = module.main(["https://mp.weixin.qq.com/s/abc", "--unknown-flag"])
        self.assertEqual(1, exit_code)
        payload = json.loads(buffer.getvalue().decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertEqual("PARSE_FAILED", payload["error_code"])

    def test_extract_account_preserves_escaped_quotes(self):
        module = _load_fetch_module()
        source = r'var cgiDataNew = {"nick_name": "Foo \"Bar\" Lab"};'
        self.assertEqual('Foo "Bar" Lab', module._extract_account(source))

    def test_malformed_urls_fallback_without_aborting_article(self):
        module = _load_fetch_module()
        self.assertEqual(
            "",
            module._normalize_image_url("http://[invalid", "https://mp.weixin.qq.com/s/abc"),
        )

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

        root = Node(
            "div",
            children=[
                Node("p", children=[Node("a", text="Keep text", attrs={"href": "http://[bad"})])
            ],
        )
        self.assertEqual(
            "Keep text",
            module.MarkdownConverter({}, "https://mp.weixin.qq.com/s/abc").convert(root),
        )

    def test_interior_br_preserved_and_trailing_br_omitted(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=()):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

        root = Node(
            "div",
            children=[
                Node("p", text="first", children=[Node("br", tail="second")]),
                Node("p", text="end", children=[Node("br")]),
            ],
        )
        rendered = module.MarkdownConverter({}).convert(root)
        self.assertEqual("first  \nsecond\n\nend", rendered)

    def test_oversized_padded_table_fails_closed(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", children=()):
                self.tag = tag
                self.text = text
                self.tail = ""
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

            def xpath(self, query):
                if query == ".//tr":
                    return self._children
                return []

        wide_row = Node("tr", children=[Node("td", text="x") for _ in range(200)])
        narrow_rows = [Node("tr", children=[Node("td", text="y")]) for _ in range(60)]
        table = Node("table", children=[wide_row, *narrow_rows])
        with self.assertRaises(module.FetchError) as raised:
            module.MarkdownConverter({})._render_table(table)
        self.assertEqual("PARSE_FAILED", raised.exception.code)

    def test_list_item_hard_breaks_preserved_and_trailing_br_dropped(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=()):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

        root = Node(
            "div",
            children=[
                Node(
                    "ul",
                    children=[
                        Node("li", text="first", children=[Node("br", tail="second")]),
                        Node("li", children=[Node("p", text="a", children=[Node("br", tail="b")])]),
                        Node("li", text="trailing", children=[Node("br")]),
                        Node("li", text="next"),
                    ],
                )
            ],
        )
        rendered = module.MarkdownConverter({}).convert(root)
        self.assertEqual(
            "- first  \n  second\n- a  \n  b\n- trailing\n- next",
            rendered,
        )

    def test_blockquote_collapses_blank_lines_and_drops_trailing_br(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=()):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

        root = Node(
            "div",
            children=[
                Node(
                    "blockquote",
                    children=[
                        Node("p", text="first"),
                        Node("p", text="second", children=[Node("br")]),
                    ],
                )
            ],
        )
        rendered = module.MarkdownConverter({}).convert(root)
        self.assertEqual("> first\n>\n> second", rendered)

    def test_heading_collapses_br_to_single_line_atx(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=()):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

            def itertext(self):
                if self.text:
                    yield self.text
                for child in self._children:
                    yield from child.itertext()
                    if child.tail:
                        yield child.tail

        root = Node(
            "div",
            children=[
                Node("h2", text="Part 1", children=[Node("br", tail="Subtitle")]),
                Node(
                    "h2",
                    children=[
                        Node("code", text='print("a  b")'),
                        Node("br", tail="Example"),
                    ],
                ),
            ],
        )
        rendered = module.MarkdownConverter({}).convert(root)
        self.assertEqual(
            '## Part 1 Subtitle\n\n## `print("a  b")` Example',
            rendered,
        )

    def test_extract_timestamp_supports_unquoted_var_ct(self):
        module = _load_fetch_module()
        self.assertEqual(1785311401, module._extract_timestamp("var ct = 1785311401;"))

    def test_run_closes_session_when_parse_fails(self):
        module = _load_fetch_module()
        closed = []

        class FakeSession:
            def close(self):
                closed.append(True)

        with tempfile.TemporaryDirectory() as temporary:
            out_dir = Path(temporary) / "out"
            args = module.parse_args(
                ["https://mp.weixin.qq.com/s/test_close", "--out", str(out_dir)]
            )
            with (
                mock.patch.object(module, "make_session", return_value=FakeSession()),
                mock.patch.object(module, "fetch_html", return_value=b"<html></html>"),
                mock.patch.object(
                    module,
                    "parse_article",
                    side_effect=module.FetchError("EMPTY_CONTENT", "empty"),
                ),
            ):
                with self.assertRaises(module.FetchError) as raised:
                    module.run(args)
            self.assertEqual("EMPTY_CONTENT", raised.exception.code)
            self.assertEqual([True], closed)

    def test_table_code_block_single_row_two_column_restores_fenced_code(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//tr":
                    return [c for c in self._children if c.tag == "tr"]
                return []

        table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node(
                            "td",
                            children=[
                                Node("p", text="1"),
                                Node("p", text="2"),
                                Node("p", text="3"),
                            ],
                        ),
                        Node(
                            "td",
                            attrs={
                                "style": "font-family: Consolas, monospace; white-space: nowrap;",
                                "data-lang": "python",
                            },
                            children=[
                                Node("p", text="def\xa0process_single_day(self,\xa0idx):"),
                                Node("p", text="\xa0\xa0\xa0\xa0item = self.files[idx]"),
                                Node("p", text="\xa0\xa0\xa0\xa0return item"),
                            ],
                        ),
                    ],
                )
            ],
        )
        rendered = module.MarkdownConverter({}).convert(Node("div", children=[table]))
        self.assertEqual(
            "```python\n"
            "def process_single_day(self, idx):\n"
            "    item = self.files[idx]\n"
            "    return item\n"
            "```",
            rendered,
        )
        self.assertNotIn(r"\_", rendered)
        self.assertNotIn(r"\[", rendered)
        self.assertNotIn("<br>", rendered)

    def test_table_code_block_multi_row_two_column_restores_fenced_code(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//tr":
                    return [c for c in self._children if c.tag == "tr"]
                return []

        rows = [
            Node(
                "tr",
                children=[
                    Node("td", text="1"),
                    Node(
                        "td",
                        text="\n  ",
                        attrs={"style": "font-family: Menlo, monospace;"},
                        children=[
                            Node(
                                "span",
                                text="def\xa0process_single_day(self,\xa0idx):",
                                tail="\n",
                            )
                        ],
                    ),
                ],
            ),
            Node(
                "tr",
                children=[
                    Node("td", text="2"),
                    Node(
                        "td",
                        text="\n  ",
                        attrs={"style": "font-family: Menlo, monospace;"},
                        children=[
                            Node(
                                "span",
                                text="\xa0\xa0\xa0\xa0return\xa0self.files[idx]",
                                tail="\n",
                            )
                        ],
                    ),
                ],
            ),
            Node(
                "tr",
                children=[
                    Node("td", text="3"),
                    Node("td", text="\xa0"),
                ],
            ),
            Node(
                "tr",
                children=[
                    Node("td", text="4"),
                    Node(
                        "td",
                        attrs={"style": "font-family: Menlo, monospace;"},
                        children=[
                            Node("span", text="print(process_single_day(loader,\xa00))")
                        ],
                    ),
                ],
            ),
        ]
        table = Node("table", children=rows)
        rendered = module.MarkdownConverter({}).convert(Node("div", children=[table]))
        self.assertEqual(
            "```\n"
            "def process_single_day(self, idx):\n"
            "    return self.files[idx]\n"
            "\n"
            "print(process_single_day(loader, 0))\n"
            "```",
            rendered,
        )

    def test_table_code_block_single_cell_pre_and_nowrap_restores_fenced_code(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//tr":
                    return [c for c in self._children if c.tag == "tr"]
                return []

        pre_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node(
                            "td",
                            children=[
                                Node(
                                    "pre",
                                    attrs={"class": "language-bash"},
                                    text="\n  echo\xa0hello\n      world\n",
                                )
                            ],
                        )
                    ],
                )
            ],
        )
        nowrap_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node(
                            "td",
                            attrs={
                                "style": "white-space: nowrap; font-family: Consolas, monospace;"
                            },
                            text="def\xa0f():",
                            children=[
                                Node("br", tail="\xa0\xa0\xa0\xa0return\xa0self.files[0]")
                            ],
                        )
                    ],
                )
            ],
        )
        attr_nowrap_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node(
                            "td",
                            attrs={
                                "nowrap": "nowrap",
                                "style": "font-family: monospace;",
                            },
                            text="x_1 = arr[0]",
                        )
                    ],
                )
            ],
        )

        converter = module.MarkdownConverter({})
        self.assertEqual(
            "```bash\necho hello\n    world\n```",
            converter.convert(Node("div", children=[pre_table])),
        )
        self.assertEqual(
            "```\ndef f():\n    return self.files[0]\n```",
            converter.convert(Node("div", children=[nowrap_table])),
        )
        self.assertEqual(
            "```\nx_1 = arr[0]\n```",
            converter.convert(Node("div", children=[attr_nowrap_table])),
        )

    def test_real_data_tables_are_not_misclassified_as_code_blocks(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//tr":
                    return [c for c in self._children if c.tag == "tr"]
                return []

            def itertext(self):
                if self.text:
                    yield self.text
                for child in self._children:
                    yield from child.itertext()
                    if child.tail:
                        yield child.tail

        converter = module.MarkdownConverter({})

        th_table = Node(
            "table",
            attrs={"style": "font-family: Consolas, monospace;"},
            children=[
                Node("tr", children=[Node("th", text="Line"), Node("th", text="Expr")]),
                Node("tr", children=[Node("td", text="1"), Node("td", text="x = 1")]),
            ],
        )
        numbered_td_table = Node(
            "table",
            children=[
                Node("tr", children=[Node("td", text="1"), Node("td", text="Alice")]),
                Node("tr", children=[Node("td", text="2"), Node("td", text="Bob")]),
            ],
        )
        prose_inline_code_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node("td", text="1"),
                        Node(
                            "td",
                            text="Run ",
                            children=[Node("code", text="pip install", tail=" first")],
                        ),
                    ],
                ),
                Node("tr", children=[Node("td", text="2"), Node("td", text="Verify output")]),
            ],
        )
        single_cell_notice = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[Node("td", attrs={"nowrap": "nowrap"}, text="Notice box")],
                )
            ],
        )
        isolated_inline_code_status_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node("td", text="1"),
                        Node("td", children=[Node("code", text="E42")]),
                    ],
                ),
                Node(
                    "tr",
                    children=[Node("td", text="2"), Node("td", text="Resolved")],
                ),
            ],
        )
        huge_digits = "9" * 4301
        huge_digit_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node("td", text=huge_digits),
                        Node("td", text="value"),
                    ],
                )
            ],
        )

        self.assertEqual(
            "| Line | Expr |\n| --- | --- |\n| 1 | x = 1 |",
            converter.convert(Node("div", children=[th_table])),
        )
        self.assertEqual(
            "|  |  |\n| --- | --- |\n| 1 | Alice |\n| 2 | Bob |",
            converter.convert(Node("div", children=[numbered_td_table])),
        )
        self.assertEqual(
            "|  |  |\n| --- | --- |\n| 1 | Run `pip install` first |\n| 2 | Verify output |",
            converter.convert(Node("div", children=[prose_inline_code_table])),
        )
        self.assertEqual(
            "|  |\n| --- |\n| Notice box |",
            converter.convert(Node("div", children=[single_cell_notice])),
        )
        self.assertEqual(
            "|  |  |\n| --- | --- |\n| 1 | `E42` |\n| 2 | Resolved |",
            converter.convert(Node("div", children=[isolated_inline_code_status_table])),
        )
        self.assertEqual(
            f"|  |  |\n| --- | --- |\n| {huge_digits} | value |",
            converter.convert(Node("div", children=[huge_digit_table])),
        )

    def test_inline_spans_in_headings_and_paragraphs_do_not_trigger_spurious_list_escapes(
        self,
    ):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=()):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return default

        converter = module.MarkdownConverter({})
        root = Node(
            "div",
            children=[
                Node(
                    "h3",
                    children=[Node("span", text="▍"), Node("span", text="1. 核心架构")],
                ),
                Node("h3", children=[Node("span", text="1. 直接编号标题")]),
                Node(
                    "p",
                    children=[Node("span", text="▍"), Node("span", text="1. 行中编号")],
                ),
                Node(
                    "p",
                    text="Prefix ",
                    children=[Node("span", text="- "), Node("span", text="not a list")],
                ),
                Node(
                    "p",
                    children=[
                        Node("span", text="1. "),
                        Node("span", text="line start escaped"),
                    ],
                ),
                Node(
                    "p",
                    children=[
                        Node("span", text="Hello", children=[Node("br")]),
                        Node("span", text="1. after br escaped"),
                    ],
                ),
                Node(
                    "p",
                    text="Intro",
                    children=[
                        Node("br"),
                        Node("span", text="="),
                        Node("span", text="="),
                    ],
                ),
                Node(
                    "p",
                    text="Intro2",
                    children=[
                        Node("br"),
                        Node("span", text="-"),
                        Node("span", text="-"),
                    ],
                ),
                Node(
                    "ul",
                    children=[
                        Node(
                            "li",
                            children=[
                                Node("span", text="▍"),
                                Node("span", text="1. list item"),
                            ],
                        )
                    ],
                ),
            ],
        )

        rendered = converter.convert(root)
        self.assertEqual(
            "### ▍1. 核心架构\n\n"
            "### 1. 直接编号标题\n\n"
            "▍1. 行中编号\n\n"
            "Prefix - not a list\n\n"
            "1\\. line start escaped\n\n"
            "Hello  \n"
            "1\\. after br escaped\n\n"
            "Intro  \n"
            "\\=\\=\n\n"
            "Intro2  \n"
            "\\-\\-\n\n"
            "- ▍1. list item",
            rendered,
        )

    def test_default_cache_dir_adapts_by_platform_and_supports_override(self):
        module = _load_fetch_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "home"
            custom = root / "custom-cache"
            xdg = root / "xdg-cache"
            local_app_data = root / "win-local"

            with mock.patch.object(module.Path, "home", return_value=home):
                with (
                    mock.patch.object(module.sys, "platform", "linux"),
                    mock.patch.dict(
                        module.os.environ,
                        {
                            "MP_ARTICLE_CACHE_DIR": str(custom),
                            "LOCALAPPDATA": str(local_app_data),
                            "XDG_CACHE_HOME": str(xdg),
                        },
                        clear=True,
                    ),
                ):
                    self.assertEqual(
                        (custom / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

                with (
                    mock.patch.object(module.sys, "platform", "win32"),
                    mock.patch.dict(module.os.environ, {}, clear=True),
                ):
                    self.assertEqual(
                        (home / "AppData" / "Local" / "mp-article-cache" / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

                with (
                    mock.patch.object(module.sys, "platform", "darwin"),
                    mock.patch.dict(
                        module.os.environ,
                        {"LOCALAPPDATA": str(local_app_data)},
                        clear=True,
                    ),
                ):
                    self.assertEqual(
                        (home / "Library" / "Caches" / "mp-article-cache" / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

                with (
                    mock.patch.object(module.sys, "platform", "linux"),
                    mock.patch.dict(
                        module.os.environ,
                        {
                            "LOCALAPPDATA": str(local_app_data),
                            "XDG_CACHE_HOME": str(xdg),
                        },
                        clear=True,
                    ),
                ):
                    self.assertEqual(
                        (xdg / "mp-article-cache" / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

                with (
                    mock.patch.object(module.sys, "platform", "linux"),
                    mock.patch.dict(
                        module.os.environ,
                        {"XDG_CACHE_HOME": "~/relative-xdg"},
                        clear=True,
                    ),
                ):
                    self.assertEqual(
                        (home / ".cache" / "mp-article-cache" / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

                with (
                    mock.patch.object(module.sys, "platform", "linux"),
                    mock.patch.dict(module.os.environ, {}, clear=True),
                ):
                    self.assertEqual(
                        (home / ".cache" / "mp-article-cache" / "sn1").resolve(),
                        module.choose_output_dir("sn1", None),
                    )

    def test_download_assets_concurrent_bounded_deterministic_and_isolated_sessions(
        self,
    ):
        module = _load_fetch_module()
        urls = [
            "https://mmbiz.qpic.cn/img1.png",
            "https://mmbiz.qpic.cn/img2.png",
            "https://mmbiz.qpic.cn/img3.jpg",
            "https://mmbiz.qpic.cn/img1.png",  # duplicate
            "https://mmbiz.qpic.cn/img4.webp",
            "https://mmbiz.qpic.cn/img5.png",
            "https://mmbiz.qpic.cn/img6.png",
        ]

        lock = threading.Lock()
        active = 0
        peak_active = 0
        created_sessions = []
        overlap_observed = threading.Event()
        img5_completed = threading.Event()
        sync_failures = []

        class FakeResponse:
            def __init__(self, url, status_code, content_type, body):
                self.url = url
                self.status_code = status_code
                self.headers = {"Content-Type": content_type}
                self._body = body
                self.closed = False

            def iter_content(self, *, chunk_size):
                yield self._body

            def close(self):
                self.closed = True

        class IsolatedSession:
            def __init__(self):
                self.closed = False
                self.responses = []
                self.thread_ids = set()

            def get(self, url, **kwargs):
                nonlocal active, peak_active
                self.thread_ids.add(threading.get_ident())
                with lock:
                    active += 1
                    peak_active = max(peak_active, active)
                    if active >= 2:
                        overlap_observed.set()
                try:
                    if url.endswith("img1.png") or url.endswith("img3.jpg"):
                        if not overlap_observed.wait(timeout=5.0):
                            sync_failures.append(f"overlap timeout on {url}")
                    if url.endswith("img2.png"):
                        if not img5_completed.wait(timeout=5.0):
                            sync_failures.append("img5 completion timeout on img2")
                        resp = FakeResponse(url, 404, "text/plain", b"")
                    elif url.endswith("img5.png"):
                        resp = FakeResponse(url, 403, "text/plain", b"")
                    else:
                        ctype = (
                            "image/jpeg"
                            if url.endswith(".jpg")
                            else "image/webp"
                            if url.endswith(".webp")
                            else "image/png"
                        )
                        resp = FakeResponse(url, 200, ctype, url.encode("utf-8"))
                    self.responses.append(resp)
                    return resp
                finally:
                    if url.endswith("img5.png"):
                        img5_completed.set()
                    with lock:
                        active -= 1

            def close(self):
                self.closed = True

        def fake_make_session():
            sess = IsolatedSession()
            with lock:
                created_sessions.append(sess)
            return sess

        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.object(module, "make_session", side_effect=fake_make_session),
        ):
            assets_dir = Path(temporary) / "assets"
            asset_map, warnings = module.download_assets(
                module.requests.Session(),
                urls,
                assets_dir,
                reuse_existing=False,
            )

            self.assertEqual([], sync_failures)
            self.assertEqual(
                {
                    "https://mmbiz.qpic.cn/img1.png": "assets/001.png",
                    "https://mmbiz.qpic.cn/img3.jpg": "assets/003.jpg",
                    "https://mmbiz.qpic.cn/img4.webp": "assets/004.webp",
                    "https://mmbiz.qpic.cn/img6.png": "assets/006.png",
                },
                asset_map,
            )
            self.assertEqual(2, len(warnings))
            self.assertIn("img2.png", warnings[0])
            self.assertIn("img5.png", warnings[1])
            self.assertGreaterEqual(peak_active, 2)
            self.assertLessEqual(peak_active, module.ASSET_DOWNLOAD_WORKERS)
            self.assertGreaterEqual(len(created_sessions), 2)
            self.assertLessEqual(len(created_sessions), module.ASSET_DOWNLOAD_WORKERS)
            self.assertEqual(
                len(created_sessions),
                len({id(sess) for sess in created_sessions}),
            )
            self.assertTrue(
                all(len(sess.thread_ids) == 1 for sess in created_sessions)
            )
            self.assertEqual(
                6,
                sum(len(sess.responses) for sess in created_sessions),
            )
            self.assertTrue(all(sess.closed for sess in created_sessions))
            self.assertTrue(
                all(resp.closed for sess in created_sessions for resp in sess.responses)
            )
            self.assertEqual(
                b"https://mmbiz.qpic.cn/img1.png",
                (assets_dir / "001.png").read_bytes(),
            )
            self.assertEqual(
                b"https://mmbiz.qpic.cn/img6.png",
                (assets_dir / "006.png").read_bytes(),
            )

    def test_download_assets_multi_url_keeps_mock_session_compatibility(self):
        module = _load_fetch_module()

        class StatefulResponse:
            def __init__(self, session, url, ctype):
                self._session = session
                self.url = url
                self.status_code = 200
                self.headers = {"Content-Type": ctype}
                self.closed = False

            def iter_content(self, *, chunk_size):
                # Reads mutable state on the shared session to ensure sequential execution.
                yield self._session.active_payload

            def close(self):
                self.closed = True

        class StatefulCustomMockSession:
            def __init__(self):
                self.calls = []
                self.active_payload = b""

            def get(self, url, **kwargs):
                self.calls.append(url)
                self.active_payload = url.encode("utf-8")
                ctype = "image/png" if url.endswith(".png") else "image/jpeg"
                return StatefulResponse(self, url, ctype)

        with (
            tempfile.TemporaryDirectory() as temporary,
            mock.patch.object(
                module,
                "make_session",
                side_effect=AssertionError("mock session must be reused"),
            ),
        ):
            assets_dir = Path(temporary) / "assets"
            session = StatefulCustomMockSession()
            asset_map, warnings = module.download_assets(
                session,
                [
                    "https://mmbiz.qpic.cn/a.jpg",
                    "https://mmbiz.qpic.cn/b.png",
                    "https://mmbiz.qpic.cn/c.jpg",
                ],
                assets_dir,
                reuse_existing=False,
            )

            self.assertEqual(
                {
                    "https://mmbiz.qpic.cn/a.jpg": "assets/001.jpg",
                    "https://mmbiz.qpic.cn/b.png": "assets/002.png",
                    "https://mmbiz.qpic.cn/c.jpg": "assets/003.jpg",
                },
                asset_map,
            )
            self.assertEqual([], warnings)
            self.assertEqual(3, len(session.calls))
            self.assertEqual(
                b"https://mmbiz.qpic.cn/a.jpg",
                (assets_dir / "001.jpg").read_bytes(),
            )
            self.assertEqual(
                b"https://mmbiz.qpic.cn/b.png",
                (assets_dir / "002.png").read_bytes(),
            )
            self.assertEqual(
                b"https://mmbiz.qpic.cn/c.jpg",
                (assets_dir / "003.jpg").read_bytes(),
            )

    def test_missing_runtime_dependencies_emit_parse_failed_json(self):
        module = _load_fetch_module()
        cases = (
            (None, None, "python -m pip install requests lxml", ("requests", "lxml")),
            (None, module.lxml_html, "python -m pip install requests", ("requests",)),
            (module.requests, None, "python -m pip install lxml", ("lxml",)),
        )
        for req_val, lxml_val, expected_cmd, expected_names in cases:
            with self.subTest(expected_cmd=expected_cmd):
                buffer = io.BytesIO()
                fake_stdout = types.SimpleNamespace(buffer=buffer)
                with (
                    mock.patch.object(module, "requests", req_val),
                    mock.patch.object(module, "lxml_html", lxml_val),
                    mock.patch.dict(module._DEPENDENCY_IMPORT_ERRORS, {}, clear=True),
                    mock.patch.object(module.sys, "stdout", fake_stdout),
                ):
                    exit_code = module.main(["https://mp.weixin.qq.com/s/dep_check"])
                self.assertEqual(1, exit_code)
                payload = json.loads(buffer.getvalue().decode("utf-8"))
                self.assertFalse(payload["ok"])
                self.assertEqual("PARSE_FAILED", payload["error_code"])
                self.assertEqual("https://mp.weixin.qq.com/s/dep_check", payload["url"])
                self.assertIn(expected_cmd, payload["message"])
                for pkg in expected_names:
                    self.assertIn(pkg, payload["message"])

        # Broken dependency load error (e.g. missing DLL or transitive dep) preserves diagnostic
        # without falsely instructing `pip install lxml`.
        buffer = io.BytesIO()
        fake_stdout = types.SimpleNamespace(buffer=buffer)
        with (
            mock.patch.object(module, "lxml_html", None),
            mock.patch.dict(
                module._DEPENDENCY_IMPORT_ERRORS,
                {"lxml": (False, "DLL load failed while importing etree")},
                clear=True,
            ),
            mock.patch.object(module.sys, "stdout", fake_stdout),
        ):
            exit_code = module.main(["https://mp.weixin.qq.com/s/broken_dll"])
        self.assertEqual(1, exit_code)
        payload = json.loads(buffer.getvalue().decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertEqual("PARSE_FAILED", payload["error_code"])
        self.assertIn("DLL load failed while importing etree", payload["message"])
        self.assertNotIn("pip install lxml", payload["message"])

        # Also verify fresh import with blocked requests/lxml does not raise ModuleNotFoundError.
        module_name = "_wechat_missing_deps_import_target"
        script_path = SKILL_ROOT / "scripts" / "fetch_mp_article.py"
        spec = importlib.util.spec_from_file_location(module_name, script_path)
        fresh_module = importlib.util.module_from_spec(spec)
        previous_bytecode_setting = sys.dont_write_bytecode
        sys.dont_write_bytecode = True
        try:
            with mock.patch.dict(
                sys.modules,
                {
                    module_name: fresh_module,
                    "requests": None,
                    "lxml": None,
                    "lxml.etree": None,
                    "lxml.html": None,
                },
            ):
                spec.loader.exec_module(fresh_module)
        finally:
            sys.dont_write_bytecode = previous_bytecode_setting

        buffer = io.BytesIO()
        fake_stdout = types.SimpleNamespace(buffer=buffer)
        with mock.patch.object(fresh_module.sys, "stdout", fake_stdout):
            exit_code = fresh_module.main(["https://mp.weixin.qq.com/s/clean_env"])
        self.assertEqual(1, exit_code)
        payload = json.loads(buffer.getvalue().decode("utf-8"))
        self.assertFalse(payload["ok"])
        self.assertEqual("PARSE_FAILED", payload["error_code"])
        self.assertIn("python -m pip install requests lxml", payload["message"])

    def test_metadata_extractors_enforce_word_boundaries_and_skip_partial_matches(self):
        module = _load_fetch_module()

        noisy_account = (
            'myvar nickname = htmlDecode("Wrong1"); '
            '$var nickname = htmlDecode("WrongDollar"); '
            'other_nick_name: JsDecode("Wrong2"); '
            '$nick_name: JsDecode("WrongDollar2"); '
            'var nickname = htmlDecode("Real Account");'
        )
        self.assertEqual("Real Account", module._extract_account(noisy_account))

        quoted_account = 'x_nick_name": "Wrong", $nick_name": "Wrong2", "nick_name": "Quoted Account"'
        self.assertEqual("Quoted Account", module._extract_account(quoted_account))

        # Empty first match of a higher-priority pattern falls back to the next
        # pattern rather than scanning later article-body matches.
        empty_first_account = (
            'var nickname = htmlDecode(""); '
            'nick_name: JsDecode("Fallback Account"); '
            'var nickname = htmlDecode("Body Fake");'
        )
        self.assertEqual("Fallback Account", module._extract_account(empty_first_account))

        # Unclosed backslash runs must fail in linear time without ReDoS backtracking.
        adversarial = (
            'xnick_name: JsDecode("' + ("\\" * 5000) + 'unclosed '
            'var nickname = htmlDecode("' + ("\\" * 5000) + 'unclosed '
            '"nick_name": "' + ("\\" * 5000) + 'unclosed'
        )
        self.assertEqual("", module._extract_account(adversarial))

        noisy_ts = (
            'myvar ct = "1111111111"; '
            '$ct = "1111111112"; '
            'last_create_time: "2222222222"; '
            '$create_time: 2222222223; '
            'var ct = "1795086100";'
        )
        self.assertEqual(1795086100, module._extract_timestamp(noisy_ts))

        quoted_ts = (
            'prev_create_time: 1111111111, '
            '$create_time: 1111111112, '
            '"create_time": "1795086100"'
        )
        self.assertEqual(1795086100, module._extract_timestamp(quoted_ts))

    def test_code_table_gutter_line_numbers_excluded_from_char_count(self):
        module = _load_fetch_module()

        class Node:
            def __init__(self, tag, text="", tail="", children=(), attrs=None):
                self.tag = tag
                self.text = text
                self.tail = tail
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

            def xpath(self, query):
                if query == ".//tr":
                    return [c for c in self._children if c.tag == "tr"]
                return []

        code_table = Node(
            "table",
            children=[
                Node(
                    "tr",
                    children=[
                        Node("td", children=[Node("p", text="90"), Node("p", text="91")]),
                        Node(
                            "td",
                            attrs={"style": "font-family: Consolas, monospace;"},
                            children=[Node("p", text="x=1"), Node("p", text="y=2")],
                        ),
                    ],
                )
            ],
        )
        data_table = Node(
            "table",
            children=[
                Node("tr", children=[Node("td", text="1"), Node("td", text="Alice")]),
                Node("tr", children=[Node("td", text="2"), Node("td", text="Bob")]),
            ],
        )
        code_text = module._renderable_text_content(Node("div", children=[code_table]))
        self.assertEqual("x=1y=2", module._WHITESPACE_RE.sub("", code_text))

        data_text = module._renderable_text_content(Node("div", children=[data_table]))
        self.assertEqual("1Alice2Bob", module._WHITESPACE_RE.sub("", data_text))

        try:
            from lxml import html as real_lxml_html
        except ImportError:
            return
        real_doc = real_lxml_html.fromstring(
            "<div><table><tbody><tr>"
            "<td><section><span>90</span><br><span>91</span></section></td>"
            "<td style='font-family: Consolas, monospace;'>"
            "<section><span>def f():</span><br><span>    return 1</span></section>"
            "</td>"
            "</tr></tbody></table></div>"
        )
        real_text = module._renderable_text_content(real_doc)
        self.assertEqual("deff():return1", module._WHITESPACE_RE.sub("", real_text))

        # Nested code table inside an outer data table: outer renderer must not
        # emit the inner table's rows or gutter numbers as outer table rows.
        nested_doc = real_lxml_html.fromstring(
            "<div><table>"
            "<thead><tr><th>Example</th></tr></thead>"
            "<tbody><tr><td>"
            "<table><tbody><tr>"
            "<td><section><span>90</span><br><span>91</span></section></td>"
            "<td style='font-family: Consolas, monospace;'>"
            "<section><span>x = 1</span><br><span>y = 2</span></section>"
            "</td>"
            "</tr></tbody></table>"
            "</td></tr></tbody>"
            "</table></div>"
        )
        nested_text = module._WHITESPACE_RE.sub("", module._renderable_text_content(nested_doc))
        self.assertEqual("Examplex=1y=2", nested_text)
        nested_md = module.MarkdownConverter({}).convert(nested_doc)
        self.assertNotIn("90", nested_md)
        self.assertIn("Example", nested_md)
        self.assertIn("x = 1", nested_md)
        self.assertEqual(3, len(nested_md.splitlines()))

    def test_detect_code_language_visits_shared_subtrees_once_and_preserves_priority(self):
        module = _load_fetch_module()
        iter_counts = {}

        class TrackedNode:
            def __init__(self, tag, children=(), attrs=None):
                self.tag = tag
                self._children = list(children)
                self._attrs = attrs or {}

            def __iter__(self):
                iter_counts[id(self)] = iter_counts.get(id(self), 0) + 1
                return iter(self._children)

            def get(self, key, default=None):
                return self._attrs.get(key, default)

        code_el = TrackedNode("code", attrs={"class": "language-python"})
        pre_el = TrackedNode("pre", children=[code_el], attrs={"class": "language-bash"})
        right_cell = TrackedNode("td", children=[pre_el])
        left_cell = TrackedNode("td")
        row = TrackedNode("tr", children=[left_cell, right_cell])
        table = TrackedNode("table", children=[row], attrs={"class": "language-text"})

        self.assertEqual("python", module._detect_code_language(right_cell, row, table))
        self.assertEqual(1, iter_counts[id(right_cell)])
        self.assertEqual(1, iter_counts[id(pre_el)])
        self.assertEqual(1, iter_counts[id(code_el)])

        table_with_data_lang = TrackedNode(
            "table",
            children=[row],
            attrs={"data-lang": "rust", "class": "language-text"},
        )
        self.assertEqual(
            "rust",
            module._detect_code_language(right_cell, row, table_with_data_lang),
        )


if __name__ == "__main__":
    unittest.main()
