"""Resource ownership checks for the isolated 04-D-3 acceptance run."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
SCREENSHOT_ROOT = Path("docs/screenshots/04-d/04-d-3")
FORBIDDEN_SCREENSHOT_ROOTS = (
    Path("docs/screenshots/04-c-1"),
    Path("docs/screenshots/04-c-2"),
    Path("docs/screenshots/04-c-3"),
    Path("docs/screenshots/04-d/04-d-1"),
    Path("docs/screenshots/04-d/04-d-2"),
)


def validate_run_id(run_id: str) -> str:
    if not RUN_ID_PATTERN.fullmatch(run_id):
        raise ValueError("E2E_RUN_ID 缺失或格式非法")
    return run_id


def owned_data_dir(
    run_id: str,
    data_dir: Path,
    *,
    tmp_root: Path | None = None,
) -> Path:
    validate_run_id(run_id)
    root = (tmp_root or Path(os.environ.get("TEMP", "/tmp"))).resolve()
    candidate = data_dir.resolve()
    prefix = f"tf_e2e_pg_{run_id}_"
    if not candidate.name.startswith(prefix):
        raise ValueError("临时数据库目录不属于当前运行")
    if candidate.is_symlink() or not candidate.is_dir():
        raise ValueError("临时数据库目录必须是真实目录")
    if candidate.parent != root:
        raise ValueError("临时数据库目录必须直接位于临时根目录")
    return candidate


def screenshot_dir(path: Path, *, repo_root: Path) -> Path:
    """Allow only docs/screenshots/04-d/04-d-3; reject all historical roots."""
    root = repo_root.resolve()
    candidate = (root / path).resolve() if not path.is_absolute() else path.resolve()
    allowed = (root / SCREENSHOT_ROOT).resolve()
    if candidate != allowed and allowed not in candidate.parents:
        raise ValueError("04-D-3 截图只能写入 docs/screenshots/04-d/04-d-3")
    for forbidden in FORBIDDEN_SCREENSHOT_ROOTS:
        bad = (root / forbidden).resolve()
        if candidate == bad or bad in candidate.parents:
            raise ValueError("禁止覆盖历史验收截图")
    return candidate


def cleanup_owned_data_dir(run_id: str, data_dir: Path, *, tmp_root: Path | None = None) -> None:
    """Remove exactly one owned directory; never scan or bulk-delete."""
    owned = owned_data_dir(run_id, data_dir, tmp_root=tmp_root)
    shutil.rmtree(owned, ignore_errors=False)


__all__ = [
    "SCREENSHOT_ROOT",
    "cleanup_owned_data_dir",
    "owned_data_dir",
    "screenshot_dir",
    "validate_run_id",
]
