"""Size, age and count bounded file cache. Everything in it can be fetched again."""
import logging
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time

log = logging.getLogger('tapo.cache')


class Cache:
    STALE_WORK_SECONDS = 300

    def __init__(self, root, max_bytes, max_age=3600, sweep_every=60):
        self.root = Path(root)
        self.max_bytes = max_bytes
        self.max_age = max_age
        self.lock = threading.Lock()
        self.evicted = 0
        # Nothing survives a restart, so partial files cannot accumulate.
        shutil.rmtree(self.root, ignore_errors=True)
        self.root.mkdir(parents=True, mode=0o700)
        self._stop = threading.Event()
        if sweep_every:
            threading.Thread(target=self._sweeper, args=(sweep_every,), name='cache-gc', daemon=True).start()

    def open(self, name):
        """Open file, or None. An open file stays readable if GC then removes it."""
        path = self.root/name
        try:
            handle = path.open('rb')
            os.utime(path)
            return handle
        except FileNotFoundError:
            return None

    def work(self):
        """Temporary directory, removed on exit even when the job fails."""
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        return tempfile.TemporaryDirectory(prefix='work-', dir=self.root, ignore_cleanup_errors=True)

    def put(self, source, name):
        """Make room first, then move a finished file in and return it opened."""
        size = Path(source).stat().st_size
        if not 0 < size <= self.max_bytes:
            raise ValueError(f'{name}: {size} bytes does not fit the cache')
        with self.lock:
            self._collect(self.max_bytes-size)
            handle = open(source, 'rb')
            try:
                os.replace(source, self.root/name)
            except BaseException:
                handle.close()
                raise
        return handle

    def sweep(self):
        with self.lock:
            self._collect(self.max_bytes)

    def _collect(self, allowed):
        now = time.time()
        files = []
        for entry in os.scandir(self.root):
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if entry.is_dir(follow_symlinks=False):
                if now-info.st_mtime > self.STALE_WORK_SECONDS:
                    shutil.rmtree(entry.path, ignore_errors=True)
            else:
                files.append((info.st_mtime, info.st_size, entry.path))
        total = sum(size for _, size, _ in files)
        for used, size, path in sorted(files):
            if total <= allowed and now-used <= self.max_age:
                break
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
            total -= size
            self.evicted += 1

    def stats(self):
        sizes = []
        for entry in os.scandir(self.root):
            try:
                if entry.is_file(follow_symlinks=False):
                    sizes.append(entry.stat().st_size)
            except FileNotFoundError:
                pass
        return dict(files=len(sizes), bytes=sum(sizes), limit=self.max_bytes, evicted=self.evicted)

    def _sweeper(self, every):
        while not self._stop.wait(every):
            try:
                self.sweep()
            except Exception:
                log.exception('cache sweep failed')

    def close(self):
        self._stop.set()
