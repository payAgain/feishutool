"""Search panel — search, wiki browse, and drive browse."""

from __future__ import annotations

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lark_doc_dl.models.document import DocumentModel
from lark_doc_dl.services.search_service import SearchService


class SearchWorker(QThread):
    """Async worker for document search."""

    finished = Signal(list)  # list[DocumentModel]
    error = Signal(str)

    def __init__(self, keyword: str, parent=None) -> None:
        super().__init__(parent)
        self.keyword = keyword
        self._service = SearchService()

    def run(self) -> None:
        try:
            results = self._service.search_docs(self.keyword)
            self.finished.emit(results)
        except Exception as e:
            self.error.emit(str(e))


class WikiWorker(QThread):
    """Async worker for listing wiki nodes."""

    finished = Signal(list)  # list[DocumentModel]
    error = Signal(str)
    spaces_finished = Signal(list)

    def __init__(self, space_id: str = "", parent=None) -> None:
        super().__init__(parent)
        self.space_id = space_id
        self._service = SearchService()

    def run(self) -> None:
        try:
            if self.space_id:
                results = self._service.list_wiki_nodes(self.space_id)
                self.finished.emit(results)
            else:
                spaces = self._service.list_wiki_spaces()
                self.spaces_finished.emit(spaces)
        except Exception as e:
            self.error.emit(str(e))


class DriveWorker(QThread):
    """Async worker for listing drive folders."""

    finished = Signal(list)  # list[DocumentModel]
    error = Signal(str)

    def __init__(self, folder_token: str = "", parent=None) -> None:
        super().__init__(parent)
        self.folder_token = folder_token
        self._service = SearchService()

    def run(self) -> None:
        try:
            results = self._service.list_drive_folder(self.folder_token)
            self.finished.emit(results)
        except Exception as e:
            self.error.emit(str(e))


class SearchPanel(QWidget):
    """Left-side panel with search and browse tabs."""

    documents_selected = Signal(list)  # list[DocumentModel]

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._setup_ui()

        self._search_worker: SearchWorker | None = None
        self._wiki_worker: WikiWorker | None = None
        self._drive_worker: DriveWorker | None = None

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # ── Search bar ──
        search_layout = QHBoxLayout()
        self._search_input = QLineEdit()
        self._search_input.setPlaceholderText("搜索文档关键词...")
        self._search_input.returnPressed.connect(self._on_search)

        self._search_btn = QPushButton("搜索")
        self._search_btn.clicked.connect(self._on_search)

        search_layout.addWidget(self._search_input)
        search_layout.addWidget(self._search_btn)

        # ── Progress bar ──
        self._progress = QProgressBar()
        self._progress.setMaximum(0)  # indeterminate
        self._progress.hide()

        # ── Tab widget ──
        self._tabs = QTabWidget()

        # Tab 1: Search Results
        self._search_tree = QTreeWidget()
        self._search_tree.setHeaderLabels(["标题", "更新时间", "所有者"])
        self._search_tree.setColumnWidth(0, 200)
        self._search_tree.itemClicked.connect(self._on_item_clicked)
        self._search_results: list[DocumentModel] = []
        self._tabs.addTab(self._search_tree, "搜索结果")

        # Tab 2: Wiki Browse
        self._wiki_tree = QTreeWidget()
        self._wiki_tree.setHeaderLabels(["标题", "类型"])
        self._wiki_tree.setColumnWidth(0, 200)
        self._wiki_tree.itemClicked.connect(self._on_wiki_item_clicked)
        self._wiki_results: list[DocumentModel] = []

        wiki_header = QHBoxLayout()
        self._wiki_refresh_btn = QPushButton("刷新空间列表")
        self._wiki_refresh_btn.clicked.connect(self._load_wiki_spaces)
        wiki_header.addStretch()
        wiki_header.addWidget(self._wiki_refresh_btn)

        wiki_container = QWidget()
        wiki_layout = QVBoxLayout(wiki_container)
        wiki_layout.setContentsMargins(0, 0, 0, 0)
        wiki_layout.addLayout(wiki_header)
        wiki_layout.addWidget(self._wiki_tree)
        self._tabs.addTab(wiki_container, "知识库")

        # Tab 3: Drive Browse
        self._drive_tree = QTreeWidget()
        self._drive_tree.setHeaderLabels(["名称", "类型", "更新时间"])
        self._drive_tree.setColumnWidth(0, 200)
        self._drive_tree.itemClicked.connect(self._on_drive_item_clicked)
        self._drive_results: list[DocumentModel] = []
        self._tabs.addTab(self._drive_tree, "云盘")

        # Status label
        self._status_label = QLabel("")
        self._status_label.setStyleSheet("color: var(--color-text-secondary); font-size: 12px;")

        layout.addLayout(search_layout)
        layout.addWidget(self._progress)
        layout.addWidget(self._tabs)
        layout.addWidget(self._status_label)

    # ── Search ──────────────────────────────────────────────

    def _on_search(self) -> None:
        keyword = self._search_input.text().strip()
        if not keyword:
            return

        self._tabs.setCurrentIndex(0)
        self._search_tree.clear()
        self._search_results.clear()
        self._show_progress("搜索中...")

        self._search_worker = SearchWorker(keyword)
        self._search_worker.finished.connect(self._on_search_finished)
        self._search_worker.error.connect(self._on_error)
        self._search_worker.start()

    def _on_search_finished(self, results: list[DocumentModel]) -> None:
        self._hide_progress()
        self._search_results = results
        self._search_tree.clear()

        if not results:
            self._status_label.setText("未找到匹配的文档")
            return

        for doc in results:
            item = QTreeWidgetItem([doc.title, doc.updated_at, doc.owner_name])
            item.setData(0, 256, doc)  # store doc in item
            self._search_tree.addTopLevelItem(item)

        self._status_label.setText(f"找到 {len(results)} 篇文档")
        # Auto-select first item
        self._search_tree.setCurrentItem(self._search_tree.topLevelItem(0))

    # ── Wiki ────────────────────────────────────────────────

    def _load_wiki_spaces(self) -> None:
        self._wiki_tree.clear()
        self._wiki_results.clear()
        self._show_progress("加载知识库...")

        self._wiki_worker = WikiWorker(space_id="")
        self._wiki_worker.spaces_finished.connect(self._on_spaces_loaded)
        self._wiki_worker.finished.connect(self._on_wiki_loaded)
        self._wiki_worker.error.connect(self._on_error)
        self._wiki_worker.start()

    def _on_spaces_loaded(self, spaces: list[dict]) -> None:
        self._hide_progress()
        self._wiki_tree.clear()

        for space in spaces:
            item = QTreeWidgetItem([
                space.get("name", space.get("title", "Unnamed Space")),
                "知识空间",
            ])
            item.setData(0, 256, {"type": "space", "space_id": space.get("space_id", "")})
            item.setChildIndicatorPolicy(
                QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
            )
            self._wiki_tree.addTopLevelItem(item)

        self._status_label.setText(f"已加载 {len(spaces)} 个知识空间（双击展开查看页面）")

    def _on_wiki_loaded(self, nodes: list[DocumentModel]) -> None:
        self._hide_progress()
        self._wiki_results = nodes
        self._wiki_tree.clear()

        for doc in nodes:
            item = QTreeWidgetItem([doc.title, doc.doc_type])
            item.setData(0, 256, {"type": "doc", "doc": doc})
            self._wiki_tree.addTopLevelItem(item)

        self._status_label.setText(f"知识库中共 {len(nodes)} 篇文档")

    def _on_wiki_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, 256)
        if not isinstance(data, dict):
            return
        if data.get("type") == "space":
            # Expand space: load children
            space_id = data.get("space_id", "")
            if space_id and item.childCount() == 0:
                self._show_progress("加载页面列表...")
                self._wiki_worker = WikiWorker(space_id=space_id)
                self._wiki_worker.finished.connect(self._on_wiki_pages_loaded)
                self._wiki_worker.error.connect(self._on_error)
                self._wiki_worker.start()
                # Store worker ref for callback
                self._wiki_worker._parent_item = item

    def _on_wiki_pages_loaded(self, nodes: list[DocumentModel]) -> None:
        self._hide_progress()
        # find the parent item from sender
        worker = self.sender()
        parent_item = getattr(worker, "_parent_item", None)
        if parent_item:
            for doc in nodes:
                child = QTreeWidgetItem([doc.title, doc.doc_type])
                child.setData(0, 256, {"type": "doc", "doc": doc})
                parent_item.addChild(child)

    # ── Drive ───────────────────────────────────────────────

    def _on_drive_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        data = item.data(0, 256)
        if not isinstance(data, dict):
            return
        if data.get("type") == "folder" and item.childCount() == 0:
            folder_token = data.get("token", "")
            self._show_progress("加载文件夹...")
            worker = DriveWorker(folder_token=folder_token)
            worker.finished.connect(self._on_drive_loaded)
            worker.error.connect(self._on_error)
            worker._parent_item = item
            self._drive_worker = worker
            worker.start()

    def _on_drive_loaded(self, docs: list[DocumentModel]) -> None:
        self._hide_progress()
        worker = self.sender()
        parent_item = getattr(worker, "_parent_item", None)
        if parent_item:
            for doc in docs:
                child = QTreeWidgetItem([doc.title, doc.doc_type, doc.updated_at])
                tag = "folder" if doc.doc_type == "folder" else "doc"
                child.setData(0, 256, {"type": tag, "doc": doc})
                parent_item.addChild(child)

    # ── Selection ───────────────────────────────────────────

    def get_selected_documents(self) -> list[DocumentModel]:
        """Get currently selected documents from active tab."""
        current_tab = self._tabs.currentIndex()
        docs: list[DocumentModel] = []

        if current_tab == 0:  # Search results
            for item in self._search_tree.selectedItems():
                doc = item.data(0, 256)
                if isinstance(doc, DocumentModel):
                    docs.append(doc)
        elif current_tab == 1:  # Wiki
            for item in self._wiki_tree.selectedItems():
                data = item.data(0, 256)
                if isinstance(data, dict) and data.get("type") == "doc":
                    docs.append(data["doc"])
        elif current_tab == 2:  # Drive
            for item in self._drive_tree.selectedItems():
                data = item.data(0, 256)
                if isinstance(data, dict) and data.get("type") == "doc":
                    docs.append(data["doc"])

        return docs

    def _on_item_clicked(self, item: QTreeWidgetItem, _column: int) -> None:
        """Emit selection signal on click."""
        doc = item.data(0, 256)
        if isinstance(doc, DocumentModel):
            self.documents_selected.emit([doc])

    # ── UI Helpers ──────────────────────────────────────────

    def _show_progress(self, text: str = "处理中...") -> None:
        self._progress.show()
        self._progress.setFormat(text)
        self._status_label.setText(text)

    def _hide_progress(self) -> None:
        self._progress.hide()

    def _on_error(self, msg: str) -> None:
        self._hide_progress()
        self._status_label.setText(f"错误: {msg}")
