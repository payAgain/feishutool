"""Main application window."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMenuBar,
    QMessageBox,
    QPushButton,
    QSplitter,
    QSpinBox,
    QStatusBar,
    QVBoxLayout,
    QWidget,
)

from lark_doc_dl.models.document import DocumentModel
from lark_doc_dl.services.auth_manager import AuthManager

from .doc_list import DocListWidget
from .export_panel import ExportPanel
from .search_panel import SearchPanel


class AuthWorker(QThread):
    """Async worker for checking auth status."""

    status_ready = Signal(dict)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._auth = AuthManager()

    def run(self) -> None:
        state = self._auth.check_status()
        self.status_ready.emit({
            "logged_in": state.logged_in,
            "identity": state.identity,
            "user_name": state.user_name,
            "note": state.note,
        })


class LoginWorker(QThread):
    """Async worker for device code login."""

    url_ready = Signal(str)
    login_complete = Signal(bool)
    error = Signal(str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._auth = AuthManager()

    def run(self) -> None:
        try:
            device = self._auth.start_login()
            self.url_ready.emit(device.verification_url)

            # Poll for completion
            success = self._auth.poll_login(device.device_code)
            self.login_complete.emit(success)
        except (RuntimeError, TimeoutError, PermissionError) as e:
            self.error.emit(str(e))


class MainWindow(QMainWindow):
    """Main application window for Lark Doc Downloader."""

    def __init__(self) -> None:
        super().__init__()
        self._auth = AuthManager()
        self._logged_in = False
        self._output_dir = str(Path.home() / "Downloads" / "飞书导出")
        self._setup_ui()
        self._setup_menu()
        self._setup_status_bar()

        # Check auth status on startup
        self._check_auth()

    def _setup_ui(self) -> None:
        self.setWindowTitle("飞书文档下载器 Lark Doc Downloader")
        self.setMinimumSize(1000, 700)

        central = QWidget()
        self.setCentralWidget(central)

        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)

        # ── Top bar: auth status ──
        top_bar = QHBoxLayout()
        self._auth_status_label = QLabel("检查认证状态...")
        self._auth_status_label.setStyleSheet(
            "font-size: 13px; padding: 4px 8px;"
        )
        self._login_btn = QPushButton("连接飞书")
        self._login_btn.clicked.connect(self._on_login)
        self._login_btn.hide()

        top_bar.addWidget(self._auth_status_label)
        top_bar.addStretch()
        top_bar.addWidget(self._login_btn)

        # ── Center: splitter ──
        splitter = QSplitter()

        # Left panel
        left_container = QWidget()
        left_layout = QVBoxLayout(left_container)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_label = QLabel("搜索与浏览")
        left_label.setStyleSheet("font-weight: 500; font-size: 13px; margin-bottom: 4px;")
        left_layout.addWidget(left_label)
        self._search_panel = SearchPanel()
        self._search_panel.documents_selected.connect(self._on_docs_selected)
        left_layout.addWidget(self._search_panel)

        # Right panel
        right_container = QWidget()
        right_layout = QVBoxLayout(right_container)
        right_layout.setContentsMargins(0, 0, 0, 0)

        right_label = QLabel("文档列表")
        right_label.setStyleSheet("font-weight: 500; font-size: 13px; margin-bottom: 4px;")
        right_layout.addWidget(right_label)

        self._doc_list = DocListWidget()
        self._doc_list.export_requested.connect(self._on_export_requested)
        right_layout.addWidget(self._doc_list)

        # Add a "导出选中" button
        export_bar = QHBoxLayout()
        self._export_btn = QPushButton("导出选中文档 →")
        self._export_btn.clicked.connect(self._on_export_selected)
        self._export_btn.setEnabled(False)

        self._recursive_export_btn = QPushButton("递归导出目录 Markdown")
        self._recursive_export_btn.clicked.connect(self._on_recursive_export_markdown)

        self._depth_spin = QSpinBox()
        self._depth_spin.setMinimum(1)
        self._depth_spin.setMaximum(10)
        self._depth_spin.setValue(3)
        self._depth_spin.setToolTip("递归导出最大深度")

        self._output_dir_btn = QPushButton("选择导出目录")
        self._output_dir_btn.clicked.connect(self._on_choose_output_dir)
        self._output_dir_label = QLabel(f"目录: {self._output_dir}")

        export_bar.addWidget(self._export_btn)
        export_bar.addWidget(self._recursive_export_btn)
        export_bar.addWidget(QLabel("深度"))
        export_bar.addWidget(self._depth_spin)
        export_bar.addStretch()
        export_bar.addWidget(self._output_dir_label)
        export_bar.addWidget(self._output_dir_btn)
        right_layout.addLayout(export_bar)

        # ── 递归导出 URL 输入区 ──
        url_bar = QHBoxLayout()
        self._recursive_url_input = QLineEdit()
        self._recursive_url_input.setPlaceholderText(
            "飞书文档 URL（如 https://xxx.feishu.cn/wiki/...），递归导出子页面"
        )
        self._recursive_url_btn = QPushButton("递归导出 URL")
        self._recursive_url_btn.clicked.connect(self._on_recursive_export_url)
        url_bar.addWidget(self._recursive_url_input, stretch=1)
        url_bar.addWidget(self._recursive_url_btn)
        right_layout.addLayout(url_bar)

        # ── 直接导出 URL 输入区（单篇，非递归） ──
        direct_url_bar = QHBoxLayout()
        self._direct_url_input = QLineEdit()
        self._direct_url_input.setPlaceholderText(
            "粘贴飞书 URL 直接导出单篇文档（不递归）"
        )
        self._direct_url_export_btn = QPushButton("直接导出 URL")
        self._direct_url_export_btn.clicked.connect(self._on_direct_url_export)
        direct_url_bar.addWidget(self._direct_url_input, stretch=1)
        direct_url_bar.addWidget(self._direct_url_export_btn)
        right_layout.addLayout(direct_url_bar)

        splitter.addWidget(left_container)
        splitter.addWidget(right_container)
        splitter.setSizes([350, 650])

        # ── Export queue panel ──
        self._export_panel = ExportPanel()

        main_layout.addLayout(top_bar)
        main_layout.addWidget(splitter, stretch=1)
        main_layout.addWidget(self._export_panel)

    def _setup_menu(self) -> None:
        menubar = self.menuBar()

        file_menu = menubar.addMenu("文件(&F)")
        file_menu.addAction("选择导出目录", self._on_choose_output_dir)
        file_menu.addAction("递归导出目录 Markdown", self._on_recursive_export_markdown)
        file_menu.addAction("递归导出 URL 子页面", self._on_recursive_export_url)
        file_menu.addSeparator()
        file_menu.addAction("退出(&Q)", self.close)

        auth_menu = menubar.addMenu("飞书(&L)")
        auth_menu.addAction("连接飞书账号", self._on_login)
        auth_menu.addAction("查看认证状态", self._check_auth)

        help_menu = menubar.addMenu("帮助(&H)")
        help_menu.addAction("关于", self._show_about)

    def _setup_status_bar(self) -> None:
        self._status_bar = QStatusBar()
        self.setStatusBar(self._status_bar)
        self._status_bar.showMessage("就绪")

    # ── Auth ────────────────────────────────────────────────

    def _check_auth(self) -> None:
        self._auth_status_label.setText("检查认证状态...")
        self._auth_status_label.setStyleSheet(
            "font-size: 13px; padding: 4px 8px; color: gray;"
        )

        worker = AuthWorker()
        worker.status_ready.connect(self._on_auth_status_ready)
        worker.start()
        self._auth_worker = worker

    def _on_auth_status_ready(self, status: dict) -> None:
        if status["logged_in"]:
            self._logged_in = True
            self._login_btn.hide()
            self._auth_status_label.setText(
                f"✅ 已连接 — {status.get('user_name', '用户')}"
            )
            self._auth_status_label.setStyleSheet(
                "font-size: 13px; padding: 4px 8px; color: darkgreen;"
            )
        elif status["identity"] == "bot":
            self._logged_in = False
            self._login_btn.show()
            self._auth_status_label.setText(
                "⚠ 仅机器人模式 — 点击「连接飞书」完成用户授权"
            )
            self._auth_status_label.setStyleSheet(
                "font-size: 13px; padding: 4px 8px; color: darkorange;"
            )
        else:
            self._logged_in = False
            self._login_btn.show()
            self._auth_status_label.setText(
                "❌ 未连接 — 请先配置飞书并完成授权"
            )
            self._auth_status_label.setStyleSheet(
                "font-size: 13px; padding: 4px 8px; color: darkred;"
            )

    def _on_login(self) -> None:
        """Start device code login."""
        self._login_btn.setEnabled(False)
        self._auth_status_label.setText("启动飞书授权...")

        worker = LoginWorker()
        worker.url_ready.connect(self._on_login_url_ready)
        worker.login_complete.connect(self._on_login_complete)
        worker.error.connect(self._on_login_error)
        worker.start()
        self._login_worker = worker

    def _on_login_url_ready(self, url: str) -> None:
        """Show the verification URL to user."""
        msg = QMessageBox(self)
        msg.setWindowTitle("飞书授权")
        msg.setText("请在浏览器中打开以下链接，完成飞书授权：")
        msg.setInformativeText(url)
        msg.setDetailedText(
            "步骤：\n"
            "1. 点击「复制链接」\n"
            "2. 在浏览器中打开\n"
            "3. 扫码或登录飞书账号\n"
            "4. 确认授权\n\n"
            "完成授权后，本应用将自动继续。"
        )
        msg.setStandardButtons(
            QMessageBox.StandardButton.Open | QMessageBox.StandardButton.Cancel
        )
        msg.button(QMessageBox.StandardButton.Open).setText("复制链接并打开")
        msg.exec()

        if msg.clickedButton() == msg.button(QMessageBox.StandardButton.Open):
            # Copy to clipboard
            from PySide6.QtGui import QGuiApplication
            QGuiApplication.clipboard().setText(url)
            self._auth_status_label.setText(
                "⏳ 等待飞书授权完成...（请在浏览器中完成操作）"
            )

    def _on_login_complete(self, success: bool) -> None:
        self._login_btn.setEnabled(True)
        if success:
            self._check_auth()
            self._status_bar.showMessage("飞书授权成功！", 5000)
        else:
            QMessageBox.warning(self, "授权失败", "飞书授权未能完成，请重试。")
            self._auth_status_label.setText("❌ 授权失败")

    def _on_login_error(self, msg: str) -> None:
        self._login_btn.setEnabled(True)
        QMessageBox.critical(self, "授权错误", msg)
        self._auth_status_label.setText(f"❌ 错误: {msg[:50]}")

    # ── Document Actions ────────────────────────────────────

    def _on_docs_selected(self, docs: list[DocumentModel]) -> None:
        """Handle document selection from search panel."""
        if docs:
            self._doc_list.set_documents(docs)
            self._export_btn.setEnabled(True)

    def _on_export_selected(self) -> None:
        """Export selected documents."""
        docs = self._doc_list.get_selected_documents()
        if not docs:
            # Try to get from search panel's selected items
            docs = self._search_panel.get_selected_documents()

        if not docs:
            QMessageBox.information(self, "提示", "请先在文档列表中选中要导出的文档")
            return

        self._on_export_requested("markdown", docs)

    def _on_export_requested(
        self, fmt: str, docs: list[DocumentModel],
    ) -> None:
        """Handle export request from context menu or button."""
        if not self._logged_in:
            reply = QMessageBox.question(
                self, "未连接飞书",
                "尚未完成飞书用户授权，无法导出。是否现在连接？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_login()
            return

        self._export_panel.add_export_tasks(
            docs, fmt=fmt, output_dir=self._output_dir,
        )
        self._status_bar.showMessage(
            f"开始导出 {len(docs)} 篇文档（{fmt} 格式）", 5000,
        )

    def _on_recursive_export_markdown(self) -> None:
        """Choose a local Markdown file and recursively export Feishu links."""
        if not self._logged_in:
            reply = QMessageBox.question(
                self, "未连接飞书",
                "尚未完成飞书用户授权，无法导出。是否现在连接？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_login()
            return

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择目录 Markdown 文件",
            self._output_dir,
            "Markdown 文件 (*.md);;所有文件 (*.*)",
        )
        if not file_path:
            return

        max_depth = self._depth_spin.value()
        self._export_panel.add_recursive_export_task(
            file_path,
            output_dir=self._output_dir,
            max_depth=max_depth,
        )
        self._status_bar.showMessage(
            f"开始递归导出 Markdown 引用文档（最大深度 {max_depth}）", 5000,
        )

    def _on_recursive_export_url(self) -> None:
        """Export a Feishu URL and its child pages via wiki API."""
        if not self._logged_in:
            reply = QMessageBox.question(
                self, "未连接飞书",
                "尚未完成飞书用户授权，无法导出。是否现在连接？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_login()
            return

        url = self._recursive_url_input.text().strip()
        if not url:
            QMessageBox.information(self, "提示", "请先输入飞书文档 URL")
            return

        max_depth = self._depth_spin.value()
        self._export_panel.add_recursive_url_export_task(
            url,
            output_dir=self._output_dir,
            max_depth=max_depth,
        )
        self._recursive_url_input.clear()
        self._status_bar.showMessage(
            f"开始递归导出 URL 子页面（最大深度 {max_depth}）", 5000,
        )

    def _on_direct_url_export(self) -> None:
        """Export a single Feishu document by URL (non-recursive)."""
        if not self._logged_in:
            reply = QMessageBox.question(
                self, "未连接飞书",
                "尚未完成飞书用户授权，无法导出。是否现在连接？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if reply == QMessageBox.StandardButton.Yes:
                self._on_login()
            return

        url = self._direct_url_input.text().strip()
        if not url:
            QMessageBox.information(self, "提示", "请先粘贴飞书文档 URL")
            return

        self._export_panel.add_single_url_export_task(
            url, output_dir=self._output_dir,
        )
        self._direct_url_input.clear()
        self._status_bar.showMessage("开始直接导出 URL 文档", 5000)

    def _on_choose_output_dir(self) -> None:
        """Open directory picker for export output."""
        dir_path = QFileDialog.getExistingDirectory(
            self, "选择导出目录", self._output_dir,
        )
        if dir_path:
            self._output_dir = dir_path
            self._output_dir_label.setText(f"目录: {dir_path}")

    # ── Dialogs ─────────────────────────────────────────────

    def _show_about(self) -> None:
        QMessageBox.about(
            self, "关于 飞书文档下载器",
            "Lark Doc Downloader v0.1.0\n\n"
            "基于 lark-cli 实现飞书文档搜索与导出。\n"
            "支持格式: Markdown / PDF / DOCX\n\n"
            "项目: D:\\PA\\lark-doc-dl",
        )
