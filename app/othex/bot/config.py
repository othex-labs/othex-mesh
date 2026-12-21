"""Othex bot settings (persisted as one JSON blob, see store.py).

The bot ships switched OFF: ``enabled`` defaults to False and nothing is
transmitted until an operator turns the master switch on.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from app.othex.bot import registry

# OpenCode Go speaks the OpenAI chat-completions dialect at this base URL.
# The URL is deliberately NOT editable from the UI (only via env) so a UI user
# cannot point the bearer key at another host.
DEFAULT_LLM_BASE_URL = "https://opencode.ai/inference/go/openai/v1"
DEFAULT_LLM_MODEL = "opencode-go/deepseek-v4.1-flash"
KEY_FILE_ENV = "MESHCORE_OTHEX_BOT_KEY_FILE"
LLM_URL_ENV = "MESHCORE_OTHEX_BOT_LLM_URL"

# Every command comes from the registry (app/othex/bot/builtin.py).
COMMANDS = registry.names()

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_HEX = re.compile(r"^[0-9a-fA-F]*$")

logger = logging.getLogger(__name__)

# Admins must be a full public key (matched exactly); allow and ban entries may
# be a key prefix, but long enough not to match unrelated contacts by accident.
FULL_KEY_HEX = 64
MIN_PREFIX_HEX = 12


def _clean_list(values: list[str], *, hex_only: bool = False) -> list[str]:
    out: list[str] = []
    for raw in values:
        value = str(raw).strip()
        if not value:
            continue
        if hex_only:
            value = value.lower()
            if not _HEX.match(value):
                raise ValueError(f"not a hex public key or prefix: {raw!r}")
        if value not in out:
            out.append(value)
    return out


def _key_problem(value: str, field: str) -> str | None:
    """Why ``value`` is not a valid (already cleaned) entry for ``field``, or None."""
    if not _HEX.match(value):
        return "not a hex public key or prefix"
    if field == "admins":
        if len(value) != FULL_KEY_HEX:
            return f"admin must be a full {FULL_KEY_HEX}-character public key"
    elif len(value) < MIN_PREFIX_HEX or len(value) > FULL_KEY_HEX:
        return (
            f"key must be {MIN_PREFIX_HEX} to {FULL_KEY_HEX} hex characters "
            "(a public key or its start)"
        )
    return None


def clean_stored(data: Any) -> Any:
    """Drop key entries an older saved blob allowed but the rules now refuse.

    Settings saved before the key-length rules could hold short admin, DM
    allow or ban entries. Rather than refuse the whole blob (and fall back to
    defaults), the bad entries are dropped with a warning.
    """
    if not isinstance(data, dict):
        return data
    out = dict(data)
    for field in ("admins", "dm_allow", "ban_keys"):
        values = out.get(field)
        if not isinstance(values, list):
            continue
        kept = []
        for raw in values:
            value = str(raw).strip().lower()
            if not value:
                continue
            problem = _key_problem(value, field)
            if problem:
                logger.warning(
                    "Othex bot: dropped saved %s entry %r: %s", field, value[:12], problem
                )
                continue
            kept.append(value)
        out[field] = kept
    return out


class ChannelRule(BaseModel):
    enabled: bool = False
    # Seconds between replies on this channel; None = use limits.per_channel_seconds.
    limit_seconds: int | None = Field(default=None, ge=0, le=86400)


class Limits(BaseModel):
    global_seconds: float = Field(default=10, ge=0, le=3600)
    per_user_seconds: float = Field(default=30, ge=0, le=86400)
    per_channel_seconds: float = Field(default=0, ge=0, le=86400)
    tx_spacing_seconds: float = Field(default=1.0, ge=0, le=60)
    tx_delay_ms: int = Field(default=250, ge=0, le=10000)
    cooldown_queue_seconds: float = Field(default=20, ge=0, le=60)
    llm_user_daily: int = Field(default=10, ge=0, le=100000)
    llm_global_daily: int = Field(default=100, ge=0, le=1000000)


class QuietHours(BaseModel):
    enabled: bool = False
    start: str = "22:00"
    end: str = "07:00"

    @field_validator("start", "end")
    @classmethod
    def _hhmm(cls, value: str) -> str:
        value = value.strip()
        if not _HHMM.match(value):
            raise ValueError("use 24-hour HH:MM")
        return value


class LlmSettings(BaseModel):
    # Free text: any model name the provider offers ("Test model" checks it).
    model: str = Field(default=DEFAULT_LLM_MODEL, min_length=1, max_length=120)
    # No key_file here: the key path is operator config only (MESHCORE_OTHEX_BOT_KEY_FILE),
    # so a UI user cannot pick a server file as the LLM credential. A key_file
    # left in an older saved blob is ignored (pydantic drops unknown fields).
    # Thinking is on, so the budget covers the reasoning; only the final answer
    # is held to the answer length below.
    max_tokens: int = Field(default=1000, ge=16, le=2000)
    # The longest ask answer, in characters. The prompt asks for it and a longer
    # answer is trimmed at a word (so it goes out as one radio message).
    answer_max_chars: int = Field(default=135, ge=40, le=400)
    timeout_seconds: float = Field(default=20, ge=2, le=60)
    # USD per 1M tokens. 0 by default: an OpenCode Go subscription is flat-rate.
    price_in_per_m: float = Field(default=0.0, ge=0, le=1000)
    price_out_per_m: float = Field(default=0.0, ge=0, le=1000)
    disable_thinking: bool = False
    # The operator's name in the prompt ("Your operator <name> says: ...").
    operator_name: str = Field(default="", max_length=31)

    @field_validator("model", mode="before")
    @classmethod
    def _model(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip() or DEFAULT_LLM_MODEL
        return value

    @field_validator("operator_name", mode="before")
    @classmethod
    def _operator(cls, value: object) -> object:
        if isinstance(value, str):
            return " ".join(value.split())
        return value


class PrivateChannel(BaseModel):
    name: str = Field(default="othex-bot", min_length=1, max_length=31)
    key_hex: str = ""  # 32 hex chars (16 bytes) once generated


class Onboarding(BaseModel):
    # A short intro sent in front of the command list for "help" (and, when
    # first_contact is on, once to a sender's first plain DM). Empty = the
    # plain list, as in 1.0.
    text: str = Field(default="", max_length=140)
    first_contact: bool = False

    @field_validator("text")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())


LABEL_MAX = 20
OLD_LABELS_MAX = 10


def _clean_label(value: str) -> str:
    """One line, 1-20 characters, no ":", not a command (or "!"/"/"/"@"/"(")
    in front: texts starting "<label>: " are this bot's replies and must never
    parse."""
    from app.othex.bot.commands import _ask_arg

    value = " ".join((value or "").split())
    if not value:
        raise ValueError("enter a name")
    if len(value) > LABEL_MAX:
        raise ValueError(f"at most {LABEL_MAX} characters")
    if ":" in value:
        raise ValueError('no ":" in the name')
    if value[0] in "!/@(":
        raise ValueError("start with a letter or digit")
    first = value.split(" ")[0].lower().rstrip(",.!?")
    word = registry.resolve(first)
    # Games always need a "!" first, so "Top Dog" is still a fine name.
    if (word is not None and not registry.REGISTRY[word].group) or _ask_arg(value) is not None:
        raise ValueError("cannot start with a command word")
    return value


class BotSettings(BaseModel):
    enabled: bool = False  # master switch; ships off
    # "Bot name": how ask names itself, and texts starting "<label>: " are
    # never commands. Earlier labels are kept (old_labels, set by the
    # server) so replies under them stay ignored.
    label: str = Field(default="Othex bot", max_length=LABEL_MAX)
    old_labels: list[str] = Field(default_factory=list)
    dm_enabled: bool = True
    dm_open: bool = False  # answer DMs from anyone (not just the allow-list)
    commands: dict[str, bool] = Field(default_factory=registry.defaults)
    channels: dict[str, ChannelRule] = Field(default_factory=dict)
    dm_allow: list[str] = Field(default_factory=list)
    name_allow_enabled: bool = False
    name_allow: list[str] = Field(default_factory=list)
    ban_keys: list[str] = Field(default_factory=list)
    ban_names: list[str] = Field(default_factory=list)
    admins: list[str] = Field(default_factory=list)
    limits: Limits = Field(default_factory=Limits)
    quiet: QuietHours = Field(default_factory=QuietHours)
    timezone: str = ""  # IANA name; empty = server local time
    llm: LlmSettings = Field(default_factory=LlmSettings)
    weather_units: Literal["imperial", "metric"] = "imperial"
    private_channel: PrivateChannel = Field(default_factory=PrivateChannel)
    max_age_seconds: int = Field(default=600, ge=0, le=86400)
    onboarding: Onboarding = Field(default_factory=Onboarding)
    # Set by an admin's !off (until 0 = until !on) or !mute N (epoch seconds).
    # Separate from the master switch: !on only lifts a pause.
    paused: bool = False
    paused_until: int = Field(default=0, ge=0)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        return _clean_label(value)

    @field_validator("old_labels", mode="before")
    @classmethod
    def _old_labels(cls, value: object) -> list[str]:
        out: list[str] = []
        for item in value if isinstance(value, list) else []:
            try:
                label = _clean_label(item) if isinstance(item, str) else ""
            except ValueError:
                continue  # an unusable saved entry is dropped
            if label and label.lower() not in (x.lower() for x in out):
                out.append(label)
        return out[-OLD_LABELS_MAX:]

    @field_validator("commands")
    @classmethod
    def _commands(cls, value: dict[str, bool]) -> dict[str, bool]:
        merged: dict[str, bool] = registry.defaults()
        for name, on in value.items():
            if name in merged:  # a known switch (a group member has none)
                merged[name] = bool(on)
        return merged

    @field_validator("channels")
    @classmethod
    def _channels(cls, value: dict[str, ChannelRule]) -> dict[str, ChannelRule]:
        out: dict[str, ChannelRule] = {}
        for key, rule in value.items():
            k = str(key).strip().upper()
            if len(k) != 32 or not _HEX.match(k):
                raise ValueError(f"channel key must be 32 hex chars: {key!r}")
            out[k] = rule
        return out

    @field_validator("dm_allow", "ban_keys", "admins")
    @classmethod
    def _keys(cls, value: list[str], info) -> list[str]:
        cleaned = _clean_list(value, hex_only=True)
        for entry in cleaned:
            problem = _key_problem(entry, info.field_name)
            if problem:
                raise ValueError(f"{problem}: {entry!r}")
        return cleaned

    @field_validator("name_allow", "ban_names")
    @classmethod
    def _names(cls, value: list[str]) -> list[str]:
        return _clean_list(value)

    @field_validator("timezone")
    @classmethod
    def _tz(cls, value: str) -> str:
        value = value.strip()
        if value:
            from zoneinfo import ZoneInfo

            try:
                ZoneInfo(value)
            except Exception as exc:  # noqa: BLE001
                raise ValueError(f"unknown time zone {value!r}") from exc
        return value


def llm_base_url() -> str:
    return (os.environ.get(LLM_URL_ENV) or DEFAULT_LLM_BASE_URL).rstrip("/")


def key_file_path() -> str:
    """The LLM key file path, from the server environment only (never from settings)."""
    return os.environ.get(KEY_FILE_ENV, "").strip()
