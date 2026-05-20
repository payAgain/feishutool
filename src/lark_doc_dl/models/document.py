"""Document and export task data models."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class ExportFormat(str, Enum):
    MARKDOWN = "markdown"
    PDF = "pdf"
    DOCX = "docx"
    XLSX = "xlsx"
    CSV = "csv"

    @classmethod
    def display_names(cls) -> dict[str, str]:
        return {
            cls.MARKDOWN.value: "Markdown (.md)",
            cls.PDF.value: "PDF (.pdf)",
            cls.DOCX.value: "Word (.docx)",
            cls.XLSX.value: "Excel (.xlsx)",
            cls.CSV.value: "CSV (.csv)",
        }


class DocType(str, Enum):
    """Document types supported by the Export API.

    Values correspond to the --doc-type parameter of lark-cli drive +export.
    """
    DOC = "doc"       # Old-format document
    DOCX = "docx"     # New-format document
    SHEET = "sheet"   # Spreadsheet
    BITABLE = "bitable"  # Multidimensional table

    @classmethod
    def from_source_type(cls, raw: str) -> str:
        """Map a raw type string from API responses to the correct doc type.

        Handles variations in API response fields:
        - Search result_meta.doc_types: "DOCX", "SHEET", "BITABLE", "DOC"
        - Wiki node obj_type: "docx", "doc"
        - URL patterns: "/sheets/", "/docx/", "/doc/", "/base/", "/slides/"
        """
        mapping = {
            "doc": "doc",
            "docx": "docx",
            "sheet": "sheet",
            "bitable": "bitable",
            # Full caps from search API
            "DOC": "doc",
            "DOCX": "docx",
            "SHEET": "sheet",
            "BITABLE": "bitable",
        }
        return mapping.get(raw.strip(), "docx")

    @classmethod
    def detect_from_url(cls, url: str) -> str | None:
        """Detect document type from URL path pattern."""
        if not url:
            return None
        patterns = {
            "/sheets/": "sheet",
            "/docx/": "docx",
            "/docs/": "doc",
            "/doc/": "doc",
            "/base/": "bitable",
            "/slides/": "docx",
            "/wiki/": None,  # Wiki pages need node info resolution
        }
        for pattern, dtype in patterns.items():
            if pattern in url:
                return dtype
        return None

    @classmethod
    def compatible_formats(cls, doc_type: str) -> list[ExportFormat]:
        """Return export formats compatible with this document type."""
        doc_formats = [ExportFormat.MARKDOWN, ExportFormat.PDF, ExportFormat.DOCX]
        sheet_formats = [ExportFormat.XLSX, ExportFormat.CSV, ExportFormat.MARKDOWN]
        mapping = {
            "doc": doc_formats,
            "docx": doc_formats,
            "sheet": sheet_formats,
            "bitable": sheet_formats,
        }
        return mapping.get(doc_type, doc_formats)


class ExportStatus(str, Enum):
    PENDING = "pending"
    EXPORTING = "exporting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class DocumentModel:
    """Represents a Feishu document."""

    token: str
    title: str
    doc_type: str = "docx"
    url: str = ""
    owner_name: str = ""
    updated_at: str = ""
    source: str = ""  # "doc", "wiki", "drive"

    @property
    def compatible_formats(self) -> list[ExportFormat]:
        """Export formats compatible with this document."""
        return DocType.compatible_formats(self.doc_type)

    @classmethod
    def _guess_type_from_meta(cls, meta: dict) -> str:
        """Try multiple signals to determine the correct doc type."""
        # 1. Direct doc_types field from search API
        raw = meta.get("doc_types", "")
        if raw:
            return DocType.from_source_type(raw)

        # 2. URL pattern (most reliable)
        url = meta.get("url", "")
        detected = DocType.detect_from_url(url)
        if detected:
            return detected

        # 3. icon_info JSON has obj_type
        icon_raw = meta.get("icon_info", "")
        if icon_raw and icon_raw.startswith("{"):
            try:
                icon = json.loads(icon_raw)
                obj_type = icon.get("obj_type", 0)
                # obj_type: 1=doc, 2=sheet, 3=bitable, 5=slides, 8=docx
                return {1: "doc", 2: "sheet", 3: "bitable", 8: "docx"}.get(obj_type, "docx")
            except (json.JSONDecodeError, AttributeError):
                pass

        # 4. Fallback: rely on from_source_type raw
        return DocType.from_source_type(meta.get("obj_type", "docx"))

    @classmethod
    def from_search_result(cls, item: dict) -> DocumentModel:
        """Parse a single item from `docs +search` JSON output."""
        meta = item.get("result_meta", item)
        title = item.get("title_highlighted", meta.get("title", ""))
        if "<h>" in title:
            title = title.replace("<h>", "").replace("</h>", "")
        return cls(
            token=meta.get("token", ""),
            title=title,
            doc_type=cls._guess_type_from_meta(meta),
            url=meta.get("url", ""),
            owner_name=meta.get("owner_name", ""),
            updated_at=meta.get("update_time_iso", meta.get("edit_time", "")),
            source="doc",
        )

    @classmethod
    def from_wiki_node(cls, item: dict) -> DocumentModel:
        """Parse a single node from wiki node list.

        Wiki nodes API returns:
        {"node_token": "...", "obj_token": "...", "title": "...",
         "obj_type": "docx", "owner": "...", "obj_edit_time": "..."}
        """
        obj_type = item.get("obj_type", "docx")
        return cls(
            token=item.get("obj_token", item.get("node_token", "")),
            title=item.get("title", ""),
            doc_type=DocType.from_source_type(obj_type),
            url=item.get("url", ""),
            owner_name=item.get("owner", item.get("owner_name", "")),
            updated_at=item.get("obj_edit_time", item.get("edit_time", "")),
            source="wiki",
        )

    @classmethod
    def from_drive_file(cls, item: dict) -> DocumentModel:
        """Parse from drive file meta."""
        return cls(
            token=item.get("file_token", ""),
            title=item.get("name", item.get("title", "")),
            doc_type=DocType.from_source_type(item.get("type", "docx")),
            url=item.get("url", ""),
            owner_name=item.get("owner_name", ""),
            updated_at=item.get("edit_time", ""),
            source="drive",
        )


@dataclass
class ExportTask:
    """Represents a single document export task."""

    doc: DocumentModel
    fmt: ExportFormat = ExportFormat.MARKDOWN
    status: ExportStatus = ExportStatus.PENDING
    progress: int = 0  # 0-100
    message: str = ""
    output_path: str = ""
    task_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    output_dir: str = ""
    error: str = ""
