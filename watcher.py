"""
Folder watcher: watchdog으로 우체국 폴더 감시.
새 이미지 → Prefect process_image_flow 실행.
2초 debounce로 파일 쓰기 완료 후 처리.
"""
import threading
import time
from pathlib import Path

from watchdog.events import FileSystemEventHandler, FileCreatedEvent, FileMovedEvent
from watchdog.observers import Observer

from config import INPUT_DIR
from pipeline import process_image_flow, SUPPORTED_EXT
from modules.logger import get_logger

log = get_logger(__name__)

_DEBOUNCE_SECONDS = 2.0


class _ImageHandler(FileSystemEventHandler):
    def __init__(self):
        super().__init__()
        self._pending: dict[str, float] = {}
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def on_created(self, event: FileCreatedEvent):
        if not event.is_directory:
            self._schedule(event.src_path)

    def on_moved(self, event: FileMovedEvent):
        if not event.is_directory:
            self._schedule(event.dest_path)

    def _schedule(self, path: str):
        p = Path(path)
        if p.suffix.lower() not in SUPPORTED_EXT:
            return
        with self._lock:
            self._pending[path] = time.time() + _DEBOUNCE_SECONDS
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(_DEBOUNCE_SECONDS, self._flush)
            self._timer.daemon = True
            self._timer.start()

    def _flush(self):
        now = time.time()
        with self._lock:
            ready = [p for p, t in self._pending.items() if now >= t]
            for p in ready:
                del self._pending[p]

        for path in ready:
            try:
                result = process_image_flow(Path(path))
                log.info("watcher 처리 완료", file=Path(path).name, status=result.get("status"))
            except Exception as e:
                log.error("watcher 처리 오류", file=path, error=str(e))


def start_watcher(watch_dir: Path = INPUT_DIR) -> Observer:
    handler = _ImageHandler()
    observer = Observer()
    observer.schedule(handler, str(watch_dir), recursive=True)
    observer.start()
    log.info("폴더 감시 시작", dir=str(watch_dir))
    return observer
