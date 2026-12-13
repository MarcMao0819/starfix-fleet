# OpenCode allowance profiles

The **OpenCode profile** field in the member form is optional. A profiled member has a fixed model, the profile suffix in its name, `vendor=opencode` and `auto_handoff=false`. The launcher checks the allowance before starting a new or restored session. On a running OpenCode pane the terminal sender checks it before typing. A second check in the gateway serializes concurrent API reservations. Starting another profile requires a new member.

| Profile | Model | Credential |
| --- | --- | --- |
| google-ultra | google-ai-plan/gemini-4-hydrogen | Official Google AI Ultra OAuth through OpenCode |
| gemini-api | google/gemini-4-hydrogen | Dedicated Gemini project |
| openai-api | openai/gpt-6.1-sol | Dedicated OpenAI project |
| claude-api-1 | anthropic/claude-opus-5-5 | First Anthropic workspace |
| claude-api-2 | anthropic/claude-opus-5-5 | Second Anthropic workspace |

## Runtime

Install the verified arm64 v2.5.1 executable at `~/.local/opt/opencode-2.5.1/opencode`. The official release archive digest is `f24bb17c7176a9064827b5098d953583aed4df89b01432ae99abfe3e6068e5ca`. Each profile owns `home/`, `config/`, `data/`, `cache/`, `state/` and `tmp/` below `~/.local/share/starfix-opencode/<profile>/`. The launcher sets the native v2 configuration in its clean environment, uses the standalone server and supplies only a placeholder to an API provider. The database lives at `data/opencode/opencode.db`. The kernel sandbox denies credential paths in OpenCode and its shell children. API seats can connect to loopback for their private server and gateway. Tool policies disable browser, computer control, MCP servers and external plugins.

## Allowance setup

The operator confirms credit, actual dates, account separation and vendor spending limits first. In **Settings → API Allowance**, paste a key into its secure field and store it. Enter the monthly limit, the amount already used, the inclusive start and exclusive reset. A blank verification end uses the reset date. A shorter verification period can be entered separately. Save a draft or enable the period directly. The existing alert destination must be configured. The settings helper opens the journal before setting `enabled` to true. An existing period keeps its original opening amount and reset. Disable before changing periods. Disabling preserves the key and the journal. Clearing a key disables that profile first.

The native field sends the key as bytes on an anonymous pipe to the bundled helper running as the same user. It has no browser, board or HTTP route. The helper accepts only the four fixed profile names and writes a private temporary file beside `~/.config/starfix/<profile>.key`, syncs it and atomically replaces the destination. A key must be a single-link regular file owned by the operator with mode 0600. Status uses file metadata. Only validated date and amount fields, flags and fixed error codes return to the window. No key enters process arguments, environment variables, the settings JSON, the board log or the diagnostic report. The gateway reads the selected key again for each request.

Before writing key bytes, the helper gives the empty file a dedicated staging name with a digest of its profile, device, inode and available birth time. Opening Settings, storing or clearing reclaims only stages with matching file identity under the directory lock. If a write stops while both names exist, the helper checks that the original temporary name and the marked name are the only two links to the same empty, owner-held regular file with mode 0600. It removes the original name and verifies the remaining file again before removing it. Personal files and earlier unmarked names stay untouched.

Disabling a profile saves the switch under the directory lock first. The status refresh then handles cleanup and reports any issue on the affected profile. A cleanup issue leaves the profile disabled. The result of a completed operation is separate from a subsequent refresh failure.

Create `~/.config/starfix/api-allowance.json`. Replace the placeholders and repeat the allowance object for each API profile. The secretary field is the local roster key and the helper path is absolute. Set `port` to an unused loopback port. The example uses 8080.

```json
{
  "port": 8080,
  "secretary": "<secretary roster key>",
  "fleet_kick": "/absolute/path/to/fleet-kick.py",
  "claude-api-1": {
    "ledger_bindings": {},
    "start": "<inclusive ISO date>",
    "reset": "<exclusive next reset date>",
    "valid_until": "<exclusive verified-through date>",
    "limit_usd": "0",
    "opening_usd": "0"
  }
}
```

`opening_usd` is the already consumed amount within this limit. Dates follow the operator's verified credit period in the configured time zone. A missing or zero limit closes the seat. A new period requires explicit confirmation of the actual credit and dates. Review the model rates in `scripts/usage/api_meter.py` against the official prices when opening a new period. The pinned release catalog supplies the standard text rates, context tiers, cache rates and model ceilings.

Use the empty binding map only for a fresh account. Settings creates it for an undated draft. A previously dated profile without binding records or a journal without an opening identifier requires reconciliation. Never reset or reconstruct bindings from an old journal. Disabling stores no inferred path.

From the installed scripts directory, run `python3 usage/api_ledger.py init <profile>` once for each confirmed period. Initialization appends the period opening balance to the profile journal under `$FLEET_HOME/api-ledger/` (default `~/fleet-data/api-ledger/`). Repeating the command preserves an existing period. When starting a new period the ledger follows the previous binding even across fleet directories, verifies its opening and requires a nonoverlapping period with no unsettled requests. Recover a missing journal from backup and verify it against provider usage before reopening a previously used account.

Before appending a new opening, initialization records the journal path, reset date and `opening_id` in `ledger_bindings` under that profile in the account configuration. Settings and manual initialization use the same directory lock. The record survives a disable, a key removal and a change of fleet directory. A missing or mismatched opening blocks reinitialization and reservations. Restore the original journal at its recorded location, reconcile any pending requests and refresh Settings. A negative balance shows the amount over the limit, including in-flight reservations. A zero balance and a negative balance both stop dispatch.

Profiles without an `enabled` field are managed manually. Saving a draft edits the selected profile only and leaves its mode unchanged. Before taking over a manual profile, the page shows all four modes, key states, journal states and dispatch decisions. Confirming enables only the selected profile. A false switch stops that profile in either gateway mode. Manual profiles with a valid period and key remain eligible through either gateway.

The app owns one `usage/api_proxy.py --managed` child while one or more profiles are explicitly enabled. It waits for a successful bind, retries after an unexpected exit and closes its private control pipe on shutdown or final disable. The gateway stops accepting requests and lets outstanding work settle. The manual command `python3 usage/api_proxy.py` serves only manual profiles. Stop the old manual gateway when handing the port to the app. The app leaves existing listeners alone.

While the settings directory is busy, the app keeps the current gateway and last valid snapshot, shows that a check is pending and retries the status read with increasing delays. A completed write is reported separately and is never replayed. The gateway continues to check current configuration, credentials and journal for every request.

After binding, the gateway holds an exclusive lock on a private `.gateway-<port>.ready` file under the fleet journal directory. It contains a digest of the configuration path, ledger directory, port and a random process identifier. `usage/api_runtime.py` checks the key metadata and the live lock before probing the loopback listener. A local HEAD request for the profile verifies its mode and current key inside the gateway. The response carries only the process identifier. Admission checks the digest and lock again and passes the verified port to the launcher. An unrelated listener, a copied marker or a stale file after a crash cannot grant admission. The probe has no upstream call, reservation or key in its request or response. The page reports a port conflict separately from invalid configuration. A manual gateway started before this protocol was installed needs a restart to publish readiness.

Select the matching profile in the member form. The client calls `POST /<profile>/v1/responses`, `/<profile>/v1/messages`, or the model's native Gemini endpoint under `/<profile>/v1beta/`. The gateway builds fresh upstream headers. Before forwarding, it reserves the model's full context at the highest input/cache rate plus its maximum output at the highest output rate. This also covers prompts continued by reference. Near the end of the period a small request may therefore be refused. Only standard local-function requests have a price. A complete response settles the reservation using native usage. A missing or incomplete usage result keeps the full reservation, including an upstream HTTP 429 without final usage. Its gateway error is distinct from a local cap refusal, which never opens an upstream connection.

Admission validates the provider's native request before reserving. Each route has an explicit set of text options and local function shapes. Output limits must fit the pinned model and a request can produce one text candidate. Unsupported fields, hosted tools, ambiguous Google aliases and external authority in the request target close the request. The gateway sends the validated path and query. MIME types are case-insensitive. At clean stream EOF the gateway supplies a missing event terminator to Mini. A complete terminal usage event settles the request.

Read `usage/quota.py line --fleet` for confirmed spend, outstanding reservations and the next reset. These rows appear once allowance configuration, a profile journal or the private Ultra database exists. The subscription and profile readers share the fleet line's time limit. At 90% the account and period claim one secretary notification. The helper receives the same message and verification keyword on retry. A durable acknowledgement ends retries. A new request, including one refused at the cap, can retry an outstanding notice. At the cap or when the next reservation would exceed it the gateway returns a local 429. For a timeout, confirm the matching provider debit before running `python3 usage/api_ledger.py reconcile <profile> --cycle <start> --id <reservation> --usd <confirmed cost>`. Journal rows contain period, event, request ID and amounts. They omit prompts, response bodies and secrets.

Use **Log in to Ultra** to run `auth login google-ai-plan --standalone` in the isolated profile's own terminal. The page checks only for an active integration in that profile's native credential table. The only exhaustion signal is an explicit monthly allowance error in a native assistant, compaction or idle record in the Ultra database. Admission and the member transcript record its timestamp in the Ultra journal so it survives removal of the native session. After verifying a reset the operator can set `google-ultra.resumed_at` in the allowance configuration to an ISO timestamp with an explicit UTC offset. Fleet continues to show the most recent exhaustion time.
