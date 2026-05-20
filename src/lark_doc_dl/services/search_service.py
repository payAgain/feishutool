"""Document search and browse service — wraps lark-cli.

Supports:
- Document search via `lark-cli docs +search`
- Wiki space listing and node browsing
- Drive/folder browsing
"""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

from lark_doc_dl.config import find_lark_cli
from lark_doc_dl.models.document import DocumentModel

_LARK_CLI_CACHED: str | None = None


def _lark_cli() -> str:
    global _LARK_CLI_CACHED
    if _LARK_CLI_CACHED is None:
        _LARK_CLI_CACHED = os.environ.get("LARK_CLI") or find_lark_cli()
    return _LARK_CLI_CACHED


class SearchService:
    """Search and browse Feishu documents via lark-cli."""

    # ── Document Search ─────────────────────────────────────

    def search_docs(
        self, keyword: str, *, page_size: int = 20,
    ) -> list[DocumentModel]:
        """Search documents by keyword.

        Returns:
            List of DocumentModel matching the keyword.
        """
        result = self._run([
            _lark_cli(), "docs", "+search",
            "--query", keyword,
            "--page-size", str(page_size),
            "--format", "json",
        ])
        items = self._extract_items(result, key="results")
        return [DocumentModel.from_search_result(item) for item in items]

    # ── Wiki Browse ─────────────────────────────────────────

    def list_wiki_spaces(self) -> list[dict[str, Any]]:
        """List all accessible wiki/knowledge spaces.

        Returns:
            Raw space info list.
        """
        result = self._run([
            _lark_cli(), "wiki", "spaces", "list", "--format", "json",
        ])
        return self._extract_items(result, key="items")

    def list_wiki_nodes(
        self, space_id: str, *, page_size: int = 50,
    ) -> list[DocumentModel]:
        """List nodes (pages) in a wiki space.

        Returns:
            List of DocumentModel.
        """
        params = json.dumps({"space_id": space_id, "page_size": page_size})
        result = self._run([
            _lark_cli(), "wiki", "nodes", "list",
            "--params", params,
            "--format", "json",
        ])
        items = self._extract_items(result, key="items")
        return [DocumentModel.from_wiki_node(item) for item in items]

    def get_wiki_node_info(
        self, token: str, obj_type: str = "",
    ) -> dict[str, Any]:
        """Resolve a token to its wiki node info.

        Accepts both wiki node tokens (``wikcnKQ1k3p...``) and
        cloud document tokens (``doccnzAaOD...``). Pass *obj_type* when
        using a document token so the API can route correctly.

        Returns:
            dict with space_id, node_token, obj_token, obj_type,
            title, has_child, parent_node_token.
            Empty dict if the token is not found in any wiki space.
        """
        params_dict: dict[str, Any] = {"token": token}
        if obj_type:
            params_dict["obj_type"] = obj_type
        params = json.dumps(params_dict)
        try:
            result = self._run([
                _lark_cli(), "wiki", "spaces", "get_node",
                "--params", params,
                "--format", "json",
            ])
            return self._extract_data(result, key="node")
        except RuntimeError:
            return {}

    def list_wiki_children(
        self, space_id: str, parent_node_token: str, *,
        page_size: int = 50,
    ) -> list[DocumentModel]:
        """List child pages of a wiki node.

        Args:
            space_id: wiki space id (from get_wiki_node_info result).
            parent_node_token: the parent's ``node_token`` (NOT obj_token).

        Returns:
            List of DocumentModel for child nodes.
        """
        params = json.dumps({
            "space_id": space_id,
            "parent_node_token": parent_node_token,
            "page_size": page_size,
        })
        result = self._run([
            _lark_cli(), "wiki", "nodes", "list",
            "--params", params,
            "--format", "json",
        ])
        items = self._extract_items(result, key="items")
        return [DocumentModel.from_wiki_node(item) for item in items]

    # ── Drive Browse ────────────────────────────────────────

    def list_drive_folder(
        self, folder_token: str = "", *, page_size: int = 50,
    ) -> list[DocumentModel]:
        """List files/folders in a Drive folder.

        Note: This requires lark-cli v1.0.30+. Falls back to empty list
        if command is not available.

        Args:
            folder_token: Root folder if empty.

        Returns:
            List of DocumentModel.
        """
        if folder_token:
            params = json.dumps({
                "folder_token": folder_token,
                "page_size": page_size,
            })
        else:
            params = json.dumps({"page_size": page_size})

        try:
            result = self._run([
                _lark_cli(), "drive", "folders", "list_children",
                "--params", params,
                "--format", "json",
            ])
            items = self._extract_items(result, key="children")
            return [DocumentModel.from_drive_file(item) for item in items]
        except RuntimeError:
            # Drive folder browsing may not be supported in older lark-cli
            return []

    # ── Internal ────────────────────────────────────────────

    @staticmethod
    def _run(cmd: list[str]) -> dict[str, Any]:
        """Run a lark-cli command and parse JSON output."""
        try:
            proc = subprocess.run(
                cmd, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=60,
            )
            if proc.returncode != 0:
                error = proc.stderr.strip() or proc.stdout.strip()
                raise RuntimeError(
                    f"Command failed: {' '.join(cmd)}\n{error}"
                )
            return json.loads(proc.stdout)
        except FileNotFoundError:
            raise RuntimeError(
                f"lark-cli not found. Install: npm install -g @larksuite/cli"
            )
        except json.JSONDecodeError as e:
            raise RuntimeError(
                f"Failed to parse lark-cli output: {e}"
            )

    @staticmethod
    def _extract_items(
        data: dict[str, Any], key: str,
    ) -> list[dict[str, Any]]:
        """Extract items list from lark-cli response.

        Different endpoints use different keys:
        - docs +search → data.results
        - wiki spaces list → data.spaces
        - wiki list_nodes → data.items (or data.nodes)
        - drive folders list_children → data.children
        """
        inner = data.get("data", data)
        # Direct key
        items = inner.get(key, [])
        if not isinstance(items, list):
            items = []
        return items

    @staticmethod
    def _extract_data(
        data: dict[str, Any], key: str,
    ) -> dict[str, Any]:
        """Extract a single data object from lark-cli response."""
        obj = data.get("data", data).get(key, {})
        if not isinstance(obj, dict):
            return {}
        return obj
