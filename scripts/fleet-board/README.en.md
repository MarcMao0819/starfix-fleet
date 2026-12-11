# Fleet board

A view-only page on this machine. It shows three things: who is doing what, the exchanges between the captain and the crew members, and the questions still waiting on the Owner. The page has no control that writes a file and none that types into a terminal.

## How to start

Set `FLEET_HOME` for normal operation. Use `--demo` or `FLEET_BOARD_DEMO=1` to run with sample data.

```bash
export FLEET_HOME=<fleet directory>
python3 scripts/fleet-board/server.py
```

Sample data, without a real fleet directory:

```bash
python3 scripts/fleet-board/server.py --demo
```

The sample lives in `scripts/fleet-board/demo/`. The task table keeps the real filename, so that sample is tracked on its own.

The terminal prints the loopback address. The port defaults to `18840` and can be changed with `FLEET_BOARD_PORT`. It binds the loopback address only.

The page fetches again every few seconds. Light and dark follow the system. The top-right control switches the language. In the sample, titles, questions, window names, and the waiting text switch with it.

## Files it reads

- Tasks and open questions: `$FLEET_HOME/task-activator.json`, or `ACTIVATOR_JSON`.
- Task books and receipts: the `book` and `receipt` fields. A real directory uses the file modification time. Demo mode reads a written line, `时间：<日期> HH:MM` or `时间：<前日> HH:MM`. A receipt conclusion is the first non-empty line only.
- Windows: `$FLEET_HOME/fleet-snapshot.txt`, or `FLEET_SNAPSHOT`. If that file is absent, the section is hidden.
- Context watermark: the steward `status.json`. `STEWARD_DATA_DIR` wins, then `data_dir` in `$FLEET_HOME/steward/targets.json`, otherwise `$FLEET_HOME/steward/data/status.json`. The field used is `used_percentage`. If the file is absent, the context watermark is hidden.
- The universal steward never writes into the legacy (ctxsteward2) data directory: when `STEWARD_DATA_DIR` / `data_dir` points there it only reads the legacy status and writes its own to `$FLEET_HOME/steward/data/status.json`; the board reads both for the watermark, preferring the universal one while it is running.
- The universal steward switch lives in Settings (`off` / `non-claude-only` / `all`). While `off` the board only reads that preference every 5 seconds in-process: no steward is built, no roster is read, nothing is written or spawned. Switching it on starts the steward on the same board within seconds, without a restart; switching back to `off` stops it on the next pass. Demo mode never starts it.

A task book or receipt that resolves outside the fleet directory is not read. That row says "no data".

If the activator is missing or unreadable, the three sections say "no data". The windows section still shows when its file is present.

## The agent actually running on a member row

Every `members[]` row of `/api/board` carries three strings: `vendor_live`, `model_live`, and `vendor_basis`. When `vendor_basis` is `live`, `vendor_live` is the agent in the foreground of the member's own bound terminal (tmux pane or iTerm window), in the same words as the roster: `Claude`, `Codex`, `GLM`, `MiniMax`, `agy`, `opencode`, `Cursor`; `model_live` is the explicit model argument of that process (`--model` / `-m`), or an empty string when there is none. When `vendor_basis` is `roster`, both are empty and the page keeps showing the roster's `vendor` / `display_vendor`.

- Only the foreground process group of the member's own terminal is read, from the same process snapshot and the same sample as busy / idle; no extra loop. The group leader wins; only when the leader is a wrapper script that did not exec are the other processes of that group considered. Two agents in one foreground group are treated as unrecognized and fall back to the roster.
- Background jobs, another member's terminal, a closed window, and cloud members are not evidence. The roster is read-only and never rewritten; after switching back, the next snapshot expiry restores the previous display on its own.
- `codex -p glm` / `-p minimax`, or a valid `--model` with a glm- / minimax prefix, shows `GLM` / `MiniMax`; any other codex shows `Codex`.
- Two codex clients side by side under one wrapper, one on GLM and one on MiniMax, do not name one agent and fall back to the roster; two launches of one family show the family, and a model they do not share leaves `model_live` empty.
- `model_live` only takes a model spelled the way its vendor spells models: a credential shape (`sk-…`, `ghp_…`, a long unbroken run), an address (`host:port`, an IP, `user@host`, `scheme://`), a path (`../x`, `./x`, `/abs`) or a file name (`*.json`, `*.pem`, `*.sh`) never reaches the API and stays an empty string.
- The roster's own `model` reaches the page under the same field name, only when it is spelled the way the roster vendor spells models (the same word rules as `model_live`); a missing or malformed value is not carried. With the same family in front, or on the roster fallback, the page restores the roster model from it; with another family in front it is not carried and the model stays unknown. `model_live` still comes only from the live process.
- These three fields are for display only; delivery channel selection does not read them.

## Effective handoff threshold on a member row

When computable, each `members[]` row of `/api/board` carries `handoff_effective`, computed by the same threshold resolver as the universal steward (`scripts/steward/_handoff_io.py`):

- Fields are `percent` (integer percentage or `null`), `tokens` (integer token cap or `null`), `source` (`member`, `team`, or `vendor_default`), and an optional `fallback`.
- `fallback` is included only when the outer `source` is `member`: the resolver strips only `handoff_percent` (the exact field cleared by the member page's empty dropdown option) and re-evaluates with the same rule. If the cleared line resolves to `team` or `vendor_default` with a computable threshold, `fallback` carries `{percent, tokens, source}` in the same shape. If the member also has `handoff_tokens` set (so clearing `handoff_percent` still leaves `source` as `member`), or when the outer `source` is not `member`, `fallback` is omitted.
- When the vendor is missing, the roster is unreadable, or a Claude / Codex `vendor_default` does not yet have a measured context window, `handoff_effective` (or `fallback` in the corresponding case) is omitted. When omitted, the frontend falls back to its existing display rules.

## Quota and live token usage

`GET /api/usage` returns `{"quota":[...],"tokens":{...}}`. Quota is cached for 65 seconds and token usage for 5 seconds. If one source fails, its field is `null` and the top-level `error` gives a short explanation. The other field is returned as usual. Demo mode reads `demo/quota.json` and `demo/tokens.json`. The existing `/api/board` continues to serve the fleet board data.

- By default the server reads new entries in Claude Code logs under `$CLAUDE_CONFIG_DIR/projects` (default `~/.claude/projects`) and Codex logs under `$CODEX_HOME/sessions` (default `~/.codex/sessions`). Today follows the local timezone. The response includes `total` (`inp`, `cache_read`, `cache_write`, `out`, `all`), a rolling 60-second count in `per_min`, 30 minute buckets in `spark`, `agents_today`, and `live`. A session found in `$FLEET_HOME/fleet-table.json` gets a `member` key in `live` and can include a display name in `member_name`. Timestamps are Unix seconds.
- Set `FLEET_TOKENS_URL` to read compatible JSON directly from that URL. When that variable is unset, the server reads `tokens_url` from `$FLEET_HOME/config.json`. A broken file is treated as unset.
- Quota sources are merged in this order: `FLEET_QUOTA_CMD`, `FLEET_QUOTA_URL`, `$FLEET_HOME/quota.json`, then the newest local Codex session. The environment variable wins. When unset, `quota_cmd` and `quota_url` in `config.json` are used. The first row for each name wins. The board runs the configured command and reads its JSON array from stdout. `FLEET_QUOTA_URL` points at an already-computed snapshot: a JSON array, or an object with `items` or `quota.items`. When it is set, that snapshot is the quota list; the file and the local session are not used to fill gaps. A failed read returns one “unreadable” row and does not keep the previous numbers. The timeout is 5 seconds. Quota stays cached for 65 seconds. Extra fields are dropped. The file uses the same row format. Each row includes `name`, `week`, `short`, `reset`, `short_reset`, and `note`. Weekly and five-hour usage are percentages **used** on a 0–100 scale, with `null` for missing values. The `reset` field contains local time text. Codex shows the weekly reset when available. `short_reset` passes through the five-hour reset text the source gives and is `""` without one; the board never reads the vendor's rate-limit files itself. With no available data the result is `[]`.
- `quota_alerts` comes from one resident thread in the board process (`quota_alerts.py`). It judges the cached `Usage.snapshot()` every 60 seconds, starts no process and fetches nothing itself. Each account and window follows the secretary's sentinel rule: a reading that crosses several tiers reports only the highest one and marks the lower ones as reported; a tier already reported, or a higher one, is not reported again; a reading at or below 15 after a report clears the tiers and reports one reset; a missing reading reports nothing and clears nothing. The tiers are 80/90/95 (five-hour) and 85/95 (weekly) unless `quotaAlert.short` and `quotaAlert.week` say otherwise; `quotaAlert.enabled` (default on) and `quotaAlert.push` (`off` never pushes, anything else is automatic) are read on every pass through `fleet_features`, so a change in Settings applies without a restart.
- `active` lists the accounts still on a tier: `account`, `window` (`short` or `week`), `level`, `pct`, `reset`, `since` (ISO 8601 with offset) and `members` (roster keys seated on that account through `quota.seat_name`). While `enabled` is false `active` is always `[]`. Reported tiers live in `$FLEET_HOME/quota-alert-state.json` (atomic write). The key is kind, account, window, tier and reset cycle (the window's reset text, or the local date when empty): a restart or a repeat reading in the same cycle does not report twice, the same tier in a later cycle is reported again. The sample board keeps its state in memory and never pushes (`push.mode="demo"`).
- `push` is the fallback to the secretary. While `$FLEET_HOME/captain-secretary/tools/sec-quota-watch.json` changed within 180 seconds the secretary's own sentinel is on duty and the board yields (`mode="yield"`, `heartbeat_age` in seconds, `null` without the file). When the file is missing or older the board sends one line per kind through the board's own delivery path to the first roster member with `role=secretary` (`mode="self"`), tagged `【额度告警】` or `【额度重置】`. Without a secretary nothing is sent and `note` says `no-secretary`. `last_push` is the ISO time of the last attempt and `last_delivery` the sender's word as returned (`DELIVERED`, `QUEUED`, `UNCONFIRMED`, `FAILED`); `QUEUED` and `UNCONFIRMED` are not deliveries.
- The substitution line registers `QuotaAlerts.add_listener(callable)`. The callable receives every pass's events, each `{kind, account, window, level, pct, reset, cycle, members, at, push}` with `kind` `alert` or `reset`; the 95 tier is `alert` with `level >= 95`. A listener must not start another quota poller and must not push the secretary again.

To view the components in English or Chinese, run `python3 -m http.server --bind 127.0.0.1` from the repository root and open `/apps/mac/web-tests/usage-preview.html` on that server.

## Local signal and job exit audit

Bundled scripts write direct signal attempts to `$FLEET_HOME/.audit/kill.log` before sending. Each JSON line includes the signal, target PIDs, local timestamp, script and a command summary built from allowlisted arguments with parameter values redacted. Signal-zero probes are omitted. The single-session, server, board and import rollback stops delegated to tmux record the action and the verified pane PIDs with a null signal field.

On macOS a live board keeps one filtered launchd stream per fleet root and checks a bounded overlap of retained events once a minute. The overlap covers events that appear only in retained logs for the current user. The board also reads the last five minutes on startup. It uses the event's own second and counts each distinct job in `gui/501` once. At ten jobs it records the second in `$FLEET_HOME/.audit/mass-exit.log` and uses the board's secretary delivery channel. Late jobs and details enrich the same timeline row. `$FLEET_HOME/.audit/mass-exit-reminders.log` records delivery attempts and results. A definite failure can be retried up to twice, with at least 15 seconds between attempts. Queued, delivered and uncertain attempts are left to the existing delivery channel.

When launchd records `service inactive` without a detailed exit, the timeline retains the job and time with sender `unknown`. A detailed FleetApp SIGKILL record can also trigger an alert by itself. Recovery depends on macOS retaining that record and making it readable to the board.

## Where the exchanges come from

Nothing new is written. The rows are derived from fields that already exist:

- Dispatch a task book: demo mode uses the time written in the task book. A real directory uses the modification time. If the file is absent, the time is `created`.
- Hand in a receipt: only when the receipt file exists. Demo mode uses the time written in the receipt. A real directory uses the modification time. The conclusion is pass, fail, or blocked, and only on the first non-empty line.
- Acceptance: `status` is already done. The time is `updated`, or the last `history` row whose state is done. The wording is `evidence`, then `note`, then the `history` note.
- Questions waiting on the Owner: `asked_at`, `answer`, `answered_at`, and `tasks` on `decisions`. Rows with an empty `answer` come first.

Status on a person card: done wins; otherwise a receipt whose first line is one of the three conclusions is "receipt awaiting acceptance"; otherwise a non-empty `blocker` is "waiting on a decision"; otherwise the stored state, pending or in progress.

Time in that state: a receipt awaiting acceptance counts from the receipt time (the written time in demo mode, otherwise the modification time); waiting on a decision counts from `updated`; anything else counts from the last `history` row that entered that state, then `updated`, then `created`. `<日期>` and `<前日>` mean today and yesterday on this machine's clock.

The captain card shows only two counts, receipts awaiting acceptance and questions waiting on the Owner, each with its task IDs. The detail stays on the crew cards and in the two sections below. Crew cards group by `owner`: in progress, then receipt awaiting acceptance, then waiting on a decision, then pending, then done.

## What this version does not do

- It does not change files and it does not type into a terminal.
- It does not read the inbox log or the dispatch log. An answer counts only when `answer` is already stored on the activator.
- Dropped tasks (`dropped`) are not shown.
- A receipt wording other than pass, fail, or blocked does not count as a receipt awaiting acceptance.
- The context watermark is not read from the steward's raw session snapshots. Those do not identify a person, so only `status.json` is used.
- The windows section is not merged into the person cards. The snapshot has no stable role field.
- There is no separate field for the task the captain is doing right now.

## Tests

```bash
python3 -m unittest scripts/fleet-board/test_board.py
python3 -m unittest scripts/fleet-board/test_usage_api.py scripts/usage/test_usage.py
node apps/mac/web-tests/run.mjs
```
