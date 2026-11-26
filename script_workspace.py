"""Workspace-scoped Genesis script file helpers."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class ScriptWorkspace:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        for name in ("scripts/draft", "scripts/reviewed", "scripts/archive", "analysis", "reports"):
            (self.root / name).mkdir(parents=True, exist_ok=True)

    def resolve(self, relative_path: str) -> Path:
        if not isinstance(relative_path, str) or not relative_path.strip():
            raise ValueError("script path must be a non-empty workspace-relative path")
        candidate = (self.root / relative_path).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise ValueError("script path must remain inside the Genesis project workspace") from exc
        if candidate.suffix.lower() not in {".py", ".script", ".txt"}:
            raise ValueError("only .py, .script and .txt workspace files are supported")
        return candidate

    def write_draft(self, relative_path: str, content: str, context: dict[str, Any] | None = None, overwrite: bool = False) -> dict[str, Any]:
        path = self.resolve(relative_path)
        if not relative_path.replace("\\", "/").startswith("scripts/draft/"):
            raise ValueError("new scripts must be created under scripts/draft")
        if not isinstance(content, str) or not content.strip():
            raise ValueError("script content must be non-empty")
        if path.exists() and not overwrite:
            raise FileExistsError(f"draft already exists; pass overwrite=true to replace it: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
        metadata = {"path": str(path), "sha256": digest, "created_at": datetime.now(timezone.utc).isoformat(), "context": context or {}}
        path.with_suffix(path.suffix + ".json").write_text(json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8")
        return metadata

    def read(self, relative_path: str) -> dict[str, Any]:
        path = self.resolve(relative_path)
        if not path.is_file():
            raise FileNotFoundError(str(path))
        content = path.read_text(encoding="utf-8")
        return {"path": str(path), "content": content, "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest()}

    def record_report(self, name: str, report: dict[str, Any]) -> dict[str, Any]:
        safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._") or "execution"
        path = self.root / "reports" / f"{safe}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return {"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
