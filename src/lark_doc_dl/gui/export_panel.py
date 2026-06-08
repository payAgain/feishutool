"""Export task queue panel — shows progress and controls."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lark_doc_dl.models.document import (
    DocumentModel,
    ExportFormat,
    ExportStatus,
    ExportTask,
)
from lark_doc_dl.services.export_engine import ExportEngine
from lark_doc_dl.services.recursive_exporter import (
    RecursiveExportItem,
    RecursiveExporter,
    RecursiveExportResult,
    _detect_doc_type_and_token,
)
from lark_doc_dl.services.search_service import SearchService


class ExportWorker(QThread):
    """Async worker for a batch of export tasks.

    Emits per-task progress signals from worker threads.
    """

    task_updated = Signal(str, str, int, str)  # task_id, status, progress, message
    batch_completed = Signal()

    def __init__(
        self,
        docs: list[DocumentModel],
        fmt: str = "markdown",
        output_dir: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._docs = docs
        self._fmt = ExportFormat(fmt)
        self._output_dir = output_dir
        self._engine = ExportEngine(default_output_dir=output_dir)

    def run(self) -> None:
        def _on_progress(task: ExportTask) -> None:
            self.task_updated.emit(
                task.task_id,
                task.status.value,
                task.progress,
                task.message,
            )

        self._engine.export_documents_batch(
            self._docs,
            fmt=self._fmt,
            output_dir=self._output_dir,
            on_progress=_on_progress,
        )
        self.batch_completed.emit()


class RecursiveExportWorker(QThread):
    """Async worker for recursive Markdown-link exports."""

    item_updated = Signal(str, str, int, str)  # token, status, progress, message
    completed = Signal(str)  # report path
    failed = Signal(str)

    def __init__(
        self,
        entry_md: str,
        output_dir: str,
        max_depth: int = 3,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._entry_md = entry_md
        self._output_dir = output_dir
        self._max_depth = max_depth
        self._exporter = RecursiveExporter()

    def run(self) -> None:
        try:
            def _on_progress(
                result: RecursiveExportResult,
                item: RecursiveExportItem,
            ) -> None:
                progress = 10
                if item.status == "completed":
                    progress = 100
                elif item.status == "failed":
                    progress = 100
                elif item.status == "skipped":
                    progress = 100
                message = item.message or f"depth={item.depth}"
                self.item_updated.emit(
                    item.link.token,
                    item.status,
                    progress,
                    message,
                )

            result = self._exporter.export_from_markdown(
                self._entry_md,
                output_dir=self._output_dir,
                fmt=ExportFormat.MARKDOWN,
                max_depth=self._max_depth,
                on_progress=_on_progress,
            )
            report_path = Path(self._output_dir) / "recursive_export_report.md"
            report_path.write_text(result.to_markdown(), encoding="utf-8")
            self.completed.emit(str(report_path.resolve()))
        except Exception as e:
            self.failed.emit(str(e))


class RecursiveUrlExportWorker(QThread):
    """Async worker for URL-based recursive export (wiki API)."""

    item_updated = Signal(str, str, int, str)  # token, status, progress, message
    completed = Signal(str)  # report path
    failed = Signal(str)

    def __init__(
        self,
        url: str,
        output_dir: str,
        max_depth: int = 3,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._url = url
        self._output_dir = output_dir
        self._max_depth = max_depth
        self._exporter = RecursiveExporter()

    def run(self) -> None:
        try:
            def _on_progress(
                result: RecursiveExportResult,
                item: RecursiveExportItem,
            ) -> None:
                progress = 10
                if item.status == "completed":
                    progress = 100
                elif item.status == "failed":
                    progress = 100
                elif item.status == "skipped":
                    progress = 100
                message = item.message or f"depth={item.depth}"
                self.item_updated.emit(
                    item.link.token,
                    item.status,
                    progress,
                    message,
                )

            result = self._exporter.export_from_url(
                self._url,
                output_dir=self._output_dir,
                fmt=ExportFormat.MARKDOWN,
                max_depth=self._max_depth,
                on_progress=_on_progress,
            )
            report_path = Path(self._output_dir) / "recursive_export_report.md"
            report_path.write_text(result.to_markdown(), encoding="utf-8")
            self.completed.emit(str(report_path.resolve()))
        except Exception as e:
            self.failed.emit(str(e))


class SingleUrlExportWorker(QThread):
    """Async worker for exporting a single Feishu document by URL (non-recursive).

    Parses the URL, resolves wiki tokens, and exports one document.
    Supports /docx/, /docs/, /doc/, /sheets/, /base/, /wiki/ URLs.
    """

    task_updated = Signal(str, str, int, str)  # token, status, progress, message
    completed = Signal(str, str, str)  # token, output path, title
    failed = Signal(str, str)  # token, error message

    def __init__(
        self,
        url: str,
        output_dir: str,
        url_label: str = "",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._url = url
        self._output_dir = output_dir
        self._url_label = url_label

    def run(self) -> None:
        try:
            # 1. Parse URL
            parsed = _detect_doc_type_and_token(self._url)
            if not parsed:
                self.failed.emit("", "无法解析飞书 URL，请检查格式")
                return

            raw_type, token, export_type = parsed

            # 2. Resolve wiki URLs
            obj_token = token
            obj_type = export_type
            title = self._url_label or token

            if raw_type == "wiki":
                try:
                    search = SearchService()
                    node_info = search.get_wiki_node_info(token)
                    obj_token = node_info.get("obj_token", token)
                    obj_type = node_info.get("obj_type", export_type)
                    title = node_info.get("title", self._url_label or token)
                except Exception as e:
                    self.failed.emit(obj_token, f"Wiki 节点解析失败: {e}")
                    return

            # 3. Create DocumentModel
            doc = DocumentModel(
                token=obj_token,
                title=title,
                doc_type=obj_type,
                url=self._url,
                source="url",
            )

            # 4. Export
            self.task_updated.emit(
                obj_token, "exporting", 10,
                f"正在导出: {title}",
            )

            engine = ExportEngine(default_output_dir=self._output_dir)
            task = engine.export_document(
                doc,
                fmt=ExportFormat.MARKDOWN,
                output_dir=self._output_dir,
            )

            if task.status == ExportStatus.COMPLETED:
                self.task_updated.emit(
                    obj_token, "completed", 100,
                    f"导出完成: {title}",
                )
                self.completed.emit(obj_token, task.output_path, title)
            elif task.status == ExportStatus.FAILED:
                self.failed.emit(
                    obj_token,
                    task.error or task.message or "导出失败，请检查日志",
                )
            else:
                self.failed.emit(obj_token, f"未知状态: {task.status.value}")
        except Exception as e:
            self.failed.emit(getattr(e, 'token', ''), str(e))


class ExportPanel(QWidget):
    """Bottom panel showing export task queue and progress."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._row_map: dict[str, int] = {}  # task_id/token → row index
        self._workers: list[ExportWorker | RecursiveExportWorker] = []
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        # ── Header ──
        header = QHBoxLayout()
        title = QLabel("导出队列")
        title.setStyleSheet("font-weight: 500; font-size: 14px;")
        header.addWidget(title)
        header.addStretch()

        self._output_dir_label = QLabel("导出目录: ")
        self._output_dir_label.setStyleSheet(
            "font-size: 12px; color: var(--color-text-secondary);"
        )
        header.addWidget(self._output_dir_label)

        layout.addLayout(header)

        # ── Task table ──
        self._task_table = QTableWidget()
        self._task_table.setColumnCount(5)
        self._task_table.setHorizontalHeaderLabels([
            "文档", "格式", "进度", "状态", "操作"
        ])
        self._task_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch
        )
        self._task_table.setColumnWidth(1, 100)
        self._task_table.setColumnWidth(2, 150)
        self._task_table.setColumnWidth(3, 120)
        self._task_table.setColumnWidth(4, 80)
        self._task_table.verticalHeader().hide()

        layout.addWidget(self._task_table)

    def add_export_tasks(
        self, docs: list[DocumentModel], fmt: str,
        output_dir: str,
    ) -> None:
        """Add documents to export queue and start processing."""
        worker = ExportWorker(docs, fmt=fmt, output_dir=output_dir)
        worker.task_updated.connect(self._on_task_updated)
        worker.batch_completed.connect(self._on_batch_completed)
        self._workers.append(worker)

        # Add one row per document; store metadata for signal routing
        for i, doc in enumerate(docs):
            row = self._task_table.rowCount()
            self._task_table.insertRow(row)

            # Col 0: document title (store task_id as well)
            title_item = QTableWidgetItem(doc.title)

            # Col 1: format
            self._task_table.setItem(row, 0, title_item)
            self._task_table.setItem(row, 1, QTableWidgetItem(fmt))

            # Col 2: progress bar
            progress_bar = QProgressBar()
            progress_bar.setMinimum(0)
            progress_bar.setMaximum(100)
            progress_bar.setValue(0)
            self._task_table.setCellWidget(row, 2, progress_bar)

            # Col 3: status text
            status_item = QTableWidgetItem("等待中")
            self._task_table.setItem(row, 3, status_item)

            # Col 4: cancel btn (disabled for now)
            cancel_btn = QPushButton("取消")
            cancel_btn.setEnabled(False)
            self._task_table.setCellWidget(row, 4, cancel_btn)

            # We don't have the task_id yet; use a sentinel.
            # The first task_updated signal will populate the map.
            self._row_map[f"__pending_{row}"] = row

        # Update output dir display
        self._output_dir_label.setText(
            f"导出目录: {Path(output_dir).resolve()}"
        )

        worker.start()

    def add_recursive_export_task(
        self,
        entry_md: str,
        output_dir: str,
        max_depth: int = 3,
    ) -> None:
        """Start recursive export from a local Markdown directory file."""
        worker = RecursiveExportWorker(
            entry_md=entry_md,
            output_dir=output_dir,
            max_depth=max_depth,
        )
        worker.item_updated.connect(self._on_recursive_item_updated)
        worker.completed.connect(self._on_recursive_completed)
        worker.failed.connect(self._on_recursive_failed)
        self._workers.append(worker)

        row = self._task_table.rowCount()
        self._task_table.insertRow(row)
        self._task_table.setItem(row, 0, QTableWidgetItem(Path(entry_md).name))
        self._task_table.setItem(row, 1, QTableWidgetItem("recursive-md"))

        progress_bar = QProgressBar()
        progress_bar.setMinimum(0)
        progress_bar.setMaximum(100)
        progress_bar.setValue(0)
        self._task_table.setCellWidget(row, 2, progress_bar)
        self._task_table.setItem(row, 3, QTableWidgetItem("解析目录 Markdown..."))

        cancel_btn = QPushButton("取消")
        cancel_btn.setEnabled(False)
        self._task_table.setCellWidget(row, 4, cancel_btn)
        self._row_map[f"recursive::{entry_md}"] = row

        self._output_dir_label.setText(
            f"导出目录: {Path(output_dir).resolve()}"
        )
        worker.start()

    def add_recursive_url_export_task(
        self,
        url: str,
        output_dir: str,
        max_depth: int = 3,
    ) -> None:
        """Start recursive export from a Feishu URL (wiki API)."""
        worker = RecursiveUrlExportWorker(
            url=url,
            output_dir=output_dir,
            max_depth=max_depth,
        )
        worker.item_updated.connect(self._on_recursive_item_updated)
        worker.completed.connect(self._on_recursive_completed)
        worker.failed.connect(self._on_recursive_failed)
        self._workers.append(worker)

        row = self._task_table.rowCount()
        self._task_table.insertRow(row)
        self._task_table.setItem(row, 0, QTableWidgetItem(url[:60]))
        self._task_table.setItem(row, 1, QTableWidgetItem("url-recursive"))

        progress_bar = QProgressBar()
        progress_bar.setMinimum(0)
        progress_bar.setMaximum(100)
        progress_bar.setValue(0)
        self._task_table.setCellWidget(row, 2, progress_bar)
        self._task_table.setItem(row, 3, QTableWidgetItem("解析飞书 URL..."))

        cancel_btn = QPushButton("取消")
        cancel_btn.setEnabled(False)
        self._task_table.setCellWidget(row, 4, cancel_btn)
        self._row_map[f"url-recursive::{url}"] = row

        self._output_dir_label.setText(
            f"导出目录: {Path(output_dir).resolve()}"
        )
        worker.start()

    def add_single_url_export_task(
        self, url: str, output_dir: str,
    ) -> None:
        """Export a single Feishu document by URL (non-recursive).

        Does NOT create an initial static row — the row is created
        dynamically by _on_recursive_item_updated when the first
        task_updated signal arrives with the parsed obj_token.
        """
        worker = SingleUrlExportWorker(
            url=url,
            output_dir=output_dir,
            url_label=url[:60],
        )
        worker.task_updated.connect(self._on_recursive_item_updated)
        worker.completed.connect(self._on_single_url_completed)
        worker.failed.connect(self._on_single_url_failed)
        self._workers.append(worker)

        self._output_dir_label.setText(
            f"导出目录: {Path(output_dir).resolve()}"
        )
        worker.start()

    def _on_single_url_completed(self, token: str, output_path: str, title: str) -> None:
        """Handle single URL export completion — update UI row."""
        print(
            f"[export_panel] Single URL export completed: {output_path} ({title})",
            file=sys.stderr, flush=True,
        )
        # Row already updated by _on_recursive_item_updated via task_updated.
        # Update the doc name column to show the actual title.
        row = self._find_row(token)
        if row is not None:
            name_item = self._task_table.item(row, 0)
            if name_item:
                name_item.setText(title)

    def _on_single_url_failed(self, token: str, message: str) -> None:
        """Handle single URL export failure — update UI row."""
        row = self._find_row(token)
        if row is None:
            # No row was created by task_updated yet — create one
            row = self._task_table.rowCount()
            self._task_table.insertRow(row)
            self._row_map[token] = row
            self._task_table.setItem(row, 0, QTableWidgetItem(token))
            self._task_table.setItem(row, 1, QTableWidgetItem("direct-url"))
            progress_bar = QProgressBar()
            progress_bar.setMinimum(0)
            progress_bar.setMaximum(100)
            self._task_table.setCellWidget(row, 2, progress_bar)

        status_item = self._task_table.item(row, 3)
        if status_item:
            status_item.setText(f"❌ {message}")
            status_item.setForeground(Qt.GlobalColor.red)

        progress_bar = self._task_table.cellWidget(row, 2)
        if isinstance(progress_bar, QProgressBar):
            progress_bar.setValue(100)

    def _find_row(self, task_id: str) -> int | None:
        """Map task_id to table row index."""
        row = self._row_map.get(task_id)
        if row is not None and row < self._task_table.rowCount():
            return row
        return None

    def _on_task_updated(
        self, task_id: str, status: str, progress: int, message: str,
    ) -> None:
        """Update the specific table row for this task."""
        row = self._find_row(task_id)

        if row is None:
            # First update for a new task — find first sentinel row
            for key, val in list(self._row_map.items()):
                if key.startswith("__pending_"):
                    self._row_map[task_id] = val
                    del self._row_map[key]
                    row = val
                    break

        if row is None:
            return

        # Update progress bar
        progress_bar = self._task_table.cellWidget(row, 2)
        if isinstance(progress_bar, QProgressBar):
            progress_bar.setValue(progress)

        # Update status text
        status_item = self._task_table.item(row, 3)
        if not status_item:
            return

        status_labels = {
            "pending": "等待中",
            "exporting": message or "导出中...",
            "completed": "✅ 完成",
            "failed": f"❌ {message}" if message else "❌ 失败",
            "cancelled": "已取消",
        }
        status_item.setText(status_labels.get(status, status))

        if status == "completed":
            status_item.setForeground(Qt.GlobalColor.darkGreen)
        elif status == "failed":
            status_item.setForeground(Qt.GlobalColor.red)
        elif status == "exporting":
            status_item.setForeground(Qt.GlobalColor.darkBlue)

    def _on_batch_completed(self) -> None:
        """Handle batch completion."""
        print("[export_panel] Batch completed", file=sys.stderr, flush=True)

    def _on_recursive_item_updated(
        self, token: str, status: str, progress: int, message: str,
    ) -> None:
        """Update recursive export progress, adding rows as new links are found."""
        row = self._find_row(token)
        if row is None:
            row = self._task_table.rowCount()
            self._task_table.insertRow(row)
            self._row_map[token] = row
            self._task_table.setItem(row, 0, QTableWidgetItem(token))
            self._task_table.setItem(row, 1, QTableWidgetItem("markdown"))

            progress_bar = QProgressBar()
            progress_bar.setMinimum(0)
            progress_bar.setMaximum(100)
            self._task_table.setCellWidget(row, 2, progress_bar)
            self._task_table.setItem(row, 3, QTableWidgetItem("等待中"))

            cancel_btn = QPushButton("取消")
            cancel_btn.setEnabled(False)
            self._task_table.setCellWidget(row, 4, cancel_btn)

        progress_bar = self._task_table.cellWidget(row, 2)
        if isinstance(progress_bar, QProgressBar):
            progress_bar.setValue(progress)

        status_item = self._task_table.item(row, 3)
        if not status_item:
            return

        status_labels = {
            "pending": message or "等待导出...",
            "completed": "✅ 完成",
            "failed": f"❌ {message}" if message else "❌ 失败",
            "skipped": "已跳过重复引用",
        }
        status_item.setText(status_labels.get(status, message or status))
        if status == "completed":
            status_item.setForeground(Qt.GlobalColor.darkGreen)
        elif status == "failed":
            status_item.setForeground(Qt.GlobalColor.red)
        elif status == "skipped":
            status_item.setForeground(Qt.GlobalColor.darkGray)
        else:
            status_item.setForeground(Qt.GlobalColor.darkBlue)

    def _on_recursive_completed(self, report_path: str) -> None:
        """Handle recursive export completion."""
        print(
            f"[export_panel] Recursive export completed: {report_path}",
            file=sys.stderr,
            flush=True,
        )

    def _on_recursive_failed(self, message: str) -> None:
        """Handle recursive export failure."""
        row = self._task_table.rowCount()
        self._task_table.insertRow(row)
        self._task_table.setItem(row, 0, QTableWidgetItem("递归导出失败"))
        self._task_table.setItem(row, 1, QTableWidgetItem("recursive-md"))
        progress_bar = QProgressBar()
        progress_bar.setMinimum(0)
        progress_bar.setMaximum(100)
        progress_bar.setValue(100)
        self._task_table.setCellWidget(row, 2, progress_bar)
        status_item = QTableWidgetItem(f"❌ {message}")
        status_item.setForeground(Qt.GlobalColor.red)
        self._task_table.setItem(row, 3, status_item)
        cancel_btn = QPushButton("取消")
        cancel_btn.setEnabled(False)
        self._task_table.setCellWidget(row, 4, cancel_btn)

    def clear_completed(self) -> None:
        """Remove completed tasks from the table."""
        rows_to_remove = []
        for row in range(self._task_table.rowCount()):
            status_item = self._task_table.item(row, 3)
            if status_item and status_item.text().startswith(("✅", "❌", "已")):
                rows_to_remove.append(row)

        for row in reversed(rows_to_remove):
            self._task_table.removeRow(row)
        # Clean row map
        self._row_map = {
            k: v for k, v in self._row_map.items()
            if v < self._task_table.rowCount()
        }

    def clear_all(self) -> None:
        """Clear all tasks."""
        self._task_table.setRowCount(0)
        self._row_map.clear()
