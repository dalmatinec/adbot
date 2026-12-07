"""Настройки из .env (или из переменных окружения)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from zoneinfo import ZoneInfo


def load_dotenv(path: str = ".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


@dataclass(frozen=True)
class Config:
    bot_token: str
    owner_ids: frozenset[int]
    db_path: str
    tz: ZoneInfo
    proxy: str | None

    @classmethod
    def from_env(cls) -> "Config":
        load_dotenv()
        token = os.environ.get("BOT_TOKEN", "").strip()
        if not token:
            raise SystemExit("В .env нет BOT_TOKEN")
        owners = frozenset(int(x) for x in os.environ.get("OWNER_IDS", "").replace(" ", "").split(",") if x)
        if not owners:
            raise SystemExit("В .env нет OWNER_IDS (ваш Telegram ID, несколько через запятую)")
        data_dir = os.environ.get("DATA_DIR", "data")
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        return cls(
            bot_token=token,
            owner_ids=owners,
            db_path=os.path.join(data_dir, "ads.db"),   # не adbot.db: со старой версией базы не путается
            tz=ZoneInfo(os.environ.get("TZ_NAME", "Asia/Almaty")),
            proxy=os.environ.get("PROXY") or None,
        )
