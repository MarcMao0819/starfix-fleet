"""The five opt-in seats. Unprofiled OpenCode keeps its native paths."""
import json
import os
from pathlib import Path

MODELS = {
    "google-ultra": "google-ai-plan/gemini-4-hydrogen",
    "gemini-api": "google/gemini-4-hydrogen",
    "openai-api": "openai/gpt-6.1-sol",
    "claude-api-1": "anthropic/claude-opus-5-5",
    "claude-api-2": "anthropic/claude-opus-5-5",
}
LABELS = dict(zip(MODELS, ("Google Ultra", "Gemini API", "OpenAI API", "Claude API 1", "Claude API 2")))
API = tuple(profile for profile in MODELS if profile != "google-ultra")


def directory(profile, home=None):
    if profile not in MODELS:
        raise ValueError("unknown OpenCode profile")
    return (home or Path.home()) / ".local/share/starfix-opencode" / profile


def executable(home=None):
    return (home or Path.home()) / ".local/opt/opencode-2.5.1/opencode"


def database(profile, home=None):
    return directory(profile, home) / "data/opencode/opencode.db"


def admit_member(target):
    from lib.isolation_guard import record_path
    fleet = Path(os.environ.get("FLEET_HOME") or Path.home() / "fleet-data")
    default = fleet / "fleet-table.json"
    table = record_path(os.environ.get("FLEET_TABLE") or default)
    if table is None:
        table = record_path(default)
    if table is None:
        return
    try:
        rows = json.loads(table.read_bytes())
    except FileNotFoundError:
        return
    if not isinstance(rows, dict):
        raise ValueError("invalid roster")
    for key, row in rows.items():
        if (isinstance(row, dict) and row.get("backend") == "tmux"
                and (row.get("session") or key) == target and row.get("profile")):
            from usage.api_seats import check
            check(row["profile"], fleet=fleet)


if __name__ == "__main__":
    import sqlite3
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    try:
        admit_member(sys.argv[1])
    except (ValueError, KeyError, OSError, sqlite3.Error):
        sys.exit("OpenCode allowance unavailable")
