"""Name the one agent in the foreground of a registered terminal. Display only; never used for delivery.

The caller passes the processes of one bound terminal's foreground group (pgid == tpgid) from the
shared ps snapshot. The group leader wins over its children, so a wrapper that did not exec still
names its single agent while a child started by that agent never replaces it.

The roster's own model reaches the board under the same word rules (roster_model); model_live alone
comes from what the live process states.
"""
import re

import vendor_label

DISPLAY = {"claude": "Claude", "codex": "Codex", "cursor-agent": "Cursor", "agy": "agy", "opencode": "opencode"}
ROSTER = {"vendor_live": "", "model_live": "", "vendor_basis": "roster"}
# How each vendor spells a model name; nothing shaped like an address, a file or a credential fits.
WORD = r"[A-Za-z0-9][A-Za-z0-9._-]*"
SHAPES = {
    "claude": re.compile(r"(?:claude-[A-Za-z0-9]+(?:-[A-Za-z0-9.]+)*|sonnet|opus|haiku|opusplan|default)(?:\[1m\])?"),
    "codex": re.compile(rf"{WORD}(?:/{WORD})?"),
    "opencode": re.compile(rf"{WORD}(?:/{WORD}){{0,2}}"),
    "cursor-agent": re.compile(WORD),
    "agy": re.compile(WORD),
}
CREDENTIAL = re.compile(
    r"(?:^|[-_])(?:sk|key|token|secret|password|passwd|bearer)(?:[-_]|$)"
    r"|^(?:gh[pousr]_|github_pat_|xox[abprs]-|AKIA|ASIA|AIza|ya29|hf_|r8_|nvapi-|glpat-|shpat_)", re.IGNORECASE)
FILE = re.compile(
    r"\.(?:json|ya?ml|toml|ini|cfg|conf|env|pem|key|crt|cer|p12|pfx|der|sh|bash|zsh|fish|py|js|mjs|ts|rb|pl|php|txt"
    r"|log|csv|tsv|db|sqlite3?|plist|xml|html?|md|pdf|zip|gz|tgz|tar|bin|exe|dll|so|dylib)$", re.IGNORECASE)
ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
UNBROKEN = re.compile(r"[A-Za-z0-9]{16,}")


def model_word(vendor, value):
    """The explicit model only when it is spelled like one of that vendor's model names."""
    if not isinstance(value, str) or not value or value != value.strip() or len(value) > 128:
        return ""
    if value.startswith(("-", ".", "/")) or ".." in value or "//" in value:
        return ""
    if (any(character in value for character in ":@?#\\") or CREDENTIAL.search(value) or FILE.search(value)
            or ADDRESS.search(value) or UNBROKEN.search(value)):
        return ""
    return value if SHAPES[vendor].fullmatch(value) else ""


def family_key(vendor):
    """The roster's vendor word the way SHAPES and DISPLAY spell it."""
    word = str(vendor or "").strip().casefold()
    return {"cursor": "cursor-agent", "cursor-crew": "cursor-agent"}.get(word, word)


def roster_model(vendor, value):
    """The roster's own model for its own vendor, under the same word rules; nothing else passes through."""
    key = family_key(vendor)
    return model_word(key, value) if key in SHAPES else ""


def roster_family(vendor, model=""):
    """The family the roster itself names: the model's brand, else the vendor's display word."""
    return vendor_label.family(model if isinstance(model, str) else "") or DISPLAY.get(family_key(vendor), "")


def describe(vendor, proc):
    """The display word and the explicit model of one live process. Nothing else from its command."""
    options = vendor_label.codex_options(proc.cmd)
    model = model_word(vendor, options.get("model", ""))
    label = DISPLAY[vendor]
    if vendor == "codex":
        # The same order as the roster label: a valid explicit model, then the profile, then plain Codex.
        label = vendor_label.family(model) or vendor_label.family(options.get("profile", "")) or label
    return {"vendor_live": label, "model_live": model, "vendor_basis": "live"}


def identify(procs, classify):
    """One foreground group's agent, or the roster when nothing named, or two, run in front."""
    for group in ([proc for proc in procs if proc.pid == proc.pgid], list(procs)):
        named = [(vendor, proc) for proc in group if (vendor := classify(proc))]
        shown = [describe(vendor, proc) for vendor, proc in named if vendor in DISPLAY]
        # Two families, or a family without a display word, do not name one agent.
        if len(named) > len(shown) or len({item["vendor_live"] for item in shown}) > 1:
            return dict(ROSTER)
        if shown:
            # Two clients of one family agree on the family; a model they do not share is not shown.
            models = {item["model_live"] for item in shown}
            return dict(shown[0], model_live=models.pop() if len(models) == 1 else "")
    return dict(ROSTER)
