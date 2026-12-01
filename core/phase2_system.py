"""
SL-LLM Phase 2: Parallel Execution, Web Access, Enhanced Hallucination Prevention
- Async task queue for parallel operations
- Offline-first web access with local cache
- Enhanced hallucination prevention with citations
"""

import hashlib
import json
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# ============================================================
# PARALLEL TASK EXECUTION
# ============================================================

@dataclass
class TaskResult:
    task_id: str
    status: str  # pending, running, completed, failed, cancelled
    result: Any = None
    error: str | None = None
    started_at: str | None = None
    completed_at: str | None = None
    duration: float = 0.0


class ParallelTaskExecutor:
    """Execute multiple tasks concurrently with thread pool"""
    
    def __init__(self, max_workers: int = 4):
        """Create a parallel task executor backed by a thread pool of max_workers threads, with empty task and result maps."""
        self.max_workers = max_workers
        self.executor = ThreadPoolExecutor(max_workers=max_workers)
        self.task_queue: dict[str, TaskResult] = {}
        self.results: dict[str, TaskResult] = {}
        self._lock = threading.Lock()
    
    def submit(self, task_id: str, fn: Callable, *args, **kwargs) -> str:
        """Submit a task for parallel execution"""
        with self._lock:
            task = TaskResult(
                task_id=task_id,
                status="pending",
                started_at=datetime.now(UTC).isoformat(),
            )
            self.task_queue[task_id] = task
        
        future = self.executor.submit(self._run_task, task_id, fn, *args, **kwargs)
        future.add_done_callback(lambda f: self._on_complete(task_id, f))
        
        return task_id
    
    def submit_batch(self, tasks: list[dict]) -> list[str]:
        """Submit multiple tasks at once"""
        task_ids = []
        for task in tasks:
            task_id = task.get("id", str(uuid.uuid4())[:8])
            fn = task["fn"]
            args = task.get("args", ())
            kwargs = task.get("kwargs", {})
            self.submit(task_id, fn, *args, **kwargs)
            task_ids.append(task_id)
        return task_ids
    
    def wait_for(self, task_id: str, timeout: float | None = None) -> TaskResult:
        """Wait for a specific task to complete"""
        start = time.time()
        while True:
            with self._lock:
                task = self.results.get(task_id) or self.task_queue.get(task_id)
            if task and task.status in ["completed", "failed", "cancelled"]:
                return task
            if timeout and (time.time() - start) > timeout:
                return TaskResult(task_id=task_id, status="timeout", error="Timeout")
            time.sleep(0.1)
    
    def wait_for_all(self, task_ids: list[str], timeout: float | None = None) -> dict[str, TaskResult]:
        """Wait for all tasks to complete"""
        results = {}
        start = time.time()
        while True:
            all_done = True
            for tid in task_ids:
                with self._lock:
                    task = self.results.get(tid)
                if task and task.status in ["completed", "failed", "cancelled"]:
                    results[tid] = task
                else:
                    all_done = False
            
            if all_done:
                return results
            
            if timeout and (time.time() - start) > timeout:
                for tid in task_ids:
                    if tid not in results:
                        results[tid] = TaskResult(task_id=tid, status="timeout", error="Timeout")
                return results
            
            time.sleep(0.1)
    
    def get_status(self, task_id: str) -> TaskResult | None:
        """Get status of a task"""
        with self._lock:
            return self.results.get(task_id) or self.task_queue.get(task_id)
    
    def get_all_status(self) -> dict:
        """Get status of all tasks"""
        with self._lock:
            all_tasks = {**self.task_queue, **self.results}
        
        status_counts: dict = defaultdict(int)
        for task in all_tasks.values():
            status_counts[task.status] += 1
        
        return {
            "total_tasks": len(all_tasks),
            "status_counts": dict(status_counts),
            "max_workers": self.max_workers,
        }
    
    def cancel(self, task_id: str) -> bool:
        """Cancel a pending task"""
        with self._lock:
            task = self.task_queue.get(task_id)
            if task and task.status == "pending":
                task.status = "cancelled"
                self.results[task_id] = task
                return True
        return False
    
    def shutdown(self, wait: bool = True):
        """Shutdown the executor"""
        self.executor.shutdown(wait=wait)
    
    def _run_task(self, task_id: str, fn: Callable, *args, **kwargs):
        """Run a task and capture result"""
        with self._lock:
            self.task_queue[task_id].status = "running"
        
        return fn(*args, **kwargs)
    
    def _on_complete(self, task_id: str, future):
        """Handle task completion"""
        try:
            result = future.result()
            with self._lock:
                task = self.task_queue[task_id]
                task.status = "completed"
                task.result = result
                task.completed_at = datetime.now(UTC).isoformat()
                if task.started_at:
                    task.duration = (datetime.fromisoformat(task.completed_at) - datetime.fromisoformat(task.started_at)).total_seconds()
                self.results[task_id] = task
        except Exception as e:  # noqa: BLE001
            with self._lock:
                task = self.task_queue[task_id]
                task.status = "failed"
                task.error = str(e)
                task.completed_at = datetime.now(UTC).isoformat()
                self.results[task_id] = task


# ============================================================
# OFFLINE-FIRST WEB ACCESS
# ============================================================

class WebCache:
    """Local cache for web content - offline-first"""
    
    def __init__(self, cache_dir: str = "D:/sl/projects/sllm/memory/web_cache"):
        """Create a web cache in cache_dir (created if needed) and load its on-disk index of cached pages."""
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.index_file = self.cache_dir / "cache_index.json"
        self.index: dict[str, dict] = {}
        self._load_index()
    
    def _load_index(self):
        """Load the cache index JSON from disk, falling back to an empty index if it is missing or unreadable."""
        if self.index_file.exists():
            try:
                with open(self.index_file, "r") as f:
                    self.index = json.load(f)
            except Exception:  # noqa: BLE001
                self.index = {}
    
    def _save_index(self):
        """Write the cache index to disk as JSON."""
        with open(self.index_file, "w") as f:
            json.dump(self.index, f, indent=2)
    
    def _url_hash(self, url: str) -> str:
        """Return a short 12-character MD5 hash of a URL, used as its cache key."""
        return hashlib.md5(url.encode()).hexdigest()[:12]
    
    def get(self, url: str, max_age_hours: float = 24.0) -> dict | None:
        """Get cached content if available and not expired"""
        cache_key = self._url_hash(url)
        entry = self.index.get(cache_key)
        
        if not entry:
            return None
        
        cached_at = datetime.fromisoformat(entry["cached_at"])
        age = (datetime.now(UTC) - cached_at).total_seconds() / 3600
        
        if age > max_age_hours:
            return None
        
        cache_file = self.cache_dir / f"{cache_key}.json"
        if cache_file.exists():
            with open(cache_file, "r") as f:
                return json.load(f)
        
        return None
    
    def put(self, url: str, content: dict, metadata: dict | None = None):
        """Cache web content"""
        cache_key = self._url_hash(url)
        cache_file = self.cache_dir / f"{cache_key}.json"
        
        cache_entry = {
            "url": url,
            "content": content,
            "metadata": metadata or {},
            "cached_at": datetime.now(UTC).isoformat(),
        }
        
        with open(cache_file, "w") as f:
            json.dump(cache_entry, f, indent=2)
        
        self.index[cache_key] = {
            "url": url,
            "cached_at": cache_entry["cached_at"],
            "size": len(json.dumps(content)),
        }
        self._save_index()
    
    def clear_expired(self, max_age_hours: float = 24.0):
        """Remove expired cache entries"""
        expired = []
        for key, entry in self.index.items():
            cached_at = datetime.fromisoformat(entry["cached_at"])
            age = (datetime.now(UTC) - cached_at).total_seconds() / 3600
            if age > max_age_hours:
                expired.append(key)
        
        for key in expired:
            cache_file = self.cache_dir / f"{key}.json"
            if cache_file.exists():
                cache_file.unlink()
            del self.index[key]
        
        if expired:
            self._save_index()
        
        return len(expired)
    
    def get_stats(self) -> dict:
        """Return web-cache statistics: entry count, total cached size in KB, and the cache directory."""
        total_size = sum(e.get("size", 0) for e in self.index.values())
        return {
            "entries": len(self.index),
            "total_size_kb": total_size / 1024,
            "cache_dir": str(self.cache_dir),
        }


class OfflineFirstWebAccess:
    """Web access that prefers local cache, falls back to live fetch"""
    
    def __init__(self, cache: WebCache | None = None, fetch_fn: Callable | None = None):
        """Create offline-first web access over the given cache and optional external fetch function; starts in offline mode with an empty request log."""
        self.cache = cache or WebCache()
        self.fetch_fn = fetch_fn  # External fetch function (set when online)
        self.offline_mode = True  # Default to offline
        self.request_log: list[dict] = []
    
    def set_online(self, fetch_fn: Callable):
        """Enable online mode with fetch function"""
        self.fetch_fn = fetch_fn
        self.offline_mode = False
    
    def set_offline(self):
        """Force offline mode"""
        self.offline_mode = True
    
    def fetch(self, url: str, max_age_hours: float = 24.0, force_refresh: bool = False) -> dict:
        """Fetch content: cache first, then live if online"""
        # Check cache first
        if not force_refresh:
            cached = self.cache.get(url, max_age_hours)
            if cached:
                self.request_log.append({
                    "url": url,
                    "source": "cache",
                    "timestamp": datetime.now(UTC).isoformat(),
                })
                return {"source": "cache", "content": cached.get("content"), "cached_at": cached.get("cached_at")}
        
        # Try live fetch if online
        if not self.offline_mode and self.fetch_fn:
            try:
                content = self.fetch_fn(url)
                self.cache.put(url, content)
                self.request_log.append({
                    "url": url,
                    "source": "live",
                    "timestamp": datetime.now(UTC).isoformat(),
                })
                return {"source": "live", "content": content}
            except Exception as e:  # noqa: BLE001
                return {"source": "error", "error": str(e)}
        
        # Offline with no cache
        self.request_log.append({
            "url": url,
            "source": "offline_no_cache",
            "timestamp": datetime.now(UTC).isoformat(),
        })
        return {"source": "offline", "error": "No cached content available and offline mode active"}
    
    def get_status(self) -> dict:
        """Return web-access status: offline flag, cache statistics, request count, and the five most recent requests."""
        return {
            "offline_mode": self.offline_mode,
            "cache": self.cache.get_stats(),
            "request_count": len(self.request_log),
            "recent_requests": self.request_log[-5:],
        }


# ============================================================
# ENHANCED HALLUCINATION PREVENTION
# ============================================================

class CitationTracker:
    """Track citations for all claims in output"""
    
    def __init__(self):
        """Create a citation tracker with no citations and no uncited claims."""
        self.citations: list[dict] = []
        self.uncited_claims: list[str] = []
    
    def add_citation(self, claim: str, source: str, confidence: float):
        """Add a citation for a claim"""
        self.citations.append({
            "claim": claim,
            "source": source,
            "confidence": confidence,
            "timestamp": datetime.now(UTC).isoformat(),
        })
    
    def add_uncited_claim(self, claim: str):
        """Track a claim without citation"""
        self.uncited_claims.append(claim)
    
    def get_citation_rate(self) -> float:
        """Get ratio of cited claims to total claims"""
        total = len(self.citations) + len(self.uncited_claims)
        if total == 0:
            return 1.0
        return len(self.citations) / total
    
    def get_status(self) -> dict:
        """Return citation status: totals for citations and uncited claims, the citation rate, and the five most recent citations."""
        return {
            "total_citations": len(self.citations),
            "uncited_claims": len(self.uncited_claims),
            "citation_rate": self.get_citation_rate(),
            "recent_citations": self.citations[-5:],
        }


class EnhancedHallucinationPrevention:
    """Enhanced hallucination prevention with citations and external validation"""
    
    def __init__(self, citation_tracker: CitationTracker | None = None):
        """Create the hallucination-prevention component over the given citation tracker (or a new one), with an empty validation log."""
        self.citation_tracker = citation_tracker or CitationTracker()
        self.validation_log: list[dict] = []
    
    def validate_with_citations(self, output: str, knowledge: list[dict]) -> dict:
        """Validate output and add citations where possible"""
        sentences = output.split(". ")
        validated_sentences = []
        
        for sentence in sentences:
            if len(sentence.strip()) < 10:
                validated_sentences.append(sentence)
                continue
            
            # Try to find supporting knowledge
            cited = False
            for ins in knowledge:
                content = ins.get("insight", ins.get("content", ""))
                if self._sentence_supported(sentence, content):
                    self.citation_tracker.add_citation(
                        claim=sentence,
                        source=ins.get("category", "knowledge_graph"),
                        confidence=0.8,
                    )
                    validated_sentences.append(f"{sentence} [source: {ins.get('category', 'kg')}]")
                    cited = True
                    break
            
            if not cited:
                self.citation_tracker.add_uncited_claim(sentence)
                validated_sentences.append(sentence)
        
        result = {
            "validated_output": ". ".join(validated_sentences),
            "citation_rate": self.citation_tracker.get_citation_rate(),
            "uncited_claims": len(self.citation_tracker.uncited_claims),
            "total_claims": len(self.citation_tracker.citations) + len(self.citation_tracker.uncited_claims),
        }
        
        self.validation_log.append({
            "timestamp": datetime.now(UTC).isoformat(),
            "citation_rate": result["citation_rate"],
            "uncited_claims": result["uncited_claims"],
        })
        
        return result
    
    def _sentence_supported(self, sentence: str, knowledge_content: str) -> bool:
        """Check if a sentence is supported by knowledge content"""
        sentence_words = set(sentence.lower().split())
        knowledge_words = set(knowledge_content.lower().split())
        
        overlap = len(sentence_words & knowledge_words)
        if overlap >= 3:
            return True
        
        # Check for key term overlap
        key_terms = [w for w in sentence_words if len(w) > 4]
        if key_terms:
            matching = sum(1 for t in key_terms if t in knowledge_words)
            if matching >= 2:
                return True
        
        return False
    
    def get_status(self) -> dict:
        """Return hallucination-prevention status: citation-tracker status, validation-log count, and the five most recent validations."""
        return {
            "citation_tracker": self.citation_tracker.get_status(),
            "validation_log_count": len(self.validation_log),
            "recent_validations": self.validation_log[-5:],
        }


# ============================================================
# MAIN PHASE 2 SYSTEM
# ============================================================

class Phase2System:
    """Unified Phase 2: Parallel Execution + Web Access + Enhanced Hallucination Prevention"""
    
    def __init__(self, max_workers: int = 4):
        """Assemble the Phase 2 system: parallel task executor, offline-first web access, and hallucination prevention."""
        self.executor = ParallelTaskExecutor(max_workers=max_workers)
        self.web_access = OfflineFirstWebAccess()
        self.hallucination_prevention = EnhancedHallucinationPrevention()
    
    def execute_parallel(self, tasks: list[dict]) -> dict[str, TaskResult]:
        """Execute multiple tasks in parallel"""
        task_ids = self.executor.submit_batch(tasks)
        return self.executor.wait_for_all(task_ids)
    
    def fetch_with_cache(self, url: str, force_refresh: bool = False) -> dict:
        """Fetch content with offline-first caching"""
        return self.web_access.fetch(url, force_refresh=force_refresh)
    
    def validate_with_citations(self, output: str, knowledge: list[dict]) -> dict:
        """Validate output with citation tracking"""
        return self.hallucination_prevention.validate_with_citations(output, knowledge)
    
    def get_status(self) -> dict:
        """Return the combined Phase 2 status from the executor, web access, and hallucination-prevention components."""
        return {
            "parallel_executor": self.executor.get_all_status(),
            "web_access": self.web_access.get_status(),
            "hallucination_prevention": self.hallucination_prevention.get_status(),
        }
    
    def shutdown(self):
        """Shut down the Phase 2 system by shutting down its thread-pool executor."""
        self.executor.shutdown()


# Singleton
_phase2 = None

def get_phase2_system() -> Phase2System:
    """Return the module-level Phase 2 system singleton, creating it on first use."""
    global _phase2
    if _phase2 is None:
        _phase2 = Phase2System()
    return _phase2
