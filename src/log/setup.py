"""Process-wide loguru setup for the KG60 controller."""

import sys
from pathlib import Path


LOG_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level:<8} | "
    "{extra[component]:<12} | {name}:{function}:{line} | {message}"
)


def setup_logger(logger, *, log_file="logs/kg60_controller.log", level="DEBUG"):
    """Configure console + rotating file sinks with a default component tag."""

    logger.remove()
    logger.configure(extra={"component": "app"})

    logger.add(
        sys.stderr,
        level=level,
        format=LOG_FORMAT,
        enqueue=True,
        backtrace=True,
        diagnose=False,
    )

    file_path = Path(log_file)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    logger.add(
        str(file_path),
        level=level,
        format=LOG_FORMAT,
        rotation="1 MB",
        retention=10,
        enqueue=True,
        backtrace=True,
        diagnose=False,
        encoding="utf-8",
    )

    logger.debug(
        "Logger configured: level={} file={}",
        level,
        file_path.resolve(),
    )
    return logger.bind(component="app")


def bind_component(logger, component):
    bind = getattr(logger, "bind", None)
    if callable(bind):
        return bind(component=component)
    return logger
