from datetime import date
import unittest
from unittest.mock import Mock

from tests.support import ROOT
from beamplanner.window_cache import RedisWindowCache, WINDOW_CACHE_TTL


class CacheError(Exception):
    pass


class WindowCacheTests(unittest.TestCase):
    def setUp(self):
        self.cache = object.__new__(RedisWindowCache)
        self.cache._redis = Mock()
        self.cache._error = CacheError
        self.catalog = {"workspace_id": "ws-demo", "id": "cat-1"}
        self.profile = {"identity": {"version": "v1"}}
        self.target = {"id": "tgt-1", "orbit_version": "orbit-1"}
        self.day = date(2027, 1, 1)
        self.build = Mock(return_value=[{"target_id": "tgt-1"}])

    def windows(self):
        return self.cache.get_windows(self.catalog, self.profile, self.target, self.day, self.build)

    def test_hit_reuses_windows_and_revisions_change_cache_key(self):
        self.cache._redis.get.return_value = None
        self.assertEqual(self.windows(), self.build.return_value)
        key, payload = self.cache._redis.set.call_args.args
        self.assertEqual(self.cache._redis.set.call_args.kwargs["ex"], WINDOW_CACHE_TTL)
        self.cache._redis.get.return_value = payload
        self.assertEqual(self.windows(), self.build.return_value)
        self.build.assert_called_once_with()
        for obj, field, value in (
            (self.catalog, "workspace_id", "ws-other"), (self.target, "orbit_version", "orbit-2"),
            (self.catalog, "id", "cat-2"), (self.profile, "identity", {"version": "v2"}),
        ):
            with self.subTest(field=field):
                old = obj[field]
                obj[field] = value
                self.windows()
                self.assertNotEqual(self.cache._redis.get.call_args.args[0], key)
                obj[field] = old

    def test_redis_failure_uses_reconstructed_windows(self):
        self.cache._redis.get.side_effect = CacheError
        self.assertEqual(self.windows(), self.build.return_value)
        self.cache._redis.set.assert_not_called()
        self.cache._redis.get.side_effect = None
        self.cache._redis.get.return_value = "invalid data"
        self.cache._redis.set.side_effect = CacheError
        self.assertEqual(self.windows(), self.build.return_value)
        self.assertEqual(self.build.call_count, 2)
