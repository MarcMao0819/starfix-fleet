"""Validated native-form options and the existing five-stage terminal creator."""
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import unicodedata
import uuid
from pathlib import Path

import opencode_models

SCRIPTS = Path(__file__).resolve().parents[1]
SKILL = SCRIPTS.parent / "skill"
PLACEHOLDER = re.compile(r"\{\{([a-z]+)\}\}")
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from lib.codex_config import DISABLED_DESKTOP_TOOLS  # noqa: E402
import vendor_label  # noqa: E402
from lib import opencode_profiles

ROLES = ("captain", "deputy", "crew")
PROGRAMS = ("claude", "codex", "glm", "minimax", "cursor-agent", "agy", "opencode")
CODEX_PROFILE_VENDORS = {"glm": "GLM"}
MINIMAX_PROVIDER = "minimax-cn-coding-plan"
MINIMAX_MODELS = {
    "m4": f"{MINIMAX_PROVIDER}/MiniMax-M4",
    "m3.1-flash": f"{MINIMAX_PROVIDER}/MiniMax-M3.1-Flash",
}
MINIMAX_DEFAULT = MINIMAX_MODELS["m4"]
CLAUDE_SEATS = ("main", "pro")
DEFAULT_CLAUDE_SEAT = "pro"
MAX_NAME_LEN = 40
CJK_CHAR = re.compile(r"([\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0002a6df])")


STAGE_FAILURES = frozenset({
    "register_failed", "launch_failed", "ready_failed", "welcome_failed",
    "finish_failed", "terminal_exited", "trust_required",
})


def _failure_reason(step, stdout):
    for line in (stdout or "").splitlines():
        if line.startswith("CODE "):
            code = line[5:].strip()
            if code in STAGE_FAILURES:
                return code
    return step + "_failed"


class Problem(Exception):
    def __init__(self, status, reason, field=None):
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.body = {"error": reason}
        if field:
            self.body["field"] = field


def render_welcome(template, values):
    """Fill every placeholder once, or refuse: a member never receives a raw {{...}}."""
    rest = PLACEHOLDER.sub("", template)
    if "{" in rest or "}" in rest or any(m[1] not in values for m in PLACEHOLDER.finditer(template)):
        raise Problem(500, "welcome_failed")
    return PLACEHOLDER.sub(lambda m: values[m[1]], template)


def _codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def _codex_profile_present(name):
    codex_home = _codex_home()
    if (codex_home / f"{name}.config.toml").is_file():
        return True
    return name in vendor_label.read_profiles(codex_home / "config.toml")


def programs(vendors=PROGRAMS):
    home = Path.home()
    paths = [p for p in os.get_exec_path() if os.path.isabs(p)]
    paths += [str(home / p) for p in (".local/bin", ".cargo/bin", ".opencode/bin", ".codex/bin")]
    paths += ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    search_path = os.pathsep.join(paths)
    found = {}
    for v in PROGRAMS:
        if v not in vendors:
            continue
        if v == "glm":
            if (exe := shutil.which("codex", path=search_path)) and _codex_profile_present(v):
                found[v] = exe
        elif v == "minimax":
            if (exe := shutil.which("opencode", path=search_path)) and MINIMAX_DEFAULT in opencode_models_available():
                found[v] = exe
        elif exe := shutil.which(v, path=search_path):
            found[v] = exe
    return found


CODEX_EFFORTS = ("minimal", "low", "medium", "high", "xhigh", "max", "ultra")


def _claude_default_efforts():
    config_dir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    configured = ""
    try:
        data = json.loads((config_dir / "settings.json").read_bytes())
        if isinstance(data, dict) and isinstance(data.get("model"), str):
            configured = data["model"].strip().casefold()
    except (OSError, ValueError):
        pass
    if "haiku" in configured:
        return []
    if "opus" in configured:
        return ["low", "medium", "high", "xhigh", "max"]
    return ["low", "medium", "high"]


def models(vendor):
    choices = {"default": []}
    if vendor == "claude":
        choices["default"] = _claude_default_efforts()
        choices.update(opus=["low", "medium", "high", "xhigh", "max"],
                       sonnet=["low", "medium", "high"], haiku=[])
    elif vendor == "codex":
        codex_home = _codex_home()
        cache = codex_home / "models_cache.json"
        try:
            catalog = json.loads(cache.read_bytes())
        except (OSError, ValueError):
            return choices
        if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
            return choices
        all_efforts = {}
        first_listed = None
        for entry in catalog["models"]:
            if not isinstance(entry, dict):
                continue
            slug = entry.get("slug")
            if not isinstance(slug, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,100}", slug):
                continue
            levels = entry.get("supported_reasoning_levels")
            efforts = ([item["effort"] for item in levels if isinstance(item, dict) and
                        item.get("effort") in CODEX_EFFORTS] if isinstance(levels, list) else [])
            all_efforts[slug] = efforts
            if entry.get("visibility", "list") != "list":
                continue
            if isinstance(levels, list):
                choices[slug] = efforts
                if first_listed is None:
                    first_listed = efforts
        default_slug = vendor_label.read_profiles(codex_home / "config.toml", defaults=True).get("", {}).get("model", "")
        if default_slug and default_slug in all_efforts:
            choices["default"] = list(all_efforts[default_slug])
        elif first_listed is not None:
            choices["default"] = list(first_listed)
    elif vendor == "minimax":
        choices.update({model: [] for model in MINIMAX_MODELS.values()})
    elif vendor == "opencode":
        choices.update(query_opencode_models()[1])
    return choices


def query_opencode_models():
    """Read OpenCode's local catalog. Never invoke the network-refreshing CLI."""
    return opencode_models.read()


def opencode_models_available():
    """Compatibility view: successful catalog only, empty when unavailable."""
    return query_opencode_models()[1]


def opencode_catalog():
    """Return (known, choices). Unknown means "not proof of an invalid model"."""
    known, found = query_opencode_models()
    choices = {"default": []}
    choices.update(found)
    return known, choices


def model_catalog(vendor):
    if vendor == "opencode":
        return opencode_catalog()
    return True, models(vendor)


def model_catalogs():
    """Read every catalog before the caller takes the roster lock."""
    catalogs = {vendor: model_catalog(vendor) for vendor in programs()}
    if os.access(opencode_profiles.executable(), os.X_OK):
        catalogs.setdefault("opencode", (True, {"default": []}))
    return catalogs


def request_catalog(body):
    """Only a concrete OpenCode selection needs a catalog during submit."""
    if not isinstance(body, dict) or body.get("vendor") != "opencode":
        return None
    if body.get("profile") or body.get("model") in (None, "", "default"):
        return None
    return model_catalog("opencode")


def options(rows, members, catalogs=None):
    parents = [dict(key=k, name=r.get("name") or k, role=members.role(k, r))
               for k, r in rows.items()
               if members.is_lead(k, r) and "import_token" not in r]
    catalogs = model_catalogs() if catalogs is None else catalogs
    vendors = []
    for vendor, (_, choices) in catalogs.items():
        entry = dict(id=vendor, models=[dict(id=m, efforts=e) for m, e in choices.items()])
        if vendor == "claude":
            entry["seats"] = list(CLAUDE_SEATS)
            entry["default_seat"] = DEFAULT_CLAUDE_SEAT
        elif vendor == "opencode" and os.access(opencode_profiles.executable(), os.X_OK):
            entry["profiles"] = [dict(id=p, model=m) for p, m in opencode_profiles.MODELS.items()]
        elif vendor == "minimax":
            entry["default_model"] = MINIMAX_DEFAULT
        vendors.append(entry)
    return dict(roles=ROLES, parents=parents, vendors=vendors)


def _valid_name(name):
    if not isinstance(name, str) or not name.isprintable():
        return False
    trimmed = name.strip()
    if not (1 <= len(trimmed) <= MAX_NAME_LEN):
        return False
    return any(unicodedata.category(ch)[0] == "L" or unicodedata.category(ch) == "Nd" for ch in trimmed)


FORM_FIELDS = ("name", "role", "captain", "vendor", "profile", "seat", "model", "effort", "cwd")


def precheck(body, catalog=None):
    """Validate everything that does not need the roster. Runs outside locks."""
    if body.keys() - {"request_id", "name", "role", "vendor", "profile", "seat", "model", "effort", "cwd", "brief", "captain"}:
        raise Problem(400, "invalid_field")
    name = body.get("name")
    if not _valid_name(name):
        raise Problem(400, "invalid_field", "name")
    for k, v in body.items():
        if k != "name" and v is not None and v != "" and (not isinstance(v, str) or not v.isprintable()):
            raise Problem(400, "invalid_field", k if k in FORM_FIELDS else None)
    role, vendor = (body.get(k) for k in ("role", "vendor"))
    if role not in ROLES:
        raise Problem(400, "invalid_field", "role")
    profile = body.get("profile")
    if profile is not None and (vendor != "opencode" or profile not in opencode_profiles.MODELS):
        raise Problem(400, "invalid_field", "profile")
    exe = programs((vendor,)).get(vendor) if not profile else opencode_profiles.executable()
    if profile:
        if not os.access(exe, os.X_OK):
            raise Problem(400, "invalid_field", "profile")
        if not name.strip().endswith("（" + profile + "）"):
            name = name.strip() + "（" + profile + "）"
        if not _valid_name(name):
            raise Problem(400, "invalid_field", "name")
    if not exe:
        raise Problem(400, "invalid_field", "vendor")
    if vendor == "minimax" and "minimax" not in name.casefold():
        name = name.strip() + "（MiniMax）"
        if len(name) > MAX_NAME_LEN:
            raise Problem(400, "invalid_field", "name")
    seat = body.get("seat")
    if vendor == "claude":
        seat = DEFAULT_CLAUDE_SEAT if seat is None else seat
        if seat not in CLAUDE_SEATS:
            raise Problem(400, "invalid_field", "seat")
    elif seat is not None:
        raise Problem(400, "invalid_field", "seat")
    model = body.get("model")
    model = "default" if model is None else model
    if vendor == "minimax":
        alias = model.casefold().removeprefix(MINIMAX_PROVIDER + "/").removeprefix("minimax-")
        model = MINIMAX_DEFAULT if model == "default" else MINIMAX_MODELS.get(alias, model)
    if profile:
        allowed = opencode_profiles.MODELS[profile]
        model = allowed if model == "default" else model
        known, choices = True, {allowed: []}
    elif vendor != "opencode":
        known, choices = True, models(vendor)
    elif model == "default":
        known, choices = True, {"default": []}
    else:
        known, choices = catalog if catalog is not None else model_catalog(vendor)
    if model not in choices:
        # An unreadable catalog is not evidence that the user's existing
        # selection is invalid. Keep a well-formed provider/model instead.
        if vendor != "opencode" or known or not re.fullmatch(r"[^\s/]+/[^\s]+", model):
            raise Problem(400, "invalid_model", "model")
        choices = {**choices, model: []}
    effort = body.get("effort")
    if effort is not None and (vendor == "opencode" or effort not in choices[model]):
        raise Problem(400, "invalid_effort", "effort")
    cwd = body.get("cwd")
    if cwd and (not os.path.isabs(cwd) or not os.path.isdir(cwd)):
        raise Problem(400, "invalid_cwd", "cwd")
    if vendor == "cursor-agent":
        argv = [sys.executable, str(SCRIPTS / "tmux/cursor-crew")]
        if cwd:
            argv.append(os.path.abspath(cwd))
    elif profile:
        argv = [str(SCRIPTS / "opencode/opencode"), "mini", "--standalone", "--profile", profile]
    elif vendor in ("opencode", "minimax"):
        argv = [exe, "mini", "--standalone"]
    else:
        argv = [exe]
        if vendor in CODEX_PROFILE_VENDORS:
            argv.extend(["-p", vendor])
    if model != "default":
        argv.extend(["--model", model])
    uses_codex = vendor == "codex" or vendor in CODEX_PROFILE_VENDORS
    if effort:
        if uses_codex:
            argv.extend(["-c", f'model_reasoning_effort="{effort}"'])
        else:
            argv.extend(["--effort", effort])
    if uses_codex:
        argv.extend(DISABLED_DESKTOP_TOOLS)
    return dict(name=name, role=role, vendor=vendor, profile=profile, seat=seat, captain=body.get("captain"),
                model=model, effort=effort, cwd=cwd, brief=body.get("brief"), command=shlex.join(argv))


def check_allowance(profile, fleet):
    if profile:
        import sqlite3
        from usage.api_seats import check
        try:
            check(profile, fleet=fleet)
        except (ValueError, OSError, KeyError, sqlite3.Error):
            raise Problem(409, "allowance_unavailable", "profile") from None


def check_parent(prepared, rows, members):
    """Check the name and parent against the current roster."""
    folded_name = prepared["name"].strip().casefold()
    for existing_key, existing_row in rows.items():
        if not isinstance(existing_row, dict) or "import_token" in existing_row:
            continue
        existing_name = str(existing_row.get("name") or existing_key).strip().casefold()
        if existing_name == folded_name:
            raise Problem(409, "duplicate_name", "name")
    try:
        members.apply_role("", {}, {k: r for k, r in rows.items() if "import_token" not in r},
                           prepared["role"], prepared["captain"])
    except members.MemberError:
        raise Problem(400, "invalid_parent", "captain") from None


def validate(body, rows, members, catalog=None):
    prepared = precheck(body, catalog)
    check_parent(prepared, rows, members)
    return prepared["command"]


def new_key(name, used):
    convert = shutil.which("uconv") or "/opt/homebrew/opt/icu4c/bin/uconv"
    if not name.isascii() and os.access(convert, os.X_OK):
        spaced = CJK_CHAR.sub(r" \1 ", name)
        name = subprocess.run([convert, "-x", "Any-Latin; Latin-ASCII"], input=spaced,
                              capture_output=True, text=True, check=True, timeout=3).stdout
    latin = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub("[^a-z0-9]+", "-", latin).strip("-")[:48].rstrip("-") or "member"
    key, n = base, 2
    while key in used:
        key, n = f"{base}-{n}", n + 1
    return key


# Variables that name a file or directory belonging to one fleet.
FLEET_PATHS = (
    "FLEET_OWNER_CHAT", "FLEET_ASK_INBOX", "ASK_INBOX", "FLEET_SCRIPTS_DIR", "FLEET_TABLE", "STEWARD_DATA_DIR",
    "STEWARD_TARGETS_JSON", "ACTIVATOR_JSON", "FLEET_ACTIVATOR_JSON", "FLEET_ASK_PANEL", "FLEET_DISPATCH_LOG",
    "FLEET_WATCHDOG_TXT", "FLEET_SNAPSHOT", "FLEET_HANDOFF", "FLEET_LEDGER", "FLEET_SNAPSHOT_MONITORS",
    "FLEET_RECOVERY_LOG", "FLEET_RECOVERY_TABLE", "FLEET_ROSTER_JSON",
)


def own_environment(home):
    """os.environ without the fleet paths that lie outside `home`, so a member never writes to another fleet."""
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    from steward._fleet_paths import own_override
    return {k: v for k, v in os.environ.items() if k not in FLEET_PATHS or own_override(v, str(home))}


def create(path, body, command, key, update):
    token = uuid.uuid4().hex
    env = {**own_environment(path.parent), "FLEET_TABLE": str(path), "FLEET_HOME": str(path.parent)}
    common = [f"--key={key}", f"--token={token}", "--vendor=" + body["vendor"]]
    role, name = body["role"], body["name"].strip()
    brief = (body.get("brief") or "").strip() or "等待分配任务"
    if body["vendor"] == "cursor-agent" and not body.get("cwd"):
        folder = "captains" if role in ("captain", "deputy") else "workspaces"
        resolved_cwd = str(path.parent.absolute() / folder / key)
        parts = shlex.split(command)
        command = shlex.join([*parts[:2], resolved_cwd, *parts[2:]])
    args = [f"--command={command}", f"--name={name}", f"--role={role}", f"--brief={brief}"]
    if body.get("profile"):
        args.append("--profile=" + body["profile"])
    if body["vendor"] == "claude":
        args.append(f"--seat={body.get('seat') or DEFAULT_CLAUDE_SEAT}")
    if body.get("model") and body["model"] != "default":
        args.append(f"--model={body['model']}")
    if body.get("effort"):
        args.append(f"--effort={body['effort']}")
    if body["vendor"] in CODEX_PROFILE_VENDORS:
        args.append(f"--display-vendor={CODEX_PROFILE_VENDORS[body['vendor']]}")
    if parent := body.get("captain"):
        args.append(f"--captain={parent}")
    args += ["--cwd=" + body["cwd"]] if body.get("cwd") else ["--default-folder"]
    base = shlex.join(["env", "FLEET_HOME=" + str(path.parent), "FLEET_TABLE=" + str(path),
                       sys.executable, str(SCRIPTS / "fleet-member.py")])
    join = ["join", "--role", role, "--name", name]
    if parent:
        join.extend(["--captain", parent])
    say = ["env", "FLEET_HOME=" + str(path.parent), sys.executable,
           str(SCRIPTS / "relay/local-say.py"), "--from", name, "--to", "负责人"]
    values = dict(role={"captain": "舰长", "deputy": "副舰长", "crew": "舰员"}[role],
                  name=name, brief=brief, skill=str(SKILL / "SKILL.md"), key=key,
                  join=base + " " + shlex.join(join), list=base + " list",
                  checkin=shlex.join([*say, f"{name} 已就位，开始读上任指南"]),
                  reply=shlex.join([*say, "<你的回复>"]))
    welcome = render_welcome((SKILL / "onboarding-first-message.md").read_text(encoding="utf-8"), values)

    def run(step):
        proc = subprocess.run([sys.executable, SCRIPTS / "fleet-create-session.py", step, *common,
                               *(args if step == "register" else [])], env=env,
                              input=welcome if step == "welcome" else "", capture_output=True,
                              text=True, timeout=90)
        if proc.returncode or proc.stdout.strip() == "UNCERTAIN":
            raise Problem(409, _failure_reason(step, proc.stdout))

    try:
        for step in ("register", "launch", "ready", "welcome", "finish"):
            update(step)
            run(step)
    except Exception:
        run("undo")
        raise
