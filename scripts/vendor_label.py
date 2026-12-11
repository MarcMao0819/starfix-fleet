"""Presentation and quota identity for members hosted by Codex. Never used for delivery."""
from functools import lru_cache
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

from fleet_roster import launch_words


def config_path(environ=None):
    env = os.environ if environ is None else environ
    return Path(env.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"


def read_profiles(path, *, defaults=False):
    try:
        info = path.stat()
        if not stat.S_ISREG(info.st_mode):
            return {}
    except OSError:
        return {}
    return _project_profiles(path, info.st_mtime_ns, defaults)


@lru_cache(maxsize=4)
def _project_profiles(path, stamp, defaults):
    projection = Path(__file__).resolve().parent / "usage" / "codex-profiles.awk"
    try:
        output = subprocess.run(["/usr/bin/awk", "-v", f"defaults={int(defaults)}", "-f", str(projection), str(path)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, check=True, encoding="utf-8", timeout=10).stdout
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return {}
    profiles = {}
    for line in output.splitlines():
        name, key, value = line.split("\t")
        profiles.setdefault(name, {})[key] = value
    return profiles


def family(name):
    lower = name.rsplit("/", 1)[-1].casefold()
    if lower == "glm" or lower.startswith("glm-") or lower in ("zai", "z.ai", "zhipu", "zhipuai"):
        return "GLM"
    if lower.startswith("minimax"):
        return "MiniMax"
    if lower == "openai" or lower.startswith("gpt-"):
        return "Codex"
    return ""


def codex_options(command):
    words = launch_words(command)
    result = {}
    flags = {"-p": "profile", "--profile": "profile", "-m": "model", "--model": "model"}
    args = iter(words[1:])
    for token in args:
        if token == "--":
            break
        flag, equals, value = token.partition("=")
        if flag in flags:
            value = value if equals else next(args, "")
            if value and not value.startswith("-"):
                result[flags[flag]] = value
    return result


def identity(row, config=None):
    """Return (display name including known model, quota row name)."""
    options = codex_options(row.get("cmd"))
    profile = options.get("profile", "")
    configured = read_profiles(config or config_path()).get(profile, {}) if profile else {}
    model = options.get("model") or row.get("model") or configured.get("model") or ""
    provider = row.get("model_provider") or configured.get("model_provider") or ""
    model = model if isinstance(model, str) else ""
    provider = provider if isinstance(provider, str) else ""
    named = family(profile) if profile.casefold() in ("glm", "minimax") else ""
    brand = family(options.get("model", "")) or named or family(model) or family(provider)
    if not (brand or model or profile):
        saved = row.get("display_vendor")
        if isinstance(saved, str) and saved:
            # Older imports may have persisted the brand as its own model suffix.
            if saved.casefold().split() == ["codex", "codex"]:
                saved = "Codex"
            prefix = saved.partition(" ")[0]
            return saved, "Codex" if prefix == "Codex" else family(prefix)
    seat = brand or ("" if profile else "Codex")
    label = brand or (f"Codex（{profile}）" if profile else "Codex")
    if model:
        suffix = model
        model_name = model.rsplit("/", 1)[-1]
        if brand in ("GLM", "MiniMax") and model_name.casefold().startswith(brand.casefold()):
            suffix = model_name[len(brand):].lstrip("-_ ")
        if suffix and suffix.strip().casefold() != label.casefold():
            label += " " + suffix
    return label, seat


if __name__ == "__main__":
    config = Path(sys.argv[1])
    sys.path.insert(0, str(Path(__file__).resolve().parent / "usage"))
    from quota import seat_name

    names = {}
    for key, row in json.load(sys.stdin).items():
        vendor = row.get("vendor", "Codex")
        if vendor.casefold() == "codex":
            label, seat = identity(row, config)
        else:
            label = row.get("display_vendor") or vendor
            seat = seat_name(row)
        names[key] = {"label": label, "seat": seat}
    json.dump(names, sys.stdout)
