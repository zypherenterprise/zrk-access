"""Background disk-I/O worker — keeps inference/capture off the filesystem."""
from __future__ import annotations

import queue
import threading
from typing import Callable


class AsyncIOWorker:
    def __init__(self, name: str = "AsyncIO", maxsize: int = 256) -> None:
        self._name = name
        self._q: queue.Queue[tuple[Callable, tuple, dict] | None] = queue.Queue(maxsize=maxsize)
        self._thread = threading.Thread(target=self._run, name=name, daemon=True)
        self._thread.start()

    def submit(self, fn: Callable, *args, **kwargs) -> bool:
        try:
            self._q.put_nowait((fn, args, kwargs))
            return True
        except queue.Full:
            print(f"[{self._name}] Queue full — dropping I/O task.")
            return False

    def _run(self) -> None:
        while True:
            item = self._q.get()
            if item is None:
                break
            fn, args, kwargs = item
            try:
                fn(*args, **kwargs)
            except Exception as exc:
                print(f"[{self._name}] Task failed: {exc}")
            finally:
                self._q.task_done()


disk_io = AsyncIOWorker(name="DiskIO")
