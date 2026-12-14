import json
import os
import re
from pathlib import Path

try:
    from aio_platform import tools_dir as _platform_tools_dir
except Exception:
    _platform_tools_dir = None

SETTINGS_FILENAME = "settings.json"
ACCOUNTS_DIRNAME = "gdrive-accounts"
LEGACY_TOKEN_RELPATH = Path(".runtime") / "google_token.json"
LOCAL_ACCOUNT = "local"

_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
PARALLEL_DEFAULT = 2
PARALLEL_MIN = 1
PARALLEL_MAX = 4
DEFAULT_SETTINGS = {
    "drive_account": "",
    "drive_folder": "",
    "max_parallel": PARALLEL_DEFAULT,
    "site_rules": {},
    "notify_webhook": "",
}


def state_dir() -> Path:
    if _platform_tools_dir is not None:
        return _platform_tools_dir()
    env = os.environ.get("AIO_DOWNLOADER_DIR")
    if env:
        return Path(env).expanduser()
    return Path(__file__).resolve().parent


def settings_path() -> Path:
    return state_dir() / SETTINGS_FILENAME


def accounts_dir() -> Path:
    return state_dir() / ACCOUNTS_DIRNAME


def legacy_token_path() -> Path:
    env = os.environ.get("GOOGLE_TOKEN_PATH")
    if env:
        return Path(env).expanduser()
    return state_dir() / LEGACY_TOKEN_RELPATH


def validate_account_name(name):
    name = (name or "").strip()
    if not _NAME_RE.match(name) or name.endswith(".meta") or name == "settings":
        raise ValueError(
            f"invalid account name {name!r}: use letters, digits, '.', '_' "
            "or '-', starting with a letter or digit (max 64 chars)"
        )
    return name


def account_token_path(name) -> Path:
    name = validate_account_name(name)
    if name == LOCAL_ACCOUNT:
        return legacy_token_path()
    return accounts_dir() / f"{name}.json"


def _meta_path(name) -> Path:
    return accounts_dir() / f"{name}.meta.json"


def account_email(name):
    try:
        meta = json.loads(_meta_path(name).read_text())
        if isinstance(meta, dict) and meta.get("email"):
            return str(meta["email"])
    except Exception:
        pass
    try:
        data = json.loads(account_token_path(name).read_text())
        if isinstance(data, dict):
            for key in ("email", "account", "user_email"):
                if data.get(key):
                    return str(data[key])
    except Exception:
        pass
    return None


def save_account_email(name, email):
    if not email:
        return
    accounts_dir().mkdir(parents=True, exist_ok=True)
    path = _meta_path(name)
    path.write_text(json.dumps({"email": email}, indent=2))
    try:
        path.chmod(0o600)
    except OSError:
        pass


def _clamp_parallel(value) -> int:
    return max(PARALLEL_MIN, min(PARALLEL_MAX, int(value)))


def _validate_rule_value(value) -> str:
    value = (value or "").strip() if isinstance(value, str) else ""
    if not value or len(value) > 512 or any(ord(c) < 32 for c in value):
        raise ValueError("invalid site-rule format value")
    return value


_HOST_LABEL = r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?"
_HOST_RE = re.compile(rf"^{_HOST_LABEL}(?:\.{_HOST_LABEL})+$")


def normalize_rule_host(raw) -> str:
    host = (raw or "").strip().lower()
    if "://" in host:
        host = host.split("://", 1)[1]
    host = host.split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
    host = host.split(":", 1)[0].rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if not _HOST_RE.match(host):
        raise ValueError(
            f"invalid site-rule host {raw!r}: use a hostname like 'youtube.com'"
        )
    return host


def load_settings() -> dict:
    settings = {
        "drive_account": "",
        "drive_folder": "",
        "max_parallel": PARALLEL_DEFAULT,
        "site_rules": {},
        "notify_webhook": "",
    }
    try:
        data = json.loads(settings_path().read_text())
    except Exception:
        return settings
    if isinstance(data, dict):
        for key in ("drive_account", "drive_folder", "notify_webhook"):
            if isinstance(data.get(key), str):
                settings[key] = data[key]
        raw_parallel = data.get("max_parallel")
        if isinstance(raw_parallel, bool):
            pass
        elif isinstance(raw_parallel, int):
            settings["max_parallel"] = _clamp_parallel(raw_parallel)
        elif isinstance(raw_parallel, str) and raw_parallel.strip().isdigit():
            settings["max_parallel"] = _clamp_parallel(int(raw_parallel.strip()))
        raw_rules = data.get("site_rules")
        if isinstance(raw_rules, dict):
            rules = {}
            for host, value in raw_rules.items():
                try:
                    rules[normalize_rule_host(host)] = _validate_rule_value(value)
                except ValueError:
                    continue
            settings["site_rules"] = rules
    return settings


def effective_max_parallel(settings=None) -> int:
    env = os.environ.get("AIO_MAX_PARALLEL", "").strip()
    if env:
        try:
            return _clamp_parallel(int(env))
        except ValueError:
            pass
    settings = settings if settings is not None else load_settings()
    try:
        return _clamp_parallel(settings.get("max_parallel", PARALLEL_DEFAULT))
    except (TypeError, ValueError):
        return PARALLEL_DEFAULT


def match_site_rule(url, settings=None):
    settings = settings if settings is not None else load_settings()
    rules = settings.get("site_rules") or {}
    if not rules or not url:
        return None, None
    candidate = url if "://" in url else "https://" + url
    try:
        from urllib.parse import urlparse

        host = (urlparse(candidate).hostname or "").lower()
    except Exception:
        return None, None
    if not host:
        return None, None
    for key in sorted(rules, key=len, reverse=True):
        if host == key or host.endswith("." + key):
            return rules[key], key
    return None, None


def save_settings(updates) -> dict:
    settings = load_settings()
    if "drive_account" in updates:
        account = (updates["drive_account"] or "").strip()
        if account:
            account = validate_account_name(account)
            known = {a["name"] for a in list_accounts()}
            if account not in known:
                raise ValueError(
                    f"unknown Drive account {account!r} — add it first "
                    "(gdrive_upload.py add-account) or place its token file"
                )
        settings["drive_account"] = account
    if "drive_folder" in updates:
        folder = (updates["drive_folder"] or "").strip()
        if len(folder) > 256 or any(ord(c) < 32 for c in folder):
            raise ValueError("invalid folder value")
        settings["drive_folder"] = folder
    if "notify_webhook" in updates:
        webhook = (updates["notify_webhook"] or "").strip()
        if webhook and (len(webhook) > 512
                        or not webhook.startswith(("http://", "https://"))
                        or any(ord(c) < 32 for c in webhook)):
            raise ValueError(
                "notify_webhook must be an http(s) URL or empty")
        settings["notify_webhook"] = webhook
    if "max_parallel" in updates:
        try:
            parallel = int(updates["max_parallel"])
        except (TypeError, ValueError):
            raise ValueError(
                f"max_parallel must be an integer between {PARALLEL_MIN} "
                f"and {PARALLEL_MAX}"
            ) from None
        settings["max_parallel"] = _clamp_parallel(parallel)
    if "site_rules" in updates:
        raw_rules = updates["site_rules"]
        if not isinstance(raw_rules, dict):
            raise ValueError(
                "site_rules must be an object mapping hostnames to formats"
            )
        rules = {}
        for host, value in raw_rules.items():
            rules[normalize_rule_host(host)] = _validate_rule_value(value)
        settings["site_rules"] = rules
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings, indent=2))
    tmp.replace(path)
    return settings


def list_accounts() -> list:
    names = []
    adir = accounts_dir()
    if adir.is_dir():
        for entry in sorted(adir.glob("*.json")):
            if entry.name.endswith(".meta.json"):
                continue
            names.append((entry.stem, "gdrive-accounts"))
    if legacy_token_path().exists() and LOCAL_ACCOUNT not in [n for n, _ in names]:
        names.append((LOCAL_ACCOUNT, "local token on this machine"))
    active = active_account_name()
    return [
        {
            "name": name,
            "email": account_email(name),
            "active": name == active,
            "source": source,
        }
        for name, source in names
    ]


def active_account_name(settings=None) -> str:
    settings = settings if settings is not None else load_settings()
    chosen = (settings.get("drive_account") or "").strip()
    present = set()
    adir = accounts_dir()
    if adir.is_dir():
        present |= {
            e.stem for e in adir.glob("*.json") if not e.name.endswith(".meta.json")
        }
    if legacy_token_path().exists():
        present.add(LOCAL_ACCOUNT)
    if chosen and chosen in present:
        return chosen
    if len(present) == 1:
        return next(iter(present))
    return ""
