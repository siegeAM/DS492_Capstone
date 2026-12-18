"""Daily spend caps and a local run log. Neither file stores the API key."""

from __future__ import annotations

import json
import threading
from datetime import date
from pathlib import Path


class UsageBook:
    def __init__(self, path: Path, daily_usd: float, visitor_usd: float) -> None:
        self.path = path
        self.daily_usd = daily_usd
        self.visitor_usd = visitor_usd
        self._lock = threading.Lock()

    def snapshot(self, visitor: str) -> dict:
        with self._lock:
            data = self._load()
            spent = float(data["visitors"].get(visitor, 0.0))
            return {
                "day": data["date"],
                "daily_usd": self.daily_usd,
                "daily_spent": data["total"],
                "visitor_usd": self.visitor_usd,
                "visitor_spent": spent,
            }

    def block_reason(self, visitor: str) -> str | None:
        with self._lock:
            data = self._load()
            if data["total"] >= self.daily_usd:
                return "The daily spend cap is used up. Try again tomorrow."
            spent = float(data["visitors"].get(visitor, 0.0))
            if spent >= self.visitor_usd:
                return "Your spend cap for today is used up. Try again tomorrow."
            return None

    def charge(self, visitor: str, usd: float) -> None:
        if usd <= 0:
            return
        with self._lock:
            data = self._load()
            data["total"] = round(data["total"] + usd, 6)
            data["visitors"][visitor] = round(float(data["visitors"].get(visitor, 0.0)) + usd, 6)
            self._save(data)

    def _load(self) -> dict:
        today = date.today().isoformat()
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text())
            except json.JSONDecodeError:
                data = {}
            if data.get("date") == today and isinstance(data.get("visitors"), dict):
                data["total"] = float(data.get("total") or 0.0)
                return data
        return {"date": today, "total": 0.0, "visitors": {}}

    def _save(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data))


class RunLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def append(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def recent(self, limit: int = 12) -> list[dict]:
        if not self.path.exists():
            return []
        with self._lock:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        rows = []
        for line in lines[-limit:]:
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        rows.reverse()
        return rows
