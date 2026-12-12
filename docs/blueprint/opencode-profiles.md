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

The operator confirms credit, actual dates, account separation and vendor spending limits first. The gateway reads four files named `~/.config/starfix/<profile>.key`. Each must be a regular file owned by the operator with mode 0600. All four are checked before listening and the selected file is checked again per request.

Create `~/.config/starfix/api-allowance.json`. Replace the placeholders and repeat the allowance object for each API profile. The secretary field is the local roster key and the helper path is absolute. Set `port` to an unused loopback port. The example uses 8080.

```json
{
  "port": 8080,
  "secretary": "<secretary roster key>",
  "fleet_kick": "/absolute/path/to/fleet-kick.py",
  "claude-api-1": {
    "start": "<inclusive ISO date>",
    "reset": "<exclusive next reset date>",
    "valid_until": "<exclusive verified-through date>",
    "limit_usd": "0",
    "opening_usd": "0"
  }
}
```

`opening_usd` is the already consumed amount within this limit. Dates follow the operator's verified credit period in the configured time zone. A missing or zero limit closes the seat. A new period requires explicit confirmation of the actual credit and dates. Review the model rates in `scripts/usage/api_meter.py` against the official prices when opening a new period. The pinned release catalog supplies the standard text rates, context tiers, cache rates and model ceilings.

From the installed scripts directory, run `python3 usage/api_ledger.py init <profile>` once for each confirmed period. Initialization appends the period opening balance to the profile journal under `$FLEET_HOME/api-ledger/` (default `~/fleet-data/api-ledger/`). Repeating the command preserves an existing period. A previous period with outstanding requests must be reconciled first. Recover a missing journal from backup and verify it against provider usage before reopening a previously used account.

Start `python3 usage/api_proxy.py` as one persistent process. Select the matching profile in the member form. The client calls `POST /<profile>/v1/responses`, `/<profile>/v1/messages`, or the model's native Gemini endpoint under `/<profile>/v1beta/`. The gateway builds fresh upstream headers. Before forwarding, it reserves the model's full context at the highest input/cache rate plus its maximum output at the highest output rate. This also covers prompts continued by reference. Near the end of the period a small request may therefore be refused. Only standard local-function requests have a price. A complete response settles the reservation using native usage. A missing or incomplete usage result keeps the full reservation, including an upstream HTTP 429 without final usage. Its gateway error is distinct from a local cap refusal, which never opens an upstream connection.

Admission validates the provider's native request before reserving. Each route has an explicit set of text options and local function shapes. Output limits must fit the pinned model and a request can produce one text candidate. Unsupported fields, hosted tools, ambiguous Google aliases and external authority in the request target close the request. The gateway sends the validated path and query. MIME types are case-insensitive. At clean stream EOF the gateway supplies a missing event terminator to Mini. A complete terminal usage event settles the request.

Read `usage/quota.py line --fleet` for confirmed spend, outstanding reservations and the next reset. These rows appear once allowance configuration, a profile journal or the private Ultra database exists. The subscription and profile readers share the fleet line's time limit. At 90% the account and period claim one secretary notification. The helper receives the same message and verification keyword on retry. A durable acknowledgement ends retries. A new request, including one refused at the cap, can retry an outstanding notice. At the cap or when the next reservation would exceed it the gateway returns a local 429. For a timeout, confirm the matching provider debit before running `python3 usage/api_ledger.py reconcile <profile> --cycle <start> --id <reservation> --usd <confirmed cost>`. Journal rows contain period, event, request ID and amounts. They omit prompts, response bodies and secrets.

The Ultra operator authorizes the isolated provider in its own window. The only exhaustion signal is an explicit monthly allowance error in a native assistant, compaction or idle record in the Ultra database. Admission and the member transcript record its timestamp in the Ultra journal so it survives removal of the native session. After verifying a reset the operator can set `google-ultra.resumed_at` in the allowance configuration to an ISO timestamp with an explicit UTC offset. Fleet continues to show the most recent exhaustion time.
