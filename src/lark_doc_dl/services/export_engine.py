"""Export engine — wraps lark-cli drive +export for document export.

Uses lark-cli's built-in export workflow:
1. `drive +export` — creates export task, polls, downloads (all-in-one)
2. Handles progress updates via callbacks
3. Supports concurrent batch export
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import Callable

from lark_doc_dl.config import find_lark_cli
from lark_doc_dl.models.document import (
    DocumentModel,
    ExportFormat,
    ExportStatus,
    ExportTask,
)
from lark_doc_dl.services.image_downloader import download_images_for_markdown

_LARK_CLI_CACHED: str | None = None


def _lark_cli() -> str:
    global _LARK_CLI_CACHED
    if _LARK_CLI_CACHED is None:
        _LARK_CLI_CACHED = os.environ.get("LARK_CLI") or find_lark_cli()
    return _LARK_CLI_CACHED


ProgressCallback = Callable[[ExportTask], None]


def _sanitize_filename(name: str, max_len: int = 60) -> str:
    """Clean a document title into a safe, short filename.

    Removes chars invalid on Windows (including full-width punctuation
    that can balloon path length), trims whitespace, truncates.
    """
    sanitized = re.sub(r'[<>:"/\\|?*：？（）【】]', '', name)
    sanitized = re.sub(r'\s+', ' ', sanitized).strip()
    if not sanitized:
        sanitized = "untitled"
    if len(sanitized) > max_len:
        sanitized = sanitized[:max_len].rstrip()
    return sanitized


def _debug(msg: str) -> None:
    """Write debug output to stderr so it appears in console."""
    print(f"[export_engine] {msg}", file=sys.stderr, flush=True)


class ExportEngine:
    """Document export engine.

    Wraps `lark-cli drive +export` which handles the full
    create-task → poll → download pipeline.
    """

    def __init__(self, default_output_dir: str | Path = "") -> None:
        self._default_output_dir = Path(default_output_dir or Path.cwd())
        self._tasks: dict[str, ExportTask] = {}
        self._lock = threading.Lock()

    # ── Export Methods ──────────────────────────────────────

    def export_document(
        self,
        doc: DocumentModel,
        fmt: ExportFormat = ExportFormat.MARKDOWN,
        output_dir: str | Path = "",
        *,
        on_progress: ProgressCallback | None = None,
        task_id: str = "",
    ) -> ExportTask:
        """Export a single document using lark-cli."""
        task = ExportTask(
            doc=doc,
            fmt=fmt,
            task_id=task_id,
            output_dir=str(output_dir or self._default_output_dir),
        )

        with self._lock:
            self._tasks[task.task_id] = task

        try:
            self._do_export(task, on_progress=on_progress)
        except Exception as e:
            _debug(f"Export error for {doc.title}: {e}")
            task.status = ExportStatus.FAILED
            task.error = str(e)
            task.message = f"导出失败: {e}"
            if on_progress:
                on_progress(task)

        with self._lock:
            self._tasks[task.task_id] = task
        return task

    def export_documents_batch(
        self,
        docs: list[DocumentModel],
        fmt: ExportFormat = ExportFormat.MARKDOWN,
        output_dir: str | Path = "",
        *,
        on_progress: ProgressCallback | None = None,
        concurrency: int = 3,
    ) -> list[ExportTask]:
        """Export multiple documents concurrently."""

        def _worker(
            tasks: list[ExportTask],
            results: list[ExportTask],
            idx_lock: threading.Lock,
        ) -> None:
            while True:
                with idx_lock:
                    pending = [t for t in tasks if t.status == ExportStatus.PENDING]
                    if not pending:
                        break
                    current = pending[0]
                    current.status = ExportStatus.EXPORTING

                try:
                    self._do_export(current, on_progress=on_progress)
                except Exception as e:
                    _debug(f"Batch worker error: {e}")
                    current.status = ExportStatus.FAILED
                    current.error = str(e)
                    current.message = f"导出失败: {e}"

                with idx_lock:
                    results.append(current)

        output_path = Path(output_dir or self._default_output_dir)
        doc_tasks = [
            ExportTask(doc=doc, fmt=fmt, output_dir=str(output_path))
            for doc in docs
        ]
        for t in doc_tasks:
            with self._lock:
                self._tasks[t.task_id] = t

        if not docs:
            return []

        _debug(f"Starting batch export: {len(docs)} docs, format={fmt.value}")

        results: list[ExportTask] = []
        idx_lock = threading.Lock()
        actual_concurrency = min(concurrency, len(doc_tasks))
        threads = [
            threading.Thread(target=_worker, args=(doc_tasks, results, idx_lock))
            for _ in range(actual_concurrency)
        ]

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        _debug(f"Batch export complete: {len(results)} / {len(docs)} done")
        return results

    # ── Internal Export Logic ───────────────────────────────

    def _do_export(
        self,
        task: ExportTask,
        *,
        on_progress: ProgressCallback | None = None,
    ) -> None:
        """Execute the actual export via lark-cli."""
        output_dir = Path(task.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        task.status = ExportStatus.EXPORTING
        task.progress = 5
        task.message = "准备导出..."
        if on_progress:
            on_progress(task)

        # Build lark-cli command using relative output-dir
        # (lark-cli requires relative path within CWD)
        cmd = [
            _lark_cli(), "drive", "+export",
            "--token", task.doc.token,
            "--doc-type", task.doc.doc_type,
            "--file-extension", task.fmt.value,
            "--output-dir", ".",  # relative — cwd will be set to output_dir
            "--overwrite",
            "--as", "user",
        ]

        cmd_str = " ".join(str(c) for c in cmd)
        _debug(f"Running: {cmd_str[:200]}")
        _debug(f"CWD: {output_dir.resolve()}")

        task.progress = 10
        task.message = "导出中..."
        if on_progress:
            on_progress(task)

        env = os.environ.copy()

        try:
            proc = subprocess.run(
                cmd,
                capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=120,
                env=env,
                cwd=str(output_dir.resolve()),  # lark-cli requires CWD as output dir
            )
        except FileNotFoundError as e:
            raise RuntimeError(
                f"lark-cli 未找到: {e}. 请确认已安装: npm install -g @larksuite/cli"
            )

        _debug(f"Command exit code: {proc.returncode}")

        # Handle proxy warnings in stderr
        stderr = proc.stderr.strip()
        if stderr:
            _debug(f"stderr: {stderr[:200]}")

        if proc.returncode != 0:
            # Parse the API error JSON from lark-cli output
            api_error = self._parse_api_error(proc)
            error_msg = api_error.get("message", "") or (stderr or proc.stdout.strip())

            _debug(f"Export failed: {error_msg[:300]}")

            if "need_user_authorization" in error_msg:
                raise PermissionError("需要飞书用户授权才能导出。请先连接飞书账号。")
            if "forbidden" in error_msg.lower():
                raise PermissionError("没有权限导出该文档。请确认你有该文档的访问权限。")
            if "not found" in error_msg.lower() or "not exist" in error_msg.lower():
                raise RuntimeError(
                    f"文档未找到或已删除。\n"
                    f"文档: {task.doc.title}\n"
                    f"token: {task.doc.token}"
                )
            if "invalid param" in error_msg.lower() or api_error.get("code") == 2889904:
                # Wrong doc_type — try fallback
                fallback = self._try_fallback_types(task, cmd)
                if fallback:
                    return

            raise RuntimeError(
                f"导出失败: {error_msg[:200]}\n"
                f"文档: {task.doc.title}\n"
                f"token: {task.doc.token}"
            )

        task.progress = 70
        task.message = "处理导出结果..."
        if on_progress:
            on_progress(task)

        # Resolve output path from JSON response
        try:
            self._resolve_output_path(task, proc, output_dir)
        except Exception as e:
            _debug(f"Path resolution warning: {e}")
            # Non-fatal: task is still complete

        # Rename file from token-based name to document title
        try:
            self._rename_to_title(task, output_dir)
        except Exception as e:
            _debug(f"Rename warning: {e}")

        task.status = ExportStatus.COMPLETED
        task.progress = 100
        task.message = "导出完成"
        _debug(f"Export complete: {task.output_path}")
        if on_progress:
            on_progress(task)

        # Post-process: download and localize images for markdown exports
        if task.fmt == ExportFormat.MARKDOWN and task.output_path:
            try:
                image_count = download_images_for_markdown(
                    task.output_path, task.doc.token,
                )
                if image_count > 0:
                    task.message = f"导出完成（含 {image_count} 张图片）"
                    if on_progress:
                        on_progress(task)
            except Exception as e:
                _debug(f"Image download warning (non-fatal): {e}")
                # Keep markdown as-is; image download is best-effort

    def _resolve_output_path(
        self, task: ExportTask, proc: subprocess.CompletedProcess,
        output_dir: Path,
    ) -> None:
        """Find the actual output file from lark-cli's JSON response."""
        stdout = proc.stdout.strip()
        _debug(f"stdout: {stdout[:300]}")

        # Parse JSON response — lark-cli returns {"ok":true,"data":{...}}
        if stdout.startswith("{"):
            data = json.loads(stdout)
            inner = data.get("data", {})
            saved_path = inner.get("saved_path", "")
            if saved_path:
                p = Path(saved_path)
                if p.exists():
                    # Use the path as-is; Path.resolve() can hang on very
                    # long Windows paths (>260 chars).
                    task.output_path = str(p)
                    _debug(f"Output path (from JSON): {task.output_path}")
                    return

            # Try file_name
            file_name = inner.get("file_name", "")
            if file_name:
                p = output_dir / file_name
                if p.exists():
                    task.output_path = str(p)
                    _debug(f"Output path (filename): {task.output_path}")
                    return

        # Fallback: find newest file with matching extension
        ext_map = {"markdown": "md", "pdf": "pdf", "docx": "docx"}
        ext = ext_map.get(task.fmt.value, task.fmt.value)
        candidates = list(output_dir.glob(f"*.{ext}"))
        if candidates:
            candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            task.output_path = str(candidates[0].resolve())
            _debug(f"Output path (glob fallback): {task.output_path}")
        else:
            task.output_path = str(output_dir / f"{task.doc.title}.{ext}")
            _debug(f"Output path (guess): {task.output_path}")

    def _rename_to_title(
        self, task: ExportTask, output_dir: Path,
    ) -> None:
        """Rename exported file from lark-cli's raw filename to sanitized title.

        Only renames if the source filename contains characters that are
        actually invalid on Windows (``<>:"/\\|?*``).  If the source
        name is already clean-enough we keep it — avoiding a redundant
        filesystem operation that can hang on borderline paths.
        """
        if not task.output_path:
            return

        src = Path(task.output_path)
        if not src.exists():
            _debug(f"Rename skipped: source not found: {src.name}")
            return

        # Skip rename if source name is already free of truly invalid chars.
        # Full-width punctuation (：？（）) and long titles are valid on
        # Windows — only ASCII ＜＞：＂／＼｜？＊ need stripping.
        if not re.search(r'[<>:"/\\|?*]', src.name):
            _debug(f"Rename skipped: source name is clean: {src.name}")
            return

        ext = src.suffix
        safe_title = _sanitize_filename(task.doc.title)
        dest = (output_dir / safe_title).with_suffix(ext)

        # Avoid overwriting
        counter = 1
        while dest.exists():
            dest = (output_dir / f"{safe_title}_{counter}").with_suffix(ext)
            counter += 1

        if src == dest:
            return

        _debug(f"Rename: {src.name} → {dest.name}")
        try:
            src.rename(dest)
            task.output_path = str(dest)
            _debug(f"Renamed to: {task.output_path}")
        except OSError as e:
            _debug(f"Rename failed (non-fatal, kept original): {e}")

    # ── Error Handling ──────────────────────────────────────

    @staticmethod
    def _parse_api_error(proc: subprocess.CompletedProcess) -> dict:
        """Try to extract the API error JSON from lark-cli output.

        Returns a flat dict with 'code' and 'message' keys.
        """
        for src in (proc.stderr, proc.stdout):
            if not src:
                continue
            start = src.find("{")
            if start < 0:
                continue
            end = src.rfind("}")
            if end <= start:
                continue
            try:
                raw = json.loads(src[start:end + 1])
                # API errors are nested under result.get("error", {})
                err = raw.get("error", {})
                if not err and not raw.get("ok", True):
                    err = raw  # direct error response
                if err:
                    return {
                        "code": err.get("code", 0),
                        "message": err.get("message", str(err)),
                        "type": err.get("type", ""),
                    }
                return {}
            except json.JSONDecodeError:
                continue
        return {}

    def _try_fallback_types(
        self, task: ExportTask, cmd_template: list[str],
    ) -> bool:
        """When invalid param, try alternative doc types.

        Returns True if a fallback succeeded.
        """
        fallback_types = ["docx", "doc"]
        current = task.doc.doc_type

        for alt in fallback_types:
            if alt == current:
                continue

            _debug(f"Trying fallback doc_type={alt} for {task.doc.title}")
            cmd = cmd_template.copy()
            # Replace --doc-type <current> with --doc-type <alt>
            for i, arg in enumerate(cmd):
                if arg == "--doc-type" and i + 1 < len(cmd):
                    if cmd[i + 1] == current:
                        cmd[i + 1] = alt
                        break

            try:
                env = os.environ.copy()
                proc = subprocess.run(
                    cmd, capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                    timeout=120, env=env,
                    cwd=Path(task.output_dir).resolve(),
                )
                if proc.returncode == 0:
                    _debug(f"Fallback doc_type={alt} succeeded for {task.doc.title}!")
                    task.doc.doc_type = alt
                    self._resolve_output_path(task, proc, Path(task.output_dir))
                    self._rename_to_title(task, Path(task.output_dir))
                    return True
                else:
                    err = self._parse_api_error(proc)
                    _debug(f"Fallback {alt} also failed: {err.get('message','')[:100]}")
            except Exception as e:
                _debug(f"Fallback {alt} error: {e}")

        return False
