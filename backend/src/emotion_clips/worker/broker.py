"""Dramatiq broker on the Redis from docker-compose. Import this before defining actors."""

from __future__ import annotations

import dramatiq
from dramatiq.brokers.redis import RedisBroker

from ..core.logging import setup_logging
from ..core.settings import get_settings

settings = get_settings()
setup_logging(0, settings.log_dir, settings.log_json, level=settings.log_level)
broker = RedisBroker(url=settings.redis_url)  # type: ignore[no-untyped-call]
dramatiq.set_broker(broker)
