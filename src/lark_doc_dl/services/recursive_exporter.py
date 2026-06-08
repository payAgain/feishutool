"""Recursive exporter for Feishu/Lark documents.

Two entry points:
- ``export_from_markdown`` — link-based recursion (parses Markdown links).
- ``export_from_url`` — API-based recursion (uses wiki API to discover
  child pages).  This is the correct choice for "子页面目录" exports
  where the Markdown output contains no child links.
"""

from __future__ import annotations

import os
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from lark_doc_dl.models.document import (
    DocumentModel,
    ExportFormat,
    ExportStatus,
    ExportTask,
)
from lark_doc_dl.services.export_engine import ExportEngine
from lark_doc_dl.services.search_service import SearchService


# ── Data types ──────────────────────────────────────────────────────


@dataclass(frozen=True)
class FeishuLink:
    """A Feishu document link discovered in Markdown content."""

    title: str
    url: str
    token: str
    doc_type: str


@dataclass
class RecursiveExportItem:
    """One processed document in a recursive export run."""

    link: FeishuLink
    depth: int
    task: ExportTask | None = None
    status: str = "pending"
    message: str = ""


@dataclass
class RecursiveExportResult:
    """Summary for a recursive export run."""

    entry_path: Path
    output_dir: Path
    max_depth: int
    items: list[RecursiveExportItem] = field(default_factory=list)
    skipped: list[RecursiveExportItem] = field(default_factory=list)
    failures: list[RecursiveExportItem] = field(default_factory=list)

    @property
    def discovered_count(self) -> int:
        return len(self.items) + len(self.skipped) + len(self.failures)

    @property
    def exported_count(self) -> int:
        return len([item for item in self.items if item.status == "completed"])

    @property
    def skipped_count(self) -> int:
        return len(self.skipped)

    @property
    def failed_count(self) -> int:
        return len(self.failures)

    def to_markdown(self) -> str:
        """Render a human-readable run report."""
        entry_display = self.entry_path
        lines = [
            "# 飞书文档递归导出报告",
            "",
            f"- 入口: `{entry_display}`",
            f"- 输出目录: `{self.output_dir}`",
            f"- 最大深度: {self.max_depth}",
            f"- 发现链接: {self.discovered_count}",
            f"- 成功导出: {self.exported_count}",
            f"- 跳过重复: {self.skipped_count}",
            f"- 失败数量: {self.failed_count}",
            "",
            "## 成功导出",
            "",
        ]
        for item in self.items:
            if item.status != "completed":
                continue
            output_path = item.task.output_path if item.task else ""
            lines.append(
                f"- depth={item.depth} `{item.link.title}` "
                f"({item.link.doc_type}) → `{output_path}`"
            )
        if not any(item.status == "completed" for item in self.items):
            lines.append("- 无")

        lines.extend(["", "## 跳过重复", ""])
        for item in self.skipped:
            lines.append(f"- depth={item.depth} `{item.link.title}` token={item.link.token}")
        if not self.skipped:
            lines.append("- 无")

        lines.extend(["", "## 失败", ""])
        for item in self.failures:
            lines.append(
                f"- depth={item.depth} `{item.link.title}` "
                f"token={item.link.token}: {item.message}"
            )
        if not self.failures:
            lines.append("- 无")

        return "\n".join(lines) + "\n"


# ── URL parsing helpers ─────────────────────────────────────────────


_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
_PLAIN_URL_RE = re.compile(r"(?<!\()https?://[^\s<>)\]]+")
_SUPPORTED_HOST_RE = re.compile(r"(^|\.)(feishu\.cn|larksuite\.com)$", re.IGNORECASE)
# Match <mention-doc token="XXX" type="wiki">title</mention-doc>
_MENTION_DOC_RE = re.compile(
    r'<mention-doc\s+token="([^"]+)"\s+type="([^"]+)"[^>]*>(.*?)</mention-doc>',
    re.IGNORECASE,
)


def _sanitize_dirname(title: str, max_len: int = 40) -> str:
    """Convert a section title into a short filesystem-safe directory name."""
    sanitized = re.sub(r'[<>:"/\\|?*：？（）【】]', '', title)
    sanitized = re.sub(r'\s+', ' ', sanitized).strip()
    if len(sanitized) > max_len:
        sanitized = sanitized[:max_len].rstrip()
    return sanitized or "section"


def _strip_url(url: str) -> str:
    return url.strip().rstrip(".,;，。；")


def _is_feishu_host(host: str) -> bool:
    return bool(_SUPPORTED_HOST_RE.search(host or ""))


def _detect_doc_type_and_token(url: str) -> tuple[str, str] | None:
    parsed = urlparse(url)
    if not _is_feishu_host(parsed.netloc):
        return None

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return None

    type_part = parts[0].lower()
    token = parts[1]
    type_map = {
        "doc": "doc",
        "docs": "doc",
        "docx": "docx",
        "sheets": "sheet",
        "sheet": "sheet",
        "base": "bitable",
        "bitable": "bitable",
        "wiki": "wiki",      # wiki → node_token, resolved via get_node
    }
    doc_type = type_map.get(type_part)
    if not doc_type or not token:
        return None

    # Detect export-ready doc_type (wiki pages are actually docx)
    export_type_map = {
        "doc": "doc",
        "docs": "doc",
        "docx": "docx",
        "sheets": "sheet",
        "sheet": "sheet",
        "base": "bitable",
        "bitable": "bitable",
        "wiki": "docx",
    }
    export_type = export_type_map.get(type_part, "docx")
    return doc_type, token, export_type


def extract_feishu_links(markdown: str) -> list[FeishuLink]:
    """Extract Feishu/Lark document links from Markdown content."""
    discovered: list[tuple[int, int, FeishuLink]] = []
    markdown_spans: list[tuple[int, int]] = []

    for match in _MARKDOWN_LINK_RE.finditer(markdown):
        title = match.group(1).strip()
        url = _strip_url(match.group(2))
        detected = _detect_doc_type_and_token(url)
        if not detected:
            continue
        raw_type, token, export_type = detected
        markdown_spans.append(match.span())
        discovered.append((match.start(), len(discovered), FeishuLink(
            title=title or token,
            url=url,
            token=token,
            doc_type=export_type,
        )))

    for match in _PLAIN_URL_RE.finditer(markdown):
        if any(start <= match.start() < end for start, end in markdown_spans):
            continue
        url = _strip_url(match.group(0))
        detected = _detect_doc_type_and_token(url)
        if not detected:
            continue
        raw_type, token, export_type = detected
        discovered.append((match.start(), len(discovered), FeishuLink(
            title=token,
            url=url,
            token=token,
            doc_type=export_type,
        )))

    links: list[FeishuLink] = []
    seen_urls: set[str] = set()
    for _, _, link in sorted(discovered, key=lambda item: (item[0], item[1])):
        if link.url in seen_urls:
            continue
        seen_urls.add(link.url)
        links.append(link)

    return links


def extract_mention_links(markdown: str) -> list[FeishuLink]:
    """Extract ``<mention-doc>`` references from exported Markdown.

    These are wiki-style mentions that reference child/referenced docs.
    Tokens are wiki node tokens and need to be resolved via
    ``get_wiki_node_info`` before export.
    """
    links: list[FeishuLink] = []
    seen: set[str] = set()
    for match in _MENTION_DOC_RE.finditer(markdown):
        token = match.group(1)
        ref_type = match.group(2)  # "wiki" or "docx"
        title = match.group(3).strip()
        if token in seen:
            continue
        seen.add(token)
        # Resolve doc_type: wiki mentions are docx pages
        doc_type = "docx" if ref_type == "wiki" else ref_type
        links.append(FeishuLink(
            title=title or token,
            url="",  # no URL available for mention-doc
            token=token,
            doc_type=doc_type,
        ))
    return links


# ── RecursiveExporter ────────────────────────────────────────────────


class RecursiveExporter:
    """Recursively export Feishu documents referenced by Markdown files.

    Two entry strategies:

    - **Link-based** (``export_from_markdown``): parse Markdown links and
      export referenced documents.  Suitable for documents that embed
      actual ``[title](url)`` links to other docs.

    - **API-based** (``export_from_url``): use the wiki API to discover
      child pages.  This is the correct choice for "子页面目录" exports
      where lark-cli outputs a flat Markdown without child links.
    """

    def __init__(self, engine: ExportEngine | None = None) -> None:
        self._engine = engine or ExportEngine()
        self._search = SearchService()
        # Cache: node/obj token → {obj_token, obj_type, title} to
        # avoid repeated get_wiki_node_info calls for the same token.
        self._wiki_info_cache: dict[str, dict] = {}

    # ── Link-based entry (legacy) ────────────────────────────────────

    def export_from_markdown(
        self,
        entry_md: str | Path,
        output_dir: str | Path,
        *,
        fmt: ExportFormat = ExportFormat.MARKDOWN,
        max_depth: int = 3,
        on_progress=None,
    ) -> RecursiveExportResult:
        """Export all Feishu documents referenced from a local Markdown file."""
        entry_path = Path(entry_md)
        output_path = Path(output_dir)
        result = RecursiveExportResult(
            entry_path=entry_path,
            output_dir=output_path,
            max_depth=max_depth,
        )

        if not entry_path.exists():
            raise FileNotFoundError(f"入口 Markdown 不存在: {entry_path}")

        output_path.mkdir(parents=True, exist_ok=True)
        initial_links = extract_feishu_links(entry_path.read_text(encoding="utf-8", errors="replace"))
        # Queue item: (link, depth, node_token, space_id, parent_dir)
        queue: deque[tuple[FeishuLink, int, str, str, Path]] = deque(
            (link, 1, "", "", Path(".")) for link in initial_links
        )
        visited_tokens: set[str] = set()

        while queue:
            link, depth, _node_token, _space_id, parent_dir = queue.popleft()
            item = RecursiveExportItem(link=link, depth=depth)

            self._emit_progress(on_progress, result, item)

            if link.token in visited_tokens:
                item.status = "skipped"
                item.message = "重复引用，已跳过"
                result.skipped.append(item)
                self._emit_progress(on_progress, result, item)
                continue

            visited_tokens.add(link.token)

            try:
                task = self._export_one(link, output_path, fmt, parent_dir)
                self._record_result(task, item, result, on_progress)

                # Link-based recursion: parse exported Markdown for embedded links
                if fmt == ExportFormat.MARKDOWN and depth < max_depth and task.output_path:
                    child_path = Path(task.output_path)
                    if child_path.exists() and child_path.suffix.lower() == ".md":
                        child_text = child_path.read_text(encoding="utf-8", errors="replace")
                        for child_link in extract_feishu_links(child_text):
                            # Don't filter by visited_tokens here — the main
                            # loop handles dedup and records "skipped" items.
                            queue.append((child_link, depth + 1, "", "", parent_dir))
            except Exception as e:
                item.status = "failed"
                item.message = str(e)
                result.failures.append(item)
                self._emit_progress(on_progress, result, item)

        return result

    # ── API-based entry (new) ────────────────────────────────────────

    def export_from_url(
        self,
        url: str,
        output_dir: str | Path,
        *,
        fmt: ExportFormat = ExportFormat.MARKDOWN,
        max_depth: int = 3,
        on_progress=None,
    ) -> RecursiveExportResult:
        """Export a Feishu document and its child pages via wiki API.

        This is the correct entry for "子页面目录" pages whose exported
        Markdown does not contain embedded links.

        Args:
            url: Full Feishu URL (supports ``/wiki/``, ``/docx/``,
                 ``/sheets/``, ``/base/``, etc.).
            output_dir: Local directory for exported files.
            fmt: Export format (default Markdown).
            max_depth: Maximum recursion depth (default 3).
            on_progress: Optional callback ``fn(result, item)``.

        Returns:
            RecursiveExportResult with all discovered/exported documents.

        Raises:
            ValueError: URL cannot be parsed or resolved.
        """
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)

        # ── 1. Parse and resolve URL ─────────────────────────────────
        parsed_result = _detect_doc_type_and_token(url)
        if not parsed_result:
            raise ValueError(f"无法解析飞书 URL: {url}")
        raw_type, token, export_type = parsed_result

        # ── 2. Resolve wiki node info ────────────────────────────────
        # For wiki URLs the token is a node_token → no obj_type needed.
        # For document URLs the token is an obj_token → pass obj_type.
        node_info: dict = {}
        if raw_type == "wiki":
            node_info = self._search.get_wiki_node_info(token)
        else:
            node_info = self._search.get_wiki_node_info(token, obj_type=export_type)

        title = node_info.get("title", token)
        obj_token = node_info.get("obj_token", token)
        obj_type = node_info.get("obj_type", export_type)
        result = RecursiveExportResult(
            entry_path=Path(url),
            output_dir=output_path,
            max_depth=max_depth,
        )

        # ── 3. Build initial queue ───────────────────────────────────
        entry_link = FeishuLink(
            title=title,
            url=url,
            token=obj_token,
            doc_type=obj_type,
        )

        # Queue item: (link, depth, node_token, space_id, parent_dir)
        entry_node_token = node_info.get("node_token", "")
        entry_space_id = node_info.get("space_id", "")
        queue: deque[tuple[FeishuLink, int, str, str, Path]] = deque()
        queue.append((entry_link, 1, entry_node_token, entry_space_id, Path(".")))

        visited_tokens: set[str] = set()

        while queue:
            link, depth, node_token, space_id, parent_dir = queue.popleft()
            item = RecursiveExportItem(link=link, depth=depth)

            self._emit_progress(on_progress, result, item)

            if link.token in visited_tokens:
                item.status = "skipped"
                item.message = "重复引用，已跳过"
                result.skipped.append(item)
                self._emit_progress(on_progress, result, item)
                continue

            visited_tokens.add(link.token)

            try:
                task = self._export_one(link, output_path, fmt, parent_dir)
                self._record_result(task, item, result, on_progress)
            except Exception as e:
                item.status = "failed"
                item.message = str(e)
                result.failures.append(item)
                self._emit_progress(on_progress, result, item)

            # ── 4. Discover children via wiki API ────────────────────
            if depth < max_depth and node_token and space_id:
                self._discover_wiki_children(
                    space_id, node_token, depth + 1,
                    queue, visited_tokens, link.title, parent_dir,
                )

            # ── 5. Post-process: replace <mention-doc> with relative links ──
            self._post_process_links(output_path, result)

        return result

    # ── Internal helpers ───────────────────────────────────────────────

    def _resolve_mention_link(self, link: FeishuLink) -> FeishuLink | None:
        """Resolve a ``<mention-doc>`` wiki token to an exportable obj_token.

        Uses an internal cache to avoid repeated API calls for the same token.
        Returns a new ``FeishuLink`` with resolved token, or None on failure.
        """
        # Check cache first
        if link.token in self._wiki_info_cache:
            info = self._wiki_info_cache[link.token]
            obj_token = info.get("obj_token", "")
            if not obj_token:
                return None
            return FeishuLink(
                title=info.get("title", link.title),
                url=link.url,
                token=obj_token,
                doc_type=info.get("obj_type", link.doc_type),
            )

        try:
            info = self._search.get_wiki_node_info(link.token, obj_type=link.doc_type)
            self._wiki_info_cache[link.token] = info  # cache even empty results
            obj_token = info.get("obj_token", "")
            obj_type = info.get("obj_type", link.doc_type)
            title = info.get("title", link.title)
            if not obj_token:
                return None
            return FeishuLink(
                title=title,
                url=link.url,
                token=obj_token,
                doc_type=obj_type,
            )
        except Exception:
            # Cache failures too, to avoid retrying
            self._wiki_info_cache[link.token] = {}
            return None

    def _post_process_links(
        self,
        output_path: Path,
        result: RecursiveExportResult,
    ) -> None:
        """Replace ``<mention-doc>`` tags in exported markdown with relative links.

        Builds a token → relative path map from exported items, then
        walks all exported .md files and rewrites mention tags into
        standard Markdown ``[title](./relative/path.md)`` links.
        """
        # Build token → relative path map
        token_path_map: dict[str, str] = {}
        for item in result.items:
            if item.task and item.task.output_path:
                rel = Path(item.task.output_path).relative_to(output_path)
                token_path_map[item.link.token] = rel.as_posix()

        if not token_path_map:
            return

        # Walk all exported .md files
        for md_file in output_path.rglob("*.md"):
            content = md_file.read_text(encoding="utf-8")

            def _replacer(m: re.Match) -> str:
                token = m.group(1)
                title = m.group(3).strip()
                rel_path = token_path_map.get(token)
                if rel_path:
                    # Compute relative path from current file to target
                    try:
                        from_md_dir = md_file.parent
                        target = output_path / rel_path
                        link_path = Path(os.path.relpath(target, from_md_dir)).as_posix()
                    except ValueError:
                        link_path = rel_path
                    display = title or token
                    return f"[{display}]({link_path})"
                # Token not in map → keep original tag as-is
                return m.group(0)

            new_content = _MENTION_DOC_RE.sub(_replacer, content)
            if new_content != content:
                md_file.write_text(new_content, encoding="utf-8")

    def _export_one(
        self,
        link: FeishuLink,
        output_path: Path,
        fmt: ExportFormat,
        sub_dir: Path | None = None,
    ) -> ExportTask:
        """Export a single document into *output_path* / *sub_dir*."""
        target_dir = output_path
        if sub_dir and sub_dir != Path("."):
            target_dir = output_path / sub_dir
            target_dir.mkdir(parents=True, exist_ok=True)
        doc = DocumentModel(
            token=link.token,
            title=link.title,
            doc_type=link.doc_type,
            url=link.url,
            source="recursive",
        )
        return self._engine.export_document(
            doc,
            fmt=fmt,
            output_dir=str(target_dir),
            on_progress=None,
        )

    def _record_result(
        self,
        task: ExportTask,
        item: RecursiveExportItem,
        result: RecursiveExportResult,
        on_progress,
    ) -> None:
        """Update item/result based on task outcome."""
        item.task = task
        if task.status != ExportStatus.COMPLETED:
            item.status = "failed"
            item.message = task.error or task.message or "导出失败"
            result.failures.append(item)
        else:
            item.status = "completed"
            item.message = "导出完成"
            result.items.append(item)
        self._emit_progress(on_progress, result, item)

    def _discover_wiki_children(
        self,
        space_id: str,
        parent_node_token: str,
        next_depth: int,
        queue: deque,
        visited_tokens: set[str],
        parent_title: str = "",
        parent_dir: Path | None = None,
    ) -> None:
        """Discover child pages via wiki API and enqueue them.

        Child pages are placed in a subdirectory named after *parent_title*
        under *parent_dir*.
        """
        try:
            children = self._search.list_wiki_children(space_id, parent_node_token)
        except Exception:
            return  # non-fatal; API may not be available

        # Determine subdirectory for children
        sub_dir = parent_dir or Path(".")
        if parent_title:
            sub_dir = sub_dir / _sanitize_dirname(parent_title)

        for child in children:
            if child.token in visited_tokens:
                continue

            child_link = FeishuLink(
                title=child.title,
                url=child.url,
                token=child.token,
                doc_type=child.doc_type,
            )
            # For wiki children, resolve node info so we can recurse deeper
            child_node_token = ""
            child_space_id = ""
            try:
                child_node_info = self._search.get_wiki_node_info(
                    child.token, obj_type=child.doc_type,
                )
                child_node_token = child_node_info.get("node_token", "")
                child_has_child = child_node_info.get("has_child", False)
                # Only pass space_id if the child actually has children
                if child_has_child:
                    child_space_id = child_node_info.get("space_id", "")
            except Exception:
                pass

            queue.append((child_link, next_depth, child_node_token, child_space_id, sub_dir))

    @staticmethod
    def _emit_progress(on_progress, result: RecursiveExportResult, item: RecursiveExportItem) -> None:
        if on_progress:
            on_progress(result, item)
