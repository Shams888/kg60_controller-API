"""Background thread that writes a read-only live YAML view of KG60 I/O."""

import threading

import yaml

from ..log import bind_component
from .snapshot import capture_snapshot, io_view


class LiveYamlMonitor:
    """Poll inputs/outputs and atomically rewrite a local YAML file."""

    def __init__(self, inputs, outputs, connection, settings, path, logger):
        self._inputs = inputs
        self._outputs = outputs
        self._connection = connection
        self._settings = settings
        self._path = path
        self.logger = bind_component(logger, "monitor")
        self._poll_s = settings.live_yaml_poll_s
        self._stop = threading.Event()
        self._thread = None
        self._last_view = None
        self.logger.debug(
            "LiveYamlMonitor created path={} poll={}s",
            self._path,
            self._poll_s,
        )

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            self.logger.debug("Live YAML monitor already running")
            return

        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="kg60-live-yaml",
            daemon=True,
        )
        self._thread.start()
        self.logger.info(
            "Live YAML monitor started (read-only, poll={}s, file={})",
            self._poll_s,
            self._path,
        )

    def stop(self) -> None:
        self.logger.debug("Stopping live YAML monitor")
        self._stop.set()
        thread = self._thread
        if thread is None:
            return

        timeout = self._settings.timeout + self._poll_s + 1.0
        thread.join(timeout=timeout)
        if thread.is_alive():
            self.logger.warning("Live YAML monitor did not stop within {:.1f}s", timeout)
        else:
            self.logger.info("Live YAML monitor stopped")
        self._thread = None

    def _run(self) -> None:
        self.logger.debug("Live YAML monitor loop entered")
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception:
                self.logger.exception("Live YAML poll failed")
            if self._stop.wait(self._poll_s):
                break
        self.logger.debug("Live YAML monitor loop exiting")

    def _poll_once(self) -> None:
        snapshot = capture_snapshot(
            self._inputs,
            self._outputs,
            self._connection,
            self._settings,
            self.logger,
        )
        view = io_view(snapshot)
        if view != self._last_view:
            self.logger.debug(
                "I/O view changed: connected={} read_ok={} inputs={} outputs={}",
                snapshot["connected"],
                snapshot["read_ok"],
                snapshot["inputs"],
                snapshot["outputs"],
            )
            self._last_view = view
        self._write_atomic(snapshot)

    def _write_atomic(self, snapshot) -> None:
        tmp_path = self._path.with_name(self._path.name + ".tmp")
        text = yaml.safe_dump(
            snapshot,
            sort_keys=False,
            default_flow_style=False,
        )
        tmp_path.write_text(text, encoding="utf-8")
        tmp_path.replace(self._path)
