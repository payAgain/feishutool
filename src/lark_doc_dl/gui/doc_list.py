"""Document list with context menu for export actions."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QAction, QClipboard, QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
)

from lark_doc_dl.models.document import DocumentModel, ExportFormat


class DocListWidget(QTableWidget):
    """Table widget displaying documents with export context menu."""

    export_requested = Signal(str, list)  # format_value, list[DocumentModel]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._setup_ui()
        self._documents: list[DocumentModel] = []

    def _setup_ui(self) -> None:
        self.setColumnCount(4)
        self.setHorizontalHeaderLabels(["标题", "类型", "更新时间", "来源"])
        self.horizontalHeader().setStretchLastSection(True)
        self.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self.verticalHeader().hide()

    def set_documents(self, docs: list[DocumentModel]) -> None:
        """Replace all items with new document list."""
        self._documents = docs
        self.setRowCount(len(docs))

        for row, doc in enumerate(docs):
            self.setItem(row, 0, QTableWidgetItem(doc.title))
            self.setItem(row, 1, QTableWidgetItem(doc.doc_type))
            self.setItem(row, 2, QTableWidgetItem(doc.updated_at))
            self.setItem(row, 3, QTableWidgetItem(doc.source))

            # Store doc as item data
            for col in range(self.columnCount()):
                item = self.item(row, col)
                if item:
                    item.setData(256, doc)

    def get_selected_documents(self) -> list[DocumentModel]:
        """Get documents from selected rows."""
        docs: list[DocumentModel] = []
        for idx in self.selectedIndexes():
            if idx.column() == 0:  # only once per row
                item = self.item(idx.row(), 0)
                if item:
                    doc = item.data(256)
                    if isinstance(doc, DocumentModel):
                        docs.append(doc)
        return docs

    def _show_context_menu(self, pos) -> None:
        """Show right-click context menu."""
        docs = self.get_selected_documents()
        if not docs:
            return

        menu = QMenu(self)

        copy_title = QAction(f"复制标题: {docs[0].title[:30]}...", self)
        copy_title.triggered.connect(
            lambda: QGuiApplication.clipboard().setText(docs[0].title)
        )
        menu.addAction(copy_title)
        menu.addSeparator()

        # Export submenu — show only formats compatible with ALL selected docs
        export_menu = menu.addMenu("导出为...")

        # Find common compatible formats across all selected docs
        common_formats: set[ExportFormat] | None = None
        for doc in docs:
            compat = set(doc.compatible_formats)
            if common_formats is None:
                common_formats = compat
            else:
                common_formats &= compat

        if common_formats:
            for fmt in sorted(common_formats, key=lambda f: f.value):
                display = ExportFormat.display_names().get(fmt.value, fmt.value)
                action = QAction(display, self)
                action.triggered.connect(
                    lambda checked=False, f=fmt.value: self._on_export(f)
                )
                export_menu.addAction(action)
        else:
            no_action = QAction("(无兼容的导出格式)", self)
            no_action.setEnabled(False)
            export_menu.addAction(no_action)

        menu.exec(self.viewport().mapToGlobal(pos))

    def _on_export(self, fmt: str) -> None:
        """Emit export signal with selected format."""
        docs = self.get_selected_documents()
        if docs:
            self.export_requested.emit(fmt, docs)
