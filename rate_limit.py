"""Token Bucket Rate Limiter"""
import threading
import time


class RateLimiter:
    def __init__(self, rate=10, per=1.0):
        """Create a token-bucket rate limiter starting full, refilling at rate tokens per per seconds, guarded by a lock."""
        self.rate = rate
        self.per = per
        self.tokens = float(rate)
        self.last_update = time.time()
        self.lock = threading.Lock()
    
    def allow(self):
        """Try to take one token from the bucket (refilled by elapsed time, capped at the rate); return True if a token was available."""
        with self.lock:
            now = time.time()
            elapsed = now - self.last_update
            self.tokens = min(self.rate, self.tokens + elapsed * (self.rate / self.per))
            self.last_update = now
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False
    
    def wait(self):
        """Block, polling every 10 ms, until a token is available."""
        while not self.allow():
            time.sleep(0.01)