"""宿主管理员可修改的系统级模型和数据线路设置。"""
import re
from threading import Lock
from urllib.parse import urlsplit

from . import db, executor, music_provider, relay

TIKHUB_BASE = "https://api.tikhub.io"
SECRETS = {
    "llm_api_key": "model",
    "llm_vision_api_key": "vision",
    "asr_aliyun_api_key": "asr_aliyun",
    "relay_key": "tikhub",
    "dataxapi_api_key": "dataxapi",
    "okdata_api_key": "okdata",
    "wellbyte_api_key": "wellbyte",
}
CHOICES = {
    "executor_mode": ("auto", "codex", "llm", "local"),
    "asr_provider": ("auto", "aliyun"),
    "relay_base": (TIKHUB_BASE, ""),
    "relay_search_fallback": ("1", "0"),
    "relay_enabled": ("1", "0"),
    "dataxapi_enabled": ("1", "0"),
    "okdata_enabled": ("1", "0"),
    "wellbyte_enabled": ("1", "0"),
    "keyword_search_source": ("auto", "cdp", "tikhub", "dataxapi", "okdata"),
    "media_provider": ("dataxapi", "okdata"),
}
TEXT = ("llm_base_url", "llm_model", "llm_vision_base_url", "llm_vision_model", "codex_model",
        "asr_aliyun_base_url")
_save_lock = Lock()


def read():
    values = {key: db.get_setting(key, db.DEFAULTS.get(key, "")) for key in TEXT}
    values.update({key: db.get_setting(key, choices[0]) for key, choices in CHOICES.items()})
    values["executor_mode"] = executor.mode()
    base = db.get_setting("relay_base", "").rstrip("/")
    values["relay_base"] = base if base in CHOICES["relay_base"] else "legacy"
    for key, options in CHOICES.items():
        if key != "relay_base" and values[key] not in options:
            values[key] = options[0]
    return {
        "values": values,
        "configured": {name: bool(db.get_setting(key, "").strip()) for key, name in SECRETS.items()},
        "wellbyte_environment_key": music_provider.environment_key_configured(),
    }


def _valid_base(value):
    try:
        parsed = urlsplit(value)
        return (parsed.scheme == "https" and bool(parsed.hostname) and parsed.username is None
                and parsed.password is None and not re.search(r"[\s\\?#]", value)
                and (parsed.port is None or parsed.port > 0))
    except ValueError:
        return False


def save(payload):
    changes = payload.get("changes") if isinstance(payload, dict) else None
    if not isinstance(changes, dict):
        raise ValueError("INVALID_CONNECTION_SETTINGS")
    clean = {}
    for key, raw in changes.items():
        if not isinstance(raw, str) or len(raw) > 2048 or any(ord(char) < 32 or ord(char) == 127 for char in raw):
            raise ValueError("INVALID_CONNECTION_SETTINGS")
        value = raw.strip()
        if key in CHOICES:
            if value not in CHOICES[key]:
                raise ValueError("INVALID_CONNECTION_SETTINGS")
        elif key in ("llm_base_url", "llm_vision_base_url"):
            if not (key == "llm_vision_base_url" and not value) and not _valid_base(value):
                raise ValueError("INVALID_VISION_URL" if key == "llm_vision_base_url" else "INVALID_MODEL_URL")
            value = value.rstrip("/")
        elif key == "asr_aliyun_base_url" and value:
            if not _valid_base(value):
                raise ValueError("INVALID_ASR_URL")
            parsed = urlsplit(value)
            known = parsed.hostname in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}
            if not (known or parsed.hostname.endswith(".maas.aliyuncs.com")) or (
                    parsed.path.rstrip("/") != "/compatible-mode/v1" or parsed.port not in (None, 443)):
                raise ValueError("INVALID_ASR_URL")
            value = value.rstrip("/")
        elif key not in SECRETS and (key not in TEXT or len(value) > 160 or (key == "llm_model" and not value)):
            raise ValueError("INVALID_CONNECTION_SETTINGS")
        clean[key] = value
    with _save_lock:
        _save_route(clean)
        return read()


def _save_route(clean):
    if clean.get("asr_provider", db.get_setting("asr_provider", "auto")) == "aliyun" and (
            not clean.get("asr_aliyun_base_url", db.get_setting("asr_aliyun_base_url", ""))
            or not clean.get("asr_aliyun_api_key", db.get_setting("asr_aliyun_api_key", ""))):
        raise ValueError("ASR_CONNECTION_REQUIRED")
    vendor_fields = {"relay_key", "relay_enabled", "relay_search_fallback"}
    previous_base = db.get_setting("relay_base", "").rstrip("/")
    base = clean.get("relay_base", previous_base)
    if vendor_fields.intersection(clean) and base not in CHOICES["relay_base"]:
        raise ValueError("SELECT_TIKHUB_ENDPOINT")
    if base == TIKHUB_BASE and previous_base != TIKHUB_BASE:
        clean.update({key: relay.CFG_KEYS[key] for key in ("relay_auth_header", "relay_auth_format",
                                                           "relay_detail_path", "relay_plays_path")})
        clean["relay_search_path"] = ""
        # 原地址的密钥属于其他服务商，切换时只接受管理员为新地址提交的密钥。
        if previous_base:
            clean.setdefault("relay_key", "")
    db.set_settings(clean)
