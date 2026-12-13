"""Local allowance display and admission. Ultra has only a native monthly error signal."""
from datetime import datetime
import json
import fcntl
import os
from pathlib import Path
import sqlite3
import sys
from contextlib import closing

sys.path.insert(0, str(Path(__file__).resolve().parent))

from api_ledger import Closed, ZONE, locations, snapshot
from api_meter import ceiling
from lib.opencode_profiles import API, LABELS, MODELS, admit_member, database

ULTRA_MESSAGE = "You've reached your monthly Google AI Ultra allowance in third-party apps."


def exhausted_at(home):
    path = database("google-ultra", home)
    if not path.exists():
        return None
    # Only the provider error field counts; a user can quote the same words in chat.
    sql = """SELECT max(time_created) FROM session_message
             WHERE type IN ('assistant','compaction','idle') AND json_extract(data,'$.error.type')='provider.quota'
             AND (substr(json_extract(data,'$.error.message'),1,:length)=:message OR
               CASE WHEN json_valid(json_extract(data,'$.error.response.body')) THEN
                 substr(json_extract(json_extract(data,'$.error.response.body'),'$.error.message'),1,:length)=:message
               END)"""
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
        stamp = db.execute(sql, {"length": len(ULTRA_MESSAGE), "message": ULTRA_MESSAGE}).fetchone()[0]
    return datetime.fromtimestamp(stamp / 1000, ZONE) if stamp is not None else None


def monthly_stop(home, root, *, record=False):
    observed = exhausted_at(home)
    path = root / "google-ultra.jsonl"
    if record and observed:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        stream = path.open("a+" if record and observed else "r")
    except FileNotFoundError:
        return observed
    with stream:
        fcntl.flock(stream, fcntl.LOCK_EX if record and observed else fcntl.LOCK_SH | fcntl.LOCK_NB)
        stream.seek(0)
        stamps = (datetime.fromisoformat(json.loads(line)["exhausted_at"]) for line in stream)
        previous = max(stamps, default=None)
        if observed and (previous is None or observed > previous):
            if record:
                stream.write(json.dumps({"exhausted_at": observed.isoformat()}) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            return observed
        return previous


def fits_next_request(profile, used, held, limit):
    return used + held + ceiling(MODELS[profile].split("/")[0]) <= limit


def check(profile, home=None, fleet=None):
    home = home or Path.home()
    config, root = locations(home, fleet)
    if profile == "google-ultra":
        when = monthly_stop(home, root, record=True)
        if when:
            try:
                resumed = json.loads(config.read_bytes())[profile]["resumed_at"]
                if when < datetime.fromisoformat(resumed) <= datetime.now(ZONE):
                    return
            except (ValueError, OSError, KeyError, TypeError):
                pass
            raise Closed("Ultra monthly allowance exhausted")
        return
    used, held, limit, _ = snapshot(profile, config, root)
    if not fits_next_request(profile, used, held, limit):
        raise Closed("local allowance cap")
    from api_runtime import ready_port
    return ready_port(profile, config, root)


def lines(home, fleet):
    config, root = locations(home, fleet)
    if not (config.is_file() or database("google-ultra", home).is_file()
            or any((root / (profile + ".jsonl")).is_file() for profile in MODELS)):
        return []
    try:
        when = monthly_stop(home, root)
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
        when = None
    result = ["Google Ultra " + ("最近耗尽 " + when.strftime("%m-%d %H:%M") if when else "试点额度读不到")]
    for profile in API:
        try:
            used, held, limit, reset = snapshot(profile, config, root)
            body = f"本期用 ${used:.2f}／${limit:f}（{reset[5:]} 重置）"
            if held:
                body += f"，在途 ${held:.2f}"
        except (OSError, Closed):
            body = "本期额度不可用，已停派"
        result.append(LABELS[profile] + " " + body)
    return result


if __name__ == "__main__":
    try:
        admit_member(sys.argv[1])
    except (ValueError, KeyError, OSError, sqlite3.Error):
        sys.exit("OpenCode allowance unavailable")
