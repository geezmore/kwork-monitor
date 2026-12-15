from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime
from pathlib import Path


class SeenStore:
    """Хранилище уже виденных заданий Kwork (data/state.json)."""

    def __init__(self, path: Path, retention_days: int = 21) -> None:
        self.path = Path(path)
        self.retention_days = retention_days
        self._seen: dict[int, float] = {}
        self._exists = self.path.exists()
        if self._exists:
            self._load()

    @property
    def initialized(self) -> bool:
        return self._exists

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            seen = raw.get("seen") if isinstance(raw, dict) else {}
            if not isinstance(seen, dict):
                seen = {}
            self._seen = {int(k): float(v) for k, v in seen.items()}
        except Exception as exc:  # noqa: BLE001
            logging.warning("Файл состояния %s повреждён (%s) — начну с чистого листа.", self.path, exc)
            self._seen = {}
            self._exists = False

    def __contains__(self, want_id: int) -> bool:
        return int(want_id) in self._seen

    def mark(self, want_ids) -> None:
        now = time.time()
        for want_id in want_ids:
            self._seen[int(want_id)] = now

    def prune(self) -> None:
        cutoff = time.time() - self.retention_days * 86400
        self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.prune()
        payload = {
            "updated_at": datetime.now().isoformat(timespec="seconds"),
            "seen": {str(k): v for k, v in self._seen.items()},
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)  # на Linux: состояние не должно быть доступно другим
        except OSError:
            pass
        os.replace(tmp, self.path)
        self._exists = True
