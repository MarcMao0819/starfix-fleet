import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_ledger import API, Closed, MODELS, initialize, snapshot, today
from api_meter import PRICES, ceiling, validate
from api_proxy import Gateway


class Upstream(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.tiers.append(body.get("service_tier"))
        self.server.paths.append(self.path)
        if self.server.mode == "timeout":
            time.sleep(.25)
            return
        if self.server.mode in ("stream", "partial", "final-at-eof", "mixed-sse"):
            self.send_response(200)
            self.send_header("Content-Type", "Text/Event-Stream; charset=utf-8" if self.server.mode == "mixed-sse" else "text/event-stream")
            self.end_headers()
            if "interactions" in self.path:
                events = [dict(type="interaction.completed", interaction=dict(status="requires_action",
                               usage=dict(total_input_tokens=10, total_output_tokens=4, total_thought_tokens=2)))]
            elif "responses" in self.path:
                events = [dict(type="response.completed", response=dict(status="completed",
                               usage=dict(input_tokens=10, output_tokens=4, input_tokens_details=dict(cache_write_tokens=4))))]
            else:
                events = [dict(type="message_start", message=dict(usage=dict(input_tokens=10, output_tokens=0))),
                          dict(type="message_delta", usage=dict(output_tokens=4)), dict(type="message_stop")]
            if self.server.mode == "partial":
                events = events[:-1]
            for i, event in enumerate(events):
                end = b"\n\n"
                if self.server.mode == "final-at-eof" and i == len(events) - 1:
                    end = b"\n" if "messages" in self.path else b""
                self.wfile.write(b"data: " + json.dumps(event).encode() + end)
            return
        self.send_response(429 if self.server.mode == "limit" else 200)
        self.send_header("Content-Type", "Application/JSON; charset=utf-8" if self.server.mode == "mixed-json" else "application/json")
        self.end_headers()
        if "interactions" in self.path:
            body = dict(status="completed", usage=dict(total_input_tokens=10, total_output_tokens=4))
        elif "/models/" in self.path:
            body = dict(usageMetadata=dict(promptTokenCount=10, candidatesTokenCount=4))
        elif "messages" in self.path:
            body = dict(type="message", usage=dict(input_tokens=10, output_tokens=4))
        else:
            body = dict(status="completed", usage=dict(input_tokens=10, output_tokens=4))
        self.wfile.write(json.dumps(body).encode())


class MeteredSeats(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.config = self.home / "api-allowance.json"
        self.root = self.home / "ledger"
        self.spec = dict(ledger_bindings={}, start=today().isoformat(), reset=(today()+timedelta(days=10)).isoformat(),
                         valid_until=(today()+timedelta(days=5)).isoformat(), limit_usd="100", opening_usd="0")
        self.config.write_text(json.dumps({p: self.spec for p in API}))
        for profile in API:
            key = self.home / (profile + ".key")
            key.write_text("fixture")
            key.chmod(0o600)
            initialize(profile, self.config, self.root)
        up = self.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        up.paths = []
        up.tiers = []
        up.mode = "ok"
        self.alerts = []
        self.gateway = Gateway(0, self.config, self.root,
                               connect=lambda _: http.client.HTTPConnection(*up.server_address, timeout=.12),
                               alert=lambda p, c: self.alerts.append((p, c)))
        for server in (up, self.gateway):
            thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
            thread.start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def call(self, profile, *, path=None, **extra):
        provider, model = MODELS[profile].split("/")
        route = {"google": "v1beta/interactions", "openai": "v1/responses", "anthropic": "v1/messages"}[provider]
        connection = http.client.HTTPConnection(*self.gateway.server_address)
        try:
            connection.request("POST", path or "/" + profile + "/" + route, json.dumps(dict(model=model, **extra)),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            self.last_body = response.read()
            return response.status
        finally:
            connection.close()

    def limit(self, profile, amount):
        data = json.loads(self.config.read_bytes())
        data[profile]["limit_usd"] = str(amount)
        self.config.write_text(json.dumps(data))

    def balances(self, profile):
        return snapshot(profile, self.config, self.root)[:2]

    def test_three_native_usages_and_two_claude_accounts(self):
        for p, usd in zip(API, (".000045", ".00006", ".00012", ".00012")):
            self.assertEqual(self.call(p), 200)
            self.assertEqual(self.balances(p), (Decimal(usd), 0))
        self.assertEqual(self.call("claude-api-2"), 200)
        self.assertEqual(self.balances("claude-api-1"), (Decimal(".00012"), 0))

    def test_managed_switches_are_checked_again_before_forwarding(self):
        config = json.loads(self.config.read_bytes())
        first, second = API[:2]
        config[first]["enabled"] = True
        config[second]["enabled"] = False
        config[API[-1]]["enabled"] = False
        self.config.write_text(json.dumps(config))
        self.gateway.managed = True
        self.assertEqual(self.call(first), 200)
        self.assertEqual(self.call(second), 429)
        self.assertEqual(self.call(API[-1]), 429)
        with self.assertRaises(Closed):
            snapshot(API[-1], self.config, self.root)
        config[first]["enabled"] = False
        config[second]["enabled"] = True
        self.config.write_text(json.dumps(config))
        self.assertEqual(self.call(first), 429)
        self.assertEqual(self.call(second), 200)
        self.assertEqual(len(self.up.paths), 2)

    def test_mixed_profiles_route_manual_traffic_and_block_disabled_seats(self):
        config = json.loads(self.config.read_bytes())
        config[API[0]]["enabled"] = True
        config[API[1]]["enabled"] = False
        self.config.write_text(json.dumps(config))
        self.assertEqual(self.call(API[2]), 200)
        self.assertEqual(self.call(API[0]), 429)
        self.assertEqual(self.call(API[1]), 429)
        self.gateway.managed = True
        self.assertEqual(self.call(API[2]), 200)
        self.assertEqual(self.call(API[0]), 200)
        self.assertEqual(self.call(API[1]), 429)

    def test_terminal_sse_events_and_missing_final_usage(self):
        self.up.mode = "stream"
        for p, usd in zip(API, (".000060", ".000062", ".00012", ".00012")):
            self.assertEqual(self.call(p), 200)
            self.assertEqual(self.balances(p), (Decimal(usd), 0))
        self.up.mode = "partial"
        self.assertEqual(self.call("claude-api-1"), 200)
        self.assertEqual(self.balances("claude-api-1"), (Decimal(".00012"), ceiling("anthropic")))

    def test_response_mime_and_eof_delimited_terminal_event(self):
        for mode in ("mixed-json", "mixed-sse", "final-at-eof"):
            self.up.mode = mode
            for profile in ("gemini-api", "openai-api", "claude-api-1"):
                with self.subTest(mode=mode, profile=profile):
                    before, _ = self.balances(profile)
                    self.assertEqual(self.call(profile), 200)
                    if mode == "final-at-eof":
                        self.assertTrue(self.last_body.endswith(b"\n\n"))
                    after, held = self.balances(profile)
                    self.assertGreater(after, before)
                    self.assertEqual(held, 0)

    def test_only_origin_form_paths_can_reserve_or_reach_the_upstream(self):
        profile = "openai-api"
        model = MODELS[profile].split("/")[1]
        journal = self.root / (profile + ".jsonl")
        before = journal.read_bytes()
        for target in ("//fixture.invalid/v1/responses", "///v1/responses", "https://fixture.invalid/v1/responses"):
            with self.subTest(target=target), self.assertRaises(Closed):
                validate(profile, target, dict(model=model))
        for path in ("/openai-api//fixture.invalid/v1/responses", "//openai-api/v1/responses"):
            with self.subTest(path=path):
                self.assertEqual(self.call(profile, path=path), 429)
        self.assertEqual(journal.read_bytes(), before)
        self.assertEqual(self.up.paths, [])
        self.assertEqual(self.call(profile, path="/openai-api/v1/responses?"), 200)
        self.assertEqual(self.up.paths, ["/v1/responses"])

    def test_google_accepts_only_one_text_candidate_and_local_functions(self):
        p = "gemini-api"
        model = MODELS[p].split("/")[1]
        generate = "/v1beta/models/" + model + ":generateContent"
        interact = "/v1beta/interactions"
        fn = dict(type="function", name="local", parameters={"type": "object"})
        invalid = [(generate, {"generationConfig": {}, "generation_config": {}}),
                   (generate, {"generation_config": {"response_modalities": ["IMAGE"]}}),
                   (interact, {"response_modalities": ["AUDIO"]}),
                   (interact, {"responseModalities": []}),
                   (generate, {"generationConfig": {"candidateCount": True}}),
                   (interact, {"generation_config": {"candidate_count": 2}}),
                   (generate, {"generationConfig": {"candidateCount": 1, "candidate_count": 1}}),
                   (generate, {"tools": [fn]}), (interact, {"tools": [{"functionDeclarations": []}]}),
                   (interact, {"input": [{"type": "system_input", "added_tools": [], "tools": [fn]}]})]
        for key in ("googleSearch", "google_search", "code_execution", "url_context"):
            for route in (generate, interact):
                invalid.append((route, {"tools": [dict(fn, **{key: {}})]}))
        for route, settings in invalid:
            with self.subTest(route=route, fields=settings):
                self.assertEqual(self.call(p, path="/" + p + route, **settings), 429)
        self.assertFalse(self.up.paths)
        for configuration, field in (("generationConfig", "responseModalities"), ("generation_config", "response_modalities")):
            self.assertEqual(self.call(p, path="/" + p + generate, tools=[{"functionDeclarations": [{"name": "local"}]}],
                                       **{configuration: {field: ["TEXT"]}}), 200)
        self.assertEqual(self.call(p, response_modalities=["TEXT"], tools=[fn]), 200)

    def test_standard_text_prices_bound_output_and_exclude_hosted_services(self):
        cases = {
            "gemini-api": [dict(generation_config=dict(max_output_tokens=PRICES["google"][1]+1)),
                           dict(generation_config=dict(video_config={})), dict(agent="fixture")],
            "openai-api": [dict(max_output_tokens=PRICES["openai"][1]+1), dict(max_output_tokens=True),
                           dict(service_tier="priority"), dict(n=2), dict(modalities=["audio"]),
                           dict(tools=[dict(type="function", name="local", web_search={})]),
                           dict(input=[dict(type="message", content=[dict(type="input_audio")])]),
                           dict(prompt={"id": "fixture"})],
            "claude-api-1": [dict(max_tokens=PRICES["anthropic"][1]+1), dict(max_tokens=0),
                             dict(speed="fast"), dict(inference_geo="regional"), dict(n=2),
                             dict(tools=[dict(name="local", input_schema={}, server_tool_use={})]),
                             dict(mcp_servers=[{}]), dict(output_config={"task_budget": {"type": "tokens"}})],
        }
        for profile, bodies in cases.items():
            for body in bodies:
                with self.subTest(profile=profile, fields=body):
                    self.assertEqual(self.call(profile, **body), 429)
            self.assertEqual(self.balances(profile), (0, 0))
        self.assertEqual(self.up.paths, [])

    def test_text_and_local_function_continuations_keep_native_usage(self):
        schema = {"type": "object", "properties": {"text": {"type": "string"}}}
        args = {"text": "sample"}
        fn = dict(name="local", description="fixture", parameters=schema)
        parts = [dict(type="text", text="done")]
        self.assertEqual(self.call("gemini-api", tools=[dict(type="function", **fn)],
                                   input=[dict(type="system_input", added_tools=[dict(type="function", **fn)]),
                                          dict(type="function_call", name="local", id="call", arguments=args),
                                          dict(type="function_result", call_id="call", result=parts)],
                                   generation_config={"max_output_tokens": 32}), 200)
        self.assertEqual(self.call("openai-api", tools=[dict(type="function", **fn)],
                                   input=[dict(type="function_call", name="local", call_id="call", arguments="{}"),
                                          dict(type="function_call_output", call_id="call", output="done")],
                                   max_output_tokens=32, service_tier="auto"), 200)
        self.assertEqual(self.call("claude-api-1", path="/claude-api-1/v1/messages?beta=true",
                                   tools=[dict(name="local", input_schema=schema)],
                                   messages=[dict(role="assistant", content=[dict(type="tool_use", name="local", id="call", input=args)]),
                                             dict(role="user", content=[dict(type="tool_result", tool_use_id="call", content=parts)])],
                                   max_tokens=32), 200)
        self.assertEqual(self.up.paths, ["/v1beta/interactions", "/v1/responses", "/v1/messages?beta=true"])
        self.assertEqual(self.up.tiers, [None, "default", "standard_only"])

    def test_concurrent_reservation_exact_cap_and_timeout(self):
        p = "openai-api"
        cap = ceiling("openai")
        self.limit(p, cap)
        self.up.mode = "timeout"
        replies = []
        threads = [threading.Thread(target=lambda: replies.append(self.call(p))) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(replies), [429, 502])
        self.assertEqual(self.balances(p), (0, cap))
        self.assertEqual(self.call(p), 429)
        self.assertEqual(len(self.up.paths), 1)
        self.assertEqual(len(self.alerts), 1)

    def test_single_warning_and_request_exceeding_remaining_limit(self):
        p = "claude-api-1"
        self.limit(p, ceiling("anthropic") + Decimal(".01"))
        self.assertEqual(self.call(p), 200)
        self.assertEqual(self.call(p), 200)
        self.assertEqual(len(self.alerts), 1)
        self.limit(p, ceiling("anthropic"))
        self.assertEqual(self.call(p), 429)
        self.assertEqual(len(self.up.paths), 2)

    def test_failed_alert_is_pending_across_restart_and_retried_before_cap_refusal(self):
        p = "openai-api"
        self.limit(p, ceiling("openai"))
        self.up.mode = "timeout"
        self.gateway.alert = lambda *_: (_ for _ in ()).throw(OSError("offline"))
        self.assertEqual(self.call(p), 502)
        self.gateway.alert = lambda *args: self.alerts.append(args)
        self.assertEqual(self.call(p), 429)
        self.assertEqual(self.call(p), 429)
        self.assertEqual(len(self.alerts), 1)

    def test_unavailable_state_and_no_fallback(self):
        p = "gemini-api"
        journal = self.root / (p + ".jsonl")
        journal.write_text("broken")
        self.assertEqual(self.call(p), 429)
        journal.unlink()
        self.assertEqual(self.call(p), 429)
        self.config.unlink()
        self.assertEqual(self.call("openai-api"), 429)
        self.assertEqual(self.up.paths, [])

    def test_expiry_and_key_permissions(self):
        p = "claude-api-2"
        with patch("api_ledger.today", return_value=today()+timedelta(days=6)):
            self.assertEqual(self.call(p), 429)
        with patch("api_ledger.today", return_value=today()+timedelta(days=10)):
            future = dict(self.spec, start=today().isoformat(), reset=(today()+timedelta(days=20)).isoformat(),
                          valid_until=(today()+timedelta(days=5)).isoformat())
            self.config.write_text(json.dumps({p: future}))
            self.assertEqual(self.call(p), 429)
        key = self.home / (p + ".key")
        with patch("api_proxy.os.getuid", return_value=os.getuid()+1), self.assertRaises(Closed):
            Gateway(0, self.config, self.root)
        key.chmod(0o644)
        with self.assertRaises(Closed):
            Gateway(0, self.config, self.root)
        self.assertEqual(self.call(p), 429)
        self.assertEqual(self.up.paths, [])

    def test_upstream_rate_limit_and_unsupported_tools(self):
        self.up.mode = "limit"
        self.assertEqual(self.call("openai-api"), 429)
        self.assertEqual(json.loads(self.last_body)["error"]["type"], "gateway_error")
        self.assertEqual(self.balances("openai-api"), (0, ceiling("openai")))
        self.assertEqual(self.call("openai-api", tools=[dict(type="web_search")]), 429)
        self.assertEqual(len(self.up.paths), 1)
        self.assertEqual(json.loads(self.last_body)["error"]["type"], "local_allowance")
