import hashlib
import json
import time
from collections.abc import Callable
from functools import wraps
from typing import Any


class Cache:
    def __init__(self, max_size: int = 1000, ttl: int = 300):
        """Create an in-memory cache holding at most max_size entries, each expiring ttl seconds after it is stored."""
        self.cache: dict = {}
        self.max_size = max_size
        self.ttl = ttl
    
    def _key(self, *args, **kwargs) -> str:
        """Build a stable cache key by MD5-hashing the JSON encoding of the call arguments."""
        key = json.dumps({"args": args, "kwargs": kwargs}, sort_keys=True)
        return hashlib.md5(key.encode()).hexdigest()
    
    def get(self, key: str) -> Any:
        """Return the cached value for key if present and younger than the TTL; expired entries are deleted and None is returned."""
        if key in self.cache:
            value, timestamp = self.cache[key]
            if time.time() - timestamp < self.ttl:
                return value
            del self.cache[key]
        return None
    
    def set(self, key: str, value: Any):
        """Store value under key with the current timestamp, first evicting the oldest entry when the cache is at max_size."""
        if len(self.cache) >= self.max_size:
            oldest = min(self.cache.items(), key=lambda x: x[1][1])
            del self.cache[oldest[0]]
        self.cache[key] = (value, time.time())
    
    def memoize(self, fn: Callable) -> Callable:
        """Return a decorator that caches the wrapped function's results in this cache, keyed by its arguments."""
        @wraps(fn)
        def wrapper(*args, **kwargs):
            key = self._key(*args, **kwargs)
            result = self.get(key)
            if result is None:
                result = fn(*args, **kwargs)
                self.set(key, result)
            return result
        return wrapper

cache = Cache()

# Usage: @cache.memoize
def expensive_function(x):
    """Demo workload used to show memoization: sleeps one second to simulate expensive work, then returns x doubled."""
    time.sleep(1)  # simulate work
    return x * 2