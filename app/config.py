import logging
import logging.config
from collections import deque
from threading import Lock
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # Othex: kept name: every install sets its settings as MESHCORE_* (CONTRIBUTING.md, "Names that stay").
    # Othex: a wrong setting stops the app with an error in the log: never with the passwords in it.
    model_config = SettingsConfigDict(env_prefix="MESHCORE_", hide_input_in_errors=True)

    serial_port: str = ""  # Empty string triggers auto-detection
    serial_baudrate: int = 115200
    tcp_host: str = ""
    tcp_port: int = 5000
    ble_address: str = ""
    ble_pin: str = ""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Othex: kept name: existing installs keep their archive here (CONTRIBUTING.md, "Names that stay").
    database_path: str = "data/meshcore.db"
    disable_bots: bool = False
    enable_message_poll_fallback: bool = False
    force_channel_slot_reconfigure: bool = False
    clowntown_do_clock_wraparound: bool = Field(
        default=False,
        validation_alias="__CLOWNTOWN_DO_CLOCK_WRAPAROUND",
    )
    enable_local_private_key_export: bool = False
    load_with_autoevict: bool = False
    skip_post_connect_sync: bool = False
    radio_read_only: bool = False  # Othex: listen only, never transmit/configure
    # Othex: with writes on, keep the radio's own contacts, channels and clock;
    # the server never offloads, prunes, rewrites slots or adverts on its own.
    # Off by default so core behaviour is unchanged; the Othex env sets it.
    othex_protect_radio: bool = False
    othex_password_file: str = ""  # Othex: scrypt hash file; enables password login
    othex_ca_cert_path: str = ""  # Othex: CA certificate served at /othex/ca.crt
    basic_auth_username: str = ""
    basic_auth_password: str = ""
    vapid_subject: str = "mailto:noreply@meshcore.local"

    @model_validator(mode="after")
    def validate_transport_exclusivity(self) -> "Settings":
        transports_set = sum(
            [
                bool(self.serial_port),
                bool(self.tcp_host),
                bool(self.ble_address),
            ]
        )
        if transports_set > 1:
            raise ValueError(
                "Only one transport may be configured at a time. "
                "Set exactly one of MESHCORE_SERIAL_PORT, MESHCORE_TCP_HOST, or MESHCORE_BLE_ADDRESS."
            )
        if self.ble_address and not self.ble_pin:
            raise ValueError("MESHCORE_BLE_PIN is required when MESHCORE_BLE_ADDRESS is set.")
        if self.basic_auth_partially_configured:
            raise ValueError(
                "MESHCORE_BASIC_AUTH_USERNAME and MESHCORE_BASIC_AUTH_PASSWORD "
                "must be set together."
            )
        if ":" in self.basic_auth_username:  # Othex: a browser could never sign in with it
            raise ValueError("MESHCORE_BASIC_AUTH_USERNAME cannot contain a colon (:).")
        return self

    @property
    def connection_type(self) -> Literal["serial", "tcp", "ble"]:
        if self.tcp_host:
            return "tcp"
        if self.ble_address:
            return "ble"
        return "serial"

    @property
    def basic_auth_enabled(self) -> bool:
        return bool(self.basic_auth_username and self.basic_auth_password)

    @property
    def basic_auth_partially_configured(self) -> bool:
        any_credentials_set = bool(self.basic_auth_username or self.basic_auth_password)
        return any_credentials_set and not self.basic_auth_enabled


settings = Settings()


class _RingBufferLogHandler(logging.Handler):
    """Keep a bounded in-memory tail of formatted log lines."""

    def __init__(self, max_lines: int = 1000) -> None:
        super().__init__()
        self._buffer: deque[str] = deque(maxlen=max_lines)
        self._lock = Lock()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:
            self.handleError(record)
            return
        with self._lock:
            self._buffer.append(line)

    def get_lines(self, limit: int = 1000) -> list[str]:
        with self._lock:
            if limit <= 0:
                return []
            return list(self._buffer)[-limit:]

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()


_recent_log_handler = _RingBufferLogHandler(max_lines=1000)


def get_recent_log_lines(limit: int = 1000) -> list[str]:
    """Return recent formatted log lines from the in-memory ring buffer."""
    return _recent_log_handler.get_lines(limit)


def clear_recent_log_lines() -> None:
    """Clear the in-memory log ring buffer."""
    _recent_log_handler.clear()


class _RepeatSquelch(logging.Filter):
    """Suppress rapid-fire identical messages and emit a summary instead.

    Attached to the ``meshcore`` library logger to catch its repeated
    "Serial Connection started" lines that flood the log when another
    process holds the serial port.
    """

    def __init__(self, threshold: int = 3) -> None:
        super().__init__()
        self._last_msg: str | None = None
        self._repeat_count: int = 0
        self._threshold = threshold

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        if msg == self._last_msg:
            self._repeat_count += 1
            if self._repeat_count == self._threshold:
                record.msg = (
                    "%s (repeated %d times — possible serial port contention from another process)"
                )
                record.args = (msg, self._repeat_count)
                record.levelno = logging.WARNING
                record.levelname = "WARNING"
                return True
            # Suppress further repeats beyond the threshold
            return self._repeat_count < self._threshold
        else:
            self._last_msg = msg
            self._repeat_count = 1
            return True


def setup_logging() -> None:
    """Configure logging for the application.

    Othex: only the app's own loggers follow a DEBUG setting. At DEBUG libraries log what
    passes through them whole: the headers of a browser that connects (its sign-in), web
    requests with their tokens, the values of database writes.
    """
    level = logging.getLevelNamesMapping()[settings.log_level]
    others = logging.getLevelName(max(logging.INFO, level))
    own = settings.log_level if level < logging.INFO else "NOTSET"
    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "default": {
                    "format": "%(asctime)s - %(name)s - %(levelname)s - %(message)s",
                    "datefmt": "%Y-%m-%d %H:%M:%S",
                },
                "uvicorn_access": {
                    "()": "uvicorn.logging.AccessFormatter",
                    "fmt": '%(asctime)s - %(name)s - %(levelname)s - %(client_addr)s - "%(request_line)s" %(status_code)s',
                    "datefmt": "%Y-%m-%d %H:%M:%S",
                    "use_colors": None,
                },
            },
            "handlers": {
                "default": {
                    "class": "logging.StreamHandler",
                    "formatter": "default",
                },
                "uvicorn_access": {
                    "class": "logging.StreamHandler",
                    "formatter": "uvicorn_access",
                },
            },
            "root": {
                "level": others,
                "handlers": ["default"],
            },
            "loggers": {
                "app": {"level": own},
                "othex": {"level": own},
                "uvicorn": {
                    "level": others,
                    "handlers": ["default"],
                    "propagate": False,
                },
                "uvicorn.error": {
                    "level": others,
                    "handlers": ["default"],
                    "propagate": False,
                },
                "uvicorn.access": {
                    "level": others,
                    "handlers": ["uvicorn_access"],
                    "propagate": False,
                },
            },
        }
    )

    _recent_log_handler.setLevel(logging.DEBUG)
    _recent_log_handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    for logger_name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        target = logging.getLogger(logger_name)
        if _recent_log_handler not in target.handlers:
            target.addHandler(_recent_log_handler)

    # Squelch repeated messages from the meshcore library (e.g. rapid-fire
    # "Serial Connection started" when the port is contended).
    logging.getLogger("meshcore").addFilter(_RepeatSquelch())
