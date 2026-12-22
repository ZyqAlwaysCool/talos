"""本地文件存储实现：路径边界校验与阻塞 I/O 隔离。"""

from __future__ import annotations

from pathlib import Path

from domain.errors import FILE_ERROR_TOO_LARGE, BusinessError
from infrastructure.concurrency import run_blocking


class LocalFileStorage:
    def __init__(
        self,
        base_dir: str | Path,
        max_size_bytes: int = 100 * 1024 * 1024,
    ) -> None:
        self._base_dir = Path(base_dir)
        self._max_size_bytes = max_size_bytes

    def _resolve_path(self, path: str) -> Path:
        if not path:
            raise ValueError("file path must not be empty")
        candidate_input = Path(path)
        if candidate_input.is_absolute():
            raise ValueError("absolute file path is not allowed")
        base = self._base_dir.expanduser().resolve(strict=False)
        candidate = (base / candidate_input).resolve(strict=False)
        try:
            candidate.relative_to(base)
        except ValueError as exc:
            raise ValueError(f"file path escapes base directory: {path}") from exc
        if candidate == base:
            raise ValueError("file path must refer to a file inside base directory")
        return candidate

    async def save(self, filename: str, content: bytes) -> str:
        # max_size_bytes <= 0 表示不限制单文件大小
        if self._max_size_bytes > 0 and len(content) > self._max_size_bytes:
            raise BusinessError(FILE_ERROR_TOO_LARGE)

        def _save_sync() -> str:
            target = self._resolve_path(filename)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            base = self._base_dir.expanduser().resolve(strict=False)
            return target.relative_to(base).as_posix()

        return await run_blocking(_save_sync)

    async def read(self, path: str) -> bytes:
        def _read_sync() -> bytes:
            target = self._resolve_path(path)
            return target.read_bytes()

        return await run_blocking(_read_sync)

    async def delete(self, path: str) -> bool:
        def _delete_sync() -> bool:
            target = self._resolve_path(path)
            try:
                target.unlink()
            except FileNotFoundError:
                return False
            return True

        return await run_blocking(_delete_sync)

    async def exists(self, path: str) -> bool:
        def _exists_sync() -> bool:
            target = self._resolve_path(path)
            return target.exists()

        return await run_blocking(_exists_sync)
