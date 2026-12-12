"""Standard text generation rates in USD per million tokens, from the pinned model catalog."""
from decimal import Decimal
from urllib.parse import urlsplit

from api_ledger import Closed, MODELS

MILLION = Decimal(10**6)
# context, maximum output, input, output, cached read, short write, long write
PRICES = {
    "google": (1048576, 65536, "1.5", "7.5", ".075", "1.5", "1.5"),
    "openai": (1050000, 128000, "2", "10", ".1", "2.5", "5"),
    "anthropic": (1000000, 128000, "4", "20", ".2", "5", "8"),
}


def tokens(value):
    if type(value) is not int or not 0 <= value <= 10**8:
        raise Closed("invalid token count")
    return value


def fields(value, allowed):
    if not isinstance(value, dict) or value.keys() - set(allowed.split()):
        raise Closed("unsupported request fields")
    return value


def google_fields(value, allowed):
    """Accept either protocol spelling for a field, never two values for it."""
    if not isinstance(value, dict):
        raise Closed("invalid Google options")
    result = {}
    for name in allowed.split():
        head, *tail = name.split("_")
        camel = head + "".join(word.capitalize() for word in tail)
        for key in {name, camel} & value.keys():
            if name in result:
                raise Closed("ambiguous Google field")
            result[name] = value[key]
    if len(result) != len(value):
        raise Closed("unsupported Google field")
    return result


def array(value):
    if not isinstance(value, list):
        raise Closed("expected array")
    return value


def bound(options, key, maximum):
    if key in options:
        value = options[key]
        if type(value) is not int or not 1 <= value <= maximum:
            raise Closed("unpriced token or candidate count")


def cache_control(options):
    if "cache_control" in options:
        cache = fields(options["cache_control"], "type ttl")
        if cache.get("type") != "ephemeral" or cache.get("ttl", "5m") not in ("5m", "1h"):
            raise Closed("unpriced cache")


def functions(tools, provider):
    for tool in array(tools):
        if provider == "generate":
            wrapper = google_fields(tool, "function_declarations")
            for declaration in array(wrapper.get("function_declarations")):
                fn = google_fields(declaration, "name description parameters parameters_json_schema response response_json_schema")
                if not isinstance(fn.get("name"), str):
                    raise Closed("invalid function declaration")
            continue
        if provider == "anthropic":
            fields(tool, "name description input_schema cache_control strict")
            if not isinstance(tool.get("input_schema"), dict):
                raise Closed("invalid local tool schema")
            cache_control(tool)
        elif provider == "openai" and isinstance(tool, dict) and tool.get("type") == "custom":
            fields(tool, "type name description format")
        else:
            fields(tool, "type name description parameters strict" if provider == "openai"
                   else "type name description parameters")
            if tool.get("type") != "function":
                raise Closed("unpriced hosted tool")
        if not isinstance(tool.get("name"), str):
            raise Closed("invalid local tool name")


def text_parts(value, types):
    if isinstance(value, str):
        return
    for block in array(value):
        fields(block, "type text annotations")
        if block.get("type") not in types or not isinstance(block.get("text"), str):
            raise Closed("unpriced content")


def google_content(content):
    msg = google_fields(content, "role parts")
    for part in array(msg.get("parts")):
        obj = google_fields(part, "text thought thought_signature function_call function_response")
        if "function_call" in obj:
            google_fields(obj["function_call"], "id name args")
        if "function_response" in obj:
            google_fields(obj["function_response"], "id name response")


def google_steps(value):
    if isinstance(value, str):
        return
    for step in array(value):
        if not isinstance(step, dict):
            raise Closed("invalid interaction input")
        kind = step.get("type")
        if kind == "text":
            text_parts([step], ("text",))
        elif kind in ("system_input", "tool_update"):
            options = google_fields(step, "type content added_tools removed_tools tools")
            if "tools" in options and "added_tools" in options:
                raise Closed("ambiguous tool update")
            for key in ("tools", "added_tools", "removed_tools"):
                functions(options.get(key, []), "interaction")
            text_parts(options.get("content", []), ("text",))
        elif kind in ("user_input", "model_output", "thought"):
            options = google_fields(step, "type id content summary signature")
            for key in ("content", "summary"):
                text_parts(options.get(key, []), ("text",))
        elif kind == "function_call":
            google_fields(step, "type id name arguments signature")
        elif kind == "function_result":
            options = google_fields(step, "type call_id name result is_error")
            text_parts(options.get("result"), ("text",))
        else:
            raise Closed("unpriced interaction input")


def google_limits(options):
    bound(options, "candidate_count", 1)
    bound(options, "max_output_tokens", PRICES["google"][1])
    if options.get("response_modalities", ["TEXT"]) != ["TEXT"]:
        raise Closed("unpriced modality")


def google_request(body, interactions):
    common = "model tools generation_config service_tier"
    keys = ("input system_instruction store stream response_modalities candidate_count" if interactions
            else "contents system_instruction")
    obj = google_fields(body, common + " " + keys)
    if obj.get("service_tier", "standard") != "standard":
        raise Closed("unpriced service tier")
    functions(obj.get("tools", []), "interaction" if interactions else "generate")
    limits = google_fields(obj.get("generation_config", {}),
                           "candidate_count response_modalities max_output_tokens temperature top_p top_k seed "
                           "stop_sequences thinking_config thinking_level thinking_summaries response_mime_type")
    google_limits(obj)
    google_limits(limits)
    if limits.get("response_mime_type", "text/plain") not in ("text/plain", "application/json"):
        raise Closed("unpriced output format")
    if "thinking_config" in limits:
        thinking = google_fields(limits["thinking_config"], "thinking_level thinking_budget include_thoughts")
        if "thinking_budget" in thinking:
            budget = thinking["thinking_budget"]
            if type(budget) is not int or not -1 <= budget <= PRICES["google"][1]:
                raise Closed("unpriced thinking budget")
    if interactions:
        google_steps(obj.get("input", []))
        text_parts(obj.get("system_instruction", []), ("text",))
    else:
        for content in array(obj.get("contents", [])):
            google_content(content)
        if "system_instruction" in obj:
            google_content(obj["system_instruction"])


def openai_request(body):
    fields(body, "model input stream store instructions tools tool_choice parallel_tool_calls reasoning text include "
           "temperature top_p max_output_tokens n service_tier prompt_cache_key prompt_cache_retention truncation")
    bound(body, "n", 1)
    bound(body, "max_output_tokens", PRICES["openai"][1])
    if (body.get("service_tier", "default") not in ("auto", "default")
            or body.get("prompt_cache_retention", "in_memory") not in ("in_memory", "30m")
            or any(item != "reasoning.encrypted_content" for item in array(body.get("include", [])))):
        raise Closed("unpriced Responses option")
    fields(body.get("reasoning", {}), "effort summary")
    text = fields(body.get("text", {}), "verbosity format")
    if "format" in text:
        fmt = fields(text["format"], "type name schema description strict")
        if fmt.get("type") not in ("text", "json_schema", "json_object"):
            raise Closed("unpriced output format")
    functions(body.get("tools", []), "openai")
    choice = body.get("tool_choice", "auto")
    if isinstance(choice, dict):
        fields(choice, "type name")
        if choice.get("type") not in ("function", "custom") or not isinstance(choice.get("name"), str):
            raise Closed("unpriced tool choice")
    elif choice not in ("auto", "required", "none"):
        raise Closed("unpriced tool choice")
    value = body.get("input", [])
    if not isinstance(value, str):
        for item in array(value):
            if not isinstance(item, dict):
                raise Closed("invalid Responses input")
            kind = item.get("type", "message")
            if kind == "message":
                fields(item, "type id role status content phase")
                text_parts(item.get("content"), ("input_text", "output_text"))
            elif kind in ("function_call", "custom_tool_call"):
                fields(item, "type id call_id name arguments input status")
            elif kind in ("function_call_output", "custom_tool_call_output"):
                fields(item, "type id call_id output status")
                text_parts(item.get("output"), ("input_text",))
            elif kind == "reasoning":
                fields(item, "type id status encrypted_content summary content")
                text_parts(item.get("summary", []), ("summary_text",))
                text_parts(item.get("content", []), ("reasoning_text",))
            else:
                raise Closed("unpriced Responses input")
    # The project's automatic tier may differ from the priced standard tier.
    body["service_tier"] = "default"


def anthropic_content(value, *, result=False):
    if isinstance(value, str):
        return
    for block in array(value):
        if not isinstance(block, dict):
            raise Closed("invalid message content")
        kind = block.get("type")
        if kind == "text":
            fields(block, "type text cache_control")
        elif kind == "tool_result" and not result:
            fields(block, "type tool_use_id content is_error cache_control")
            anthropic_content(block.get("content", []), result=True)
        elif kind == "tool_use" and not result:
            fields(block, "type id name input cache_control")
        elif kind in ("thinking", "redacted_thinking") and not result:
            fields(block, "type thinking signature data")
        else:
            raise Closed("unpriced message content")
        cache_control(block)


def anthropic_request(body):
    fields(body, "model messages system max_tokens tools tool_choice stream thinking output_config temperature "
           "top_p top_k stop_sequences metadata cache_control service_tier speed inference_geo")
    bound(body, "max_tokens", PRICES["anthropic"][1])
    if (body.get("service_tier", "auto") not in ("auto", "standard_only")
            or body.get("speed", "standard") != "standard" or body.get("inference_geo", "global") != "global"):
        raise Closed("unpriced Messages option")
    functions(body.get("tools", []), "anthropic")
    if "tool_choice" in body:
        choice = fields(body["tool_choice"], "type name disable_parallel_tool_use")
        if choice.get("type") not in ("auto", "none", "any", "tool"):
            raise Closed("unpriced tool choice")
    fields(body.get("metadata", {}), "user_id")
    output = fields(body.get("output_config", {}), "effort format")
    if "format" in output and fields(output["format"], "type schema").get("type") != "json_schema":
        raise Closed("unpriced output format")
    if "thinking" in body:
        thinking = fields(body["thinking"], "type budget_tokens display block_binding")
        if thinking.get("type") not in ("adaptive", "enabled", "disabled"):
            raise Closed("unpriced thinking mode")
        bound(thinking, "budget_tokens", body.get("max_tokens", PRICES["anthropic"][1]))
        fields(thinking.get("block_binding", {}), "prefix_mismatch_behavior")
    cache_control(body)
    anthropic_content(body.get("system", []))
    for message in array(body.get("messages", [])):
        fields(message, "role content")
        anthropic_content(message.get("content"))
    body["service_tier"] = "standard_only"


def validate(profile, target, body):
    provider, model = MODELS[profile].split("/")
    if (not target.startswith("/") or target.startswith("//") or "#" in target
            or not target.isascii() or not target.isprintable()):
        raise Closed("unmetered route")
    url = urlsplit(target)
    valid_paths = {
        "openai": ("/v1/responses",),
        "anthropic": ("/v1/messages",),
        "google": ("/v1beta/interactions", "/v1beta/models/" + model + ":generateContent",
                   "/v1beta/models/" + model + ":streamGenerateContent"),
    }
    query = {"google": ("", "alt=sse"), "openai": ("",), "anthropic": ("", "beta=true")}[provider]
    if url.scheme or url.netloc or url.path not in valid_paths[provider] or url.query not in query:
        raise Closed("unmetered route")
    if not isinstance(body, dict) or body.get("model", model if "/models/" in url.path else None) != model:
        raise Closed("unpriced model")
    if provider == "google":
        google_request(body, url.path == "/v1beta/interactions")
    elif provider == "openai":
        openai_request(body)
    else:
        anthropic_request(body)
    return provider, url.path + ("?" + url.query if url.query else "")


def rates(provider, prompt):
    values = PRICES[provider][2:]
    if provider == "openai" and prompt > 272000:
        values = ("4", "15", ".2", "5", "10")
    return tuple(map(Decimal, values))


def ceiling(provider):
    # A continuation can reference a much longer prompt than its wire body. Use
    # the model's whole context and output ceiling, including the dearest cache tier.
    context, output = PRICES[provider][:2]
    inp, out, read, short, long = rates(provider, context)
    return (context * max(inp, read, short, long) + output * out) / MILLION


def charge(provider, usage):
    if not isinstance(usage, dict):
        raise Closed("missing usage")
    short = long = cached = 0
    if provider == "google":
        if "total_input_tokens" in usage:
            prompt = tokens(usage["total_input_tokens"])
            cached = tokens(usage.get("total_cached_tokens", 0))
            output = tokens(usage["total_output_tokens"]) + tokens(usage.get("total_thought_tokens", 0))
            prompt += tokens(usage.get("total_tool_use_tokens", 0))
        else:
            prompt = tokens(usage["promptTokenCount"]) + tokens(usage.get("toolUsePromptTokenCount", 0))
            cached = tokens(usage.get("cachedContentTokenCount", 0))
            output = tokens(usage["candidatesTokenCount"]) + tokens(usage.get("thoughtsTokenCount", 0))
    else:
        prompt, output = tokens(usage["input_tokens"]), tokens(usage["output_tokens"])
        if provider == "anthropic":
            cached = tokens(usage.get("cache_read_input_tokens", 0))
            written = tokens(usage.get("cache_creation_input_tokens", 0))
            if written:
                breakdown = usage.get("cache_creation") or {}
                short = tokens(breakdown["ephemeral_5m_input_tokens"])
                long = tokens(breakdown["ephemeral_1h_input_tokens"])
                if short + long != written:
                    raise Closed("incomplete cache usage")
            prompt += cached + short + long
        else:
            details = usage.get("input_tokens_details") or {}
            cached = tokens(details.get("cached_tokens", 0))
            short = tokens(details.get("cache_write_tokens", 0))
            long = tokens(details.get("cache_write_12h_tokens", 0))
            if any(v for k, v in details.items() if k not in
                   ("cached_tokens", "cache_write_tokens", "cache_write_12h_tokens", "text_tokens")):
                raise Closed("unknown input usage")
    normal = tokens(prompt - cached - short - long)
    inp, out, read, a, b = rates(provider, prompt)
    return (normal * inp + output * out + cached * read + short * a + long * b) / MILLION


class Usage:
    """Trust terminal native events only. An incomplete stream retains its reservation."""

    def __init__(self, provider):
        self.provider = provider
        self.data = {}
        self.complete = False
        self.delta = False

    def event(self, item, name="", *, streaming=True):
        if not isinstance(item, dict):
            return
        kind = item.get("type", item.get("event_type", name))
        if self.provider == "anthropic":
            if kind == "message_start":
                self.data = dict(item["message"]["usage"])
            elif kind == "message_delta" and "output_tokens" in item.get("usage", {}):
                self.data.update(item["usage"])
                self.delta = True
            elif kind == "message_stop":
                self.complete = self.delta
            elif not streaming and kind == "message":
                self.data, self.complete = item["usage"], True
        elif self.provider == "openai":
            response = item.get("response", item)
            if (kind in ("response.completed", "response.incomplete") or not streaming) and response.get("status") in ("completed", "incomplete"):
                self.data, self.complete = response["usage"], True
        else:
            response = item.get("interaction", item)
            if (kind == "interaction.completed" or not streaming) and response.get("status") in ("completed", "requires_action", "incomplete"):
                self.data, self.complete = response["usage"], True
            if "usageMetadata" in item and (not streaming or any(c.get("finishReason") for c in item.get("candidates", []))):
                self.data, self.complete = item["usageMetadata"], True
