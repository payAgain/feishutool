"""Image downloader for markdown exports.

After lark-cli exports a document to markdown, images are dropped
entirely (drive +export produces text-only Markdown). This module
re-fetches document content, downloads images, and rewrites the
exported Markdown with local image references.

Flow:
1. ``lark-cli docs +fetch --api-version v1`` → Markdown with ``<image token=.../>`` tags
2. Extract image file_tokens from ``<image>`` tags
3. ``lark-cli docs +media-preview --token <token> --output <path>`` → download each image
   (uses ``/drive/v1/medias/{token}/preview_download`` which works for docx images,
   unlike ``/download`` which returns 403 for inline document images)
4. Replace ``<image .../>`` tags with ``![](./images/img_XX.png)``
5. Overwrite the exported .md
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from lark_doc_dl.config import find_lark_cli

_LARK_CLI_CACHED: str | None = None


def _lark_cli() -> str:
    global _LARK_CLI_CACHED
    if _LARK_CLI_CACHED is None:
        import os
        _LARK_CLI_CACHED = os.environ.get("LARK_CLI") or find_lark_cli()
    return _LARK_CLI_CACHED


def _debug(msg: str) -> None:
    print(f"[image_downloader] {msg}", file=sys.stderr, flush=True)


# Regex to strip chars invalid in Windows filenames (ASCII + full-width)
_INVALID_PATH_RE = re.compile(r'[<>:"/\\|?*\n\r：？（）【】]+')


def _slugify(title: str, max_len: int = 30) -> str:
    """Convert a document title into a safe filename prefix.

    Example: "项目核心内容图示（选看了解即可）" → "项目核心内容图示"
    """
    slug = _INVALID_PATH_RE.sub("", title)
    slug = re.sub(r"[（(].*?[）)]", "", slug)  # remove parenthetical notes
    slug = re.sub(r"\s+", "", slug)
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip()
    return slug or "doc"


# v1 markdown: <image token="XXX" width="..." height="..." align="..."/>
_IMAGE_TAG_RE = re.compile(
    r'<image\s+token="([^"]+)"[^>]*/>',
    re.IGNORECASE,
)

# v2 document HTML: <img src="XXX" name="..." .../>
_V2_IMG_RE = re.compile(
    r'<img\s+[^>]*src="([^"]+)"[^>]*/>',
    re.IGNORECASE,
)


class ImageDownloader:
    """Downloads images from Feishu docx documents.

    Usage::

        downloader = ImageDownloader()
        count = downloader.process_markdown("output/doc.md", doc_token="J0Ms...")
    """

    def __init__(self, images_dir_name: str = "images") -> None:
        self._images_dir_name = images_dir_name

    # ── Public API ──────────────────────────────────────────

    def process_markdown(
        self,
        md_path: str | Path,
        doc_token: str,
    ) -> int:
        """Download images and rewrite the exported Markdown.

        Returns:
            Number of images downloaded and replaced.
        """
        md_path = Path(md_path)
        if not md_path.exists():
            _debug(f"Markdown file not found: {md_path}")
            return 0

        # 1. Fetch v1 markdown content (has <image> tags)
        v1_md, v1_title = self._fetch_v1_markdown(doc_token)
        if v1_md is None:
            _debug("Failed to fetch v1 markdown")
            return 0

        # 2. Extract image tokens
        file_tokens = _IMAGE_TAG_RE.findall(v1_md)
        if not file_tokens:
            _debug(f"No <image> tags found in document {doc_token}")
            return 0

        _debug(f"Found {len(file_tokens)} image(s) in v1 markdown")

        # 3. Download images via media-preview (not media-download — works for docx)
        images_dir = md_path.parent / self._images_dir_name
        slug = _slugify(v1_title) if v1_title else "doc"
        local_paths = self._download_images(file_tokens, images_dir, slug)

        if not local_paths:
            _debug("All image downloads failed — keeping original markdown")
            return 0

        # 4. Build final markdown: replace <image> tags with ![](local)
        body = v1_md
        path_iter = iter(local_paths)
        replaced = 0

        def _replacer(m: re.Match) -> str:
            nonlocal replaced
            try:
                lp = next(path_iter)
            except StopIteration:
                return m.group(0)
            replaced += 1
            return f"![]({lp})"

        new_body = _IMAGE_TAG_RE.sub(_replacer, body)

        # Prepend H1 title if v1 didn't include it
        final_md = new_body
        if v1_title:
            h1 = f"# {v1_title}"
            if not new_body.lstrip().startswith(h1):
                final_md = f"{h1}\n\n{new_body}"

        md_path.write_text(final_md, encoding="utf-8")
        _debug(f"Replaced {replaced} image(s) in {md_path.name}")

        return replaced

    # ── Data Fetching ───────────────────────────────────────

    def _fetch_v1_markdown(self, doc_token: str) -> tuple[str | None, str]:
        """Fetch v1 markdown (with <image token=.../> tags) and title.

        Returns:
            (markdown_body, title)
        """
        # --api-version omitted intentionally: older lark-cli (1.0.9)
        # doesn't recognise the flag.  Both versions default to v1.
        rv = self._run_lark_cli([
            "docs", "+fetch", "--doc", doc_token,
            "--format", "json", "--as", "user",
        ], "v1 fetch")
        if rv is None:
            return None, ""

        try:
            data = json.loads(rv)
        except json.JSONDecodeError:
            return None, ""

        inner = data.get("data", {})
        title = ""
        markdown_body = ""
        if isinstance(inner, dict):
            markdown_body = inner.get("markdown", "")
            title = inner.get("title", "")

        _debug(f"v1: {len(markdown_body)} chars, title='{title}', {len(_IMAGE_TAG_RE.findall(markdown_body))} images")
        return markdown_body, title

    # ── Image Download ──────────────────────────────────────

    def _download_images(
        self,
        file_tokens: list[str],
        images_dir: Path,
        slug: str,
    ) -> list[str]:
        """Download images via ``lark-cli docs +media-preview``.

        Images are named ``{slug}_img_{NN}.png`` to avoid collisions
        when exporting multiple documents to the same directory.

        Uses the ``/preview_download`` endpoint which works for inline
        docx images (unlike ``/download`` which returns 403).
        """
        images_dir.mkdir(parents=True, exist_ok=True)
        local_paths: list[str] = []

        for i, ft in enumerate(file_tokens):
            idx_str = f"{i + 1:02d}"
            base_name = f"{slug}_{idx_str}"

            cmd = [
                _lark_cli(), "docs", "+media-preview",
                "--token", ft,
                "--output", base_name,
                "--overwrite",
                "--as", "user",
            ]
            _debug(f"Downloading image {i + 1}/{len(file_tokens)}: {ft[:30]}...")

            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                    timeout=120,
                    cwd=str(images_dir),
                )
            except subprocess.TimeoutExpired:
                _debug(f"  Image {i + 1} download timed out")
                continue
            except Exception as e:
                _debug(f"  Image {i + 1} download error: {e}")
                continue

            if proc.returncode != 0:
                err_msg = self._extract_error(proc.stdout, proc.stderr)
                _debug(f"  Image {i + 1} download failed: {err_msg}")
                continue

            downloaded = self._find_downloaded_file(images_dir, base_name)
            if downloaded:
                local_path = f"{self._images_dir_name}/{downloaded.name}"
                local_paths.append(local_path)
                _debug(f"  Downloaded: {local_path}")
            else:
                _debug(f"  Image {i + 1} file not found after download")

        return local_paths

    # ── Helpers ─────────────────────────────────────────────

    def _run_lark_cli(self, args: list[str], label: str) -> str | None:
        """Run a lark-cli command and return stdout, or None on failure."""
        _debug(f"Running {label}: lark-cli {' '.join(args)}")
        try:
            proc = subprocess.run(
                [_lark_cli()] + args,
                capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=60,
            )
        except FileNotFoundError:
            _debug(f"lark-cli not found ({label})")
            return None
        except subprocess.TimeoutExpired:
            _debug(f"{label} timed out")
            return None

        if proc.returncode != 0:
            stderr = proc.stderr.strip()
            _debug(f"{label} failed (rc={proc.returncode}): {stderr[:200]}")
            return None

        raw = proc.stdout.strip()
        _debug(f"{label} response: {len(raw)} chars")
        return raw

    @staticmethod
    def _extract_error(stdout: str, stderr: str) -> str:
        """Extract meaningful error from lark-cli output."""
        if stdout:
            try:
                data = json.loads(stdout)
                err = data.get("error", {})
                if isinstance(err, dict):
                    return err.get("message", json.dumps(err, ensure_ascii=False)[:200])
            except json.JSONDecodeError:
                pass
        return stderr.strip()[:200] if stderr else "unknown error"

    @staticmethod
    def _find_downloaded_file(images_dir: Path, base_name: str) -> Path | None:
        """Find file saved by lark-cli (may have auto-added extension)."""
        candidates = list(images_dir.glob(f"{base_name}.*"))
        if candidates:
            return candidates[0]
        candidates = list(images_dir.glob(f"{base_name}*"))
        if candidates:
            candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return candidates[0]
        return None


def download_images_for_markdown(
    md_path: str | Path,
    doc_token: str,
    images_dir_name: str = "images",
) -> int:
    """Convenience function: download and localize images for a Markdown export."""
    downloader = ImageDownloader(images_dir_name=images_dir_name)
    return downloader.process_markdown(md_path, doc_token)
