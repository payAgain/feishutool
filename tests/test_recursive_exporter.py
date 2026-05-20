from pathlib import Path
from unittest.mock import MagicMock, patch

from lark_doc_dl.models.document import ExportFormat, ExportStatus, ExportTask
from lark_doc_dl.services.recursive_exporter import (
    RecursiveExporter,
    FeishuLink,
    extract_feishu_links,
)


def test_extract_feishu_links_detects_markdown_and_plain_urls():
    content = """
    - [Go 面试](https://example.feishu.cn/docx/ABC123?from=from_copylink)
    - 表格: https://example.feishu.cn/sheets/SHEET456
    - [多维表格](https://example.feishu.cn/base/BITABLE789)
    """

    links = extract_feishu_links(content)

    assert [(link.title, link.token, link.doc_type) for link in links] == [
        ("Go 面试", "ABC123", "docx"),
        ("SHEET456", "SHEET456", "sheet"),
        ("多维表格", "BITABLE789", "bitable"),
    ]


def test_recursive_exporter_exports_discovered_links_and_recurses(tmp_path):
    root = tmp_path / "root.md"
    root.write_text(
        "[Child A](https://example.feishu.cn/docx/TOKEN_A)\n"
        "[Child B](https://example.feishu.cn/sheets/TOKEN_B)\n",
        encoding="utf-8",
    )

    exported_a = tmp_path / "Child A.md"
    exported_b = tmp_path / "Child B.md"
    calls = []

    class FakeEngine:
        def export_document(self, doc, fmt, output_dir, on_progress=None):
            calls.append((doc.token, doc.title, doc.doc_type, fmt, Path(output_dir)))
            output_path = exported_a if doc.token == "TOKEN_A" else exported_b
            if doc.token == "TOKEN_A":
                output_path.write_text(
                    "[Grand child](https://example.feishu.cn/docx/TOKEN_C)\n"
                    "[Back to A](https://example.feishu.cn/docx/TOKEN_A)\n",
                    encoding="utf-8",
                )
            else:
                output_path.write_text("no more links", encoding="utf-8")
            return ExportTask(
                doc=doc,
                fmt=fmt,
                status=ExportStatus.COMPLETED,
                progress=100,
                output_path=str(output_path),
                output_dir=str(output_dir),
            )

    exporter = RecursiveExporter(engine=FakeEngine())

    result = exporter.export_from_markdown(
        root,
        output_dir=tmp_path,
        fmt=ExportFormat.MARKDOWN,
        max_depth=2,
    )

    assert [call[0] for call in calls] == ["TOKEN_A", "TOKEN_B", "TOKEN_C"]
    assert result.discovered_count == 4
    assert result.exported_count == 3
    assert result.skipped_count == 1
    assert result.failed_count == 0


# ── export_from_url API-based tests ─────────────────────────────


def test_export_from_url_with_wiki_children(tmp_path):
    """export_from_url resolves URL, exports entry, discovers children via wiki API."""
    entry_url = "https://example.feishu.cn/wiki/WIKI_ENTRY"
    calls = []
    discovered_child_tokens = []

    class FakeEngine:
        def export_document(self, doc, fmt, output_dir, on_progress=None):
            calls.append((doc.token, doc.doc_type))
            out = tmp_path / f"{doc.title}.md"
            out.write_text(f"# {doc.title}\n", encoding="utf-8")
            return ExportTask(
                doc=doc, fmt=fmt,
                status=ExportStatus.COMPLETED, progress=100,
                output_path=str(out), output_dir=str(output_dir),
            )

    # Mock SearchService to return wiki children
    def fake_get_wiki_node_info(token, obj_type=""):
        if token == "WIKI_ENTRY":
            return {
                "node_token": "WIKI_NODE_ENTRY",
                "obj_token": "DOC_ENTRY",
                "obj_type": "docx",
                "space_id": "SPACE_123",
                "has_child": True,
                "title": "根目录",
            }
        if token == "DOC_CHILD_1":
            return {
                "node_token": "WIKI_NODE_C1",
                "obj_token": "DOC_CHILD_1",
                "obj_type": "docx",
                "space_id": "SPACE_123",
                "has_child": False,
                "title": "子页面一",
            }
        if token == "DOC_CHILD_2":
            return {
                "node_token": "WIKI_NODE_C2",
                "obj_token": "DOC_CHILD_2",
                "obj_type": "docx",
                "space_id": "SPACE_123",
                "has_child": False,
                "title": "子页面二",
            }
        return {}

    def fake_list_wiki_children(space_id, parent_node_token, page_size=50):
        if parent_node_token == "WIKI_NODE_ENTRY":
            discovered_child_tokens.extend(["DOC_CHILD_1", "DOC_CHILD_2"])
            return [
                type("_Node", (), {"token": "DOC_CHILD_1", "title": "子页面一",
                                    "doc_type": "docx", "url": ""})(),
                type("_Node", (), {"token": "DOC_CHILD_2", "title": "子页面二",
                                    "doc_type": "docx", "url": ""})(),
            ]
        return []

    exporter = RecursiveExporter(engine=FakeEngine())
    # Monkey-patch SearchService
    exporter._search = MagicMock()
    exporter._search.get_wiki_node_info = fake_get_wiki_node_info
    exporter._search.list_wiki_children = fake_list_wiki_children

    result = exporter.export_from_url(
        entry_url,
        output_dir=tmp_path,
        fmt=ExportFormat.MARKDOWN,
        max_depth=2,
    )

    # Entry doc exported + 2 children exported
    assert len(calls) == 3
    assert calls[0] == ("DOC_ENTRY", "docx")
    # Order of children depends on traversal, just check they're both there
    exported_tokens = [c[0] for c in calls]
    assert "DOC_CHILD_1" in exported_tokens
    assert "DOC_CHILD_2" in exported_tokens

    assert result.exported_count == 3
    assert result.skipped_count == 0
    assert result.failed_count == 0


def test_export_from_url_normal_doc_no_wiki(tmp_path):
    """URL that is not a wiki page falls back to link-based recursion."""
    url = "https://example.feishu.cn/docx/TOKEN_X"
    calls = []

    class FakeEngine:
        def export_document(self, doc, fmt, output_dir, on_progress=None):
            calls.append(doc.token)
            out = tmp_path / f"{doc.title}.md"
            # Include a link for fallback recursion
            out.write_text(
                "[Child](https://example.feishu.cn/docx/TOKEN_Y)\n",
                encoding="utf-8",
            )
            return ExportTask(
                doc=doc, fmt=fmt,
                status=ExportStatus.COMPLETED, progress=100,
                output_path=str(out), output_dir=str(output_dir),
            )

    exporter = RecursiveExporter(engine=FakeEngine())
    # No wiki node found
    exporter._search = MagicMock()
    exporter._search.get_wiki_node_info = MagicMock(return_value={})

    result = exporter.export_from_url(
        url,
        output_dir=tmp_path,
        fmt=ExportFormat.MARKDOWN,
        max_depth=2,
    )

    assert calls == ["TOKEN_X", "TOKEN_Y"]
    assert result.exported_count == 2
    assert result.skipped_count == 0
    assert result.failed_count == 0


def test_export_from_url_invalid_url():
    """Non-Feishu URL raises ValueError."""
    exporter = RecursiveExporter(engine=MagicMock())
    from pathlib import Path
    try:
        exporter.export_from_url("https://example.com/not-feishu", Path("/tmp"))
        assert False, "Expected ValueError"
    except ValueError:
        pass
