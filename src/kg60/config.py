"""Load KG60 settings from kg60_controller.yaml."""

from dataclasses import dataclass
from pathlib import Path

import yaml

from .constants import (
    DEFAULT_COMMAND_RETRIES,
    DEFAULT_COMMAND_RETRY_DELAY_S,
    DEFAULT_INPUT_ACTIVE_LOW,
    DEFAULT_LIVE_YAML_NAME,
    DEFAULT_PORT,
    DEFAULT_TIMEOUT_S,
    DEFAULT_UNIT_ID,
    LIVE_YAML_POLL_S,
    RECONNECT_MAX_TRIES,
)


@dataclass(frozen=True)
class KG60Settings:
    ip: str
    port: int = DEFAULT_PORT
    unit_id: int = DEFAULT_UNIT_ID
    timeout: float = DEFAULT_TIMEOUT_S
    max_retries: int = DEFAULT_COMMAND_RETRIES
    retry_delay: float = DEFAULT_COMMAND_RETRY_DELAY_S
    input_active_low: bool = DEFAULT_INPUT_ACTIVE_LOW
    reconnect_max_tries: int = RECONNECT_MAX_TRIES
    live_yaml_path: str = DEFAULT_LIVE_YAML_NAME
    live_yaml_poll_s: float = LIVE_YAML_POLL_S
    config_dir: Path = Path(".")


def load_settings(config_path, logger) -> KG60Settings:
    path = Path(config_path)
    logger.debug("Loading KG60 config from {}", path.resolve())

    if not path.is_file():
        logger.error("KG60 config file not found: {}", path)
        raise FileNotFoundError(f"KG60 config file not found: {path}")

    with path.open("r", encoding="utf-8") as handle:
        raw = yaml.safe_load(handle) or {}

    if not isinstance(raw, dict):
        logger.error("KG60 config is not a mapping: {}", path)
        raise ValueError(f"KG60 config is not a mapping: {path}")

    settings = raw.get("kg60", raw)
    if "ip" not in settings:
        logger.error("KG60 config missing required key 'ip': {}", path)
        raise KeyError("kg60.ip is required")

    loaded = KG60Settings(
        ip=str(settings["ip"]),
        port=int(settings.get("port", DEFAULT_PORT)),
        unit_id=int(settings.get("unit_id", DEFAULT_UNIT_ID)),
        timeout=float(settings.get("timeout", DEFAULT_TIMEOUT_S)),
        max_retries=int(settings.get("max_retries", DEFAULT_COMMAND_RETRIES)),
        retry_delay=float(settings.get("retry_delay", DEFAULT_COMMAND_RETRY_DELAY_S)),
        input_active_low=bool(
            settings.get("input_active_low", DEFAULT_INPUT_ACTIVE_LOW)
        ),
        reconnect_max_tries=int(
            settings.get("reconnect_max_tries", RECONNECT_MAX_TRIES)
        ),
        live_yaml_path=str(
            settings.get("live_yaml_path", DEFAULT_LIVE_YAML_NAME)
        ),
        live_yaml_poll_s=float(
            settings.get("live_yaml_poll_s", LIVE_YAML_POLL_S)
        ),
        config_dir=path.parent,
    )

    logger.debug(
        "KG60 config loaded: ip={} port={} unit_id={} timeout={}s "
        "command_retries={} command_retry_delay={}s input_active_low={} "
        "reconnect_max_tries={} live_yaml_path={} live_yaml_poll_s={}",
        loaded.ip,
        loaded.port,
        loaded.unit_id,
        loaded.timeout,
        loaded.max_retries,
        loaded.retry_delay,
        loaded.input_active_low,
        loaded.reconnect_max_tries,
        loaded.live_yaml_path,
        loaded.live_yaml_poll_s,
    )
    return loaded


def resolve_live_yaml_path(settings: KG60Settings) -> Path:
    path = Path(settings.live_yaml_path)
    if not path.is_absolute():
        path = settings.config_dir / path
    return path
