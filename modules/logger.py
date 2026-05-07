"""
structlog 설정. get_logger()를 각 모듈에서 import해서 사용.
콘솔: 컬러 key=value 형식
파일: JSON Lines (logfmt) — grep/jq로 분석 가능
"""
import logging
import sys
from pathlib import Path

import structlog
from structlog.stdlib import add_log_level

from config import LOG_DIR

_LOG_FILE = LOG_DIR / "pipeline.log"
_configured = False


def configure_logging(verbose: bool = False) -> None:
    global _configured
    if _configured:
        return

    level = logging.DEBUG if verbose else logging.INFO

    # stdlib 핸들러
    file_handler = logging.FileHandler(_LOG_FILE, encoding="utf-8")
    file_handler.setLevel(level)

    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setLevel(level)

    logging.basicConfig(
        level=level,
        format="%(message)s",
        handlers=[file_handler, stream_handler],
    )

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            add_log_level,
            structlog.stdlib.PositionalArgumentsFormatter(),
            structlog.processors.TimeStamper(fmt="%Y-%m-%d %H:%M:%S", utc=False),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.dev.ConsoleRenderer(colors=True),   # 콘솔: 컬러
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
    )

    _configured = True


def get_logger(name: str = __name__):
    configure_logging()
    return structlog.get_logger(name)
