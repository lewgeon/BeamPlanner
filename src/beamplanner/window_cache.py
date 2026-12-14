"""Short-lived cache for reconstructed catalog windows."""

from .catalog import CATALOG_WINDOW_RULE
from .utils import json_dumps, json_loads, sha256_text

WINDOW_CACHE_TTL = 300


class RedisWindowCache:
    def __init__(self, url):
        try:
            from redis import Redis
            from redis.exceptions import RedisError
        except ImportError:
            raise RuntimeError("Redis 缓存需要安装 requirements.txt 中的 redis") from None
        self._redis = Redis.from_url(url, socket_connect_timeout=0.35, socket_timeout=0.35)
        self._error = RedisError

    def get_windows(self, catalog, profile, target, day, build):
        version = sha256_text(json_dumps([
            CATALOG_WINDOW_RULE, catalog["workspace_id"], catalog["id"], profile, target, day.isoformat(),
        ]))
        key = f"beamplanner:catalog-windows:v1:{version}"
        try:
            payload = self._redis.get(key)
        except self._error:
            return build()
        windows = json_loads(payload, None)
        if isinstance(windows, list) and all(isinstance(window, dict) for window in windows):
            return windows
        windows = build()
        try:
            self._redis.set(key, json_dumps(windows), ex=WINDOW_CACHE_TTL)
        except self._error:
            pass
        return windows

    def close(self):
        self._redis.close()
