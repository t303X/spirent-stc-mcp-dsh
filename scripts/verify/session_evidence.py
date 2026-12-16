"""Extract per-turn evidence from DSH session JSONL files.

Library used by ``collect.py``. Adapted from the stage-5 acceptance collector
``output/stage5-acceptance/collect_web_session_evidence.py``; only the parsing
helpers are kept, so the copy has no dependency on gitignored evidence.
"""

import json
import re

import zstandard

TESTCENTER_PERSONA = "You are a Spirent TestCenter offline network testing agent"
SENSITIVE_FIELD = re.compile(
    r"(?i)api.?key|authorization|credential|password|secret|cookie"
    r"|access.?token|refresh.?token|bearer|reasoning|thinking"
)
SENSITIVE_TEXT = re.compile(
    r"(?i)\bBearer\s+[a-z0-9._~+/=-]+|\b(?:sk|ghp|gho|opencode-go)-[a-z0-9_-]{20,}"
    r"|\b(?:api[_ -]?key|authorization|password|secret|cookie"
    r"|access[_ -]?token|refresh[_ -]?token)"
    r"""\s*["']?\s*[:=]\s*["']?[^\s"',;}]+"""
)
RATE_LIMIT = re.compile(
    r"(?i)\b429\b|rate.?limit|too many requests|quota exceeded|频控|限流"
)


def redact(value):
    if isinstance(value, dict):
        return {
            key: redact(item)
            for key, item in value.items()
            if not SENSITIVE_FIELD.search(key)
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return SENSITIVE_TEXT.sub("[redacted]", value)
    return value


def rows_from(path):
    with path.open("rb") as raw:
        with zstandard.ZstdDecompressor().stream_reader(
            raw, read_across_frames=True
        ) as stream:
            data = stream.read()
    # A writer may still be finishing the last frame.
    if not data.endswith(b"\n"):
        data = data.rpartition(b"\n")[0]
    return [json.loads(line) for line in data.splitlines() if line]


def public_text(content):
    return "\n".join(item["text"] for item in content if item.get("type") == "text")


def user_text(row):
    data = row.get("data", {})
    if row.get("type") == "user/message" and data.get("source", {}).get("kind") == "user":
        return public_text(data["content"])
    return None


def system_prompt_text(rows):
    return "\n".join(
        part["text"]
        for row in rows
        if row.get("type") == "system/message"
        for part in row.get("data", {}).get("message", {}).get("content", [])
        if part.get("type") == "text"
    )


def preset_evidence(rows):
    """Whether the TestCenter preset really ran.

    ``agentPreset`` in the session header is written at creation time and can
    stay ``standard`` after the user switches presets, so the persona text in
    the system prompt is the decisive signal. Both values are recorded; the
    caller must not treat ``agent_preset`` alone as proof.
    """
    return {
        "agent_preset": rows[0].get("agentPreset") if rows else None,
        "testcenter_persona": TESTCENTER_PERSONA in system_prompt_text(rows),
    }


def request_details(header):
    config = header.get("config", {})
    return {
        "provider": config.get("provider"),
        "model": config.get("model"),
        "reasoning_effort": config.get("reasoningEffort"),
        "available_tools": [
            tool["name"] for tool in header.get("tools", []) if "name" in tool
        ],
    }


def json_value(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def select_fields(record, fields):
    return redact({key: record[key] for key in fields if key in record})


def answer_batch(payload, prompts):
    followups = prompts[1:]
    answers = []
    for answer in payload.get("answers", []):
        recorded = select_fields(answer, ("id", "selected", "custom"))
        if isinstance(answer.get("custom"), str):
            recorded["matches_followup_verbatim"] = answer["custom"] in followups
        answers.append(recorded)
    return answers


def provider_rate_limited(event):
    failure = event.get("failure") or event.get("error") or event
    if isinstance(failure, dict):
        failure = " ".join(
            str(failure.get(key, "")) for key in ("status", "code", "message")
        )
    return bool(RATE_LIMIT.search(str(failure)))


def receipt(message, name, prompts):
    text = public_text(message.get("content", []))
    payload = json_value(text)
    result = {"is_error": message.get("isError")}
    if isinstance(payload, dict):
        fields = (
            "run_id", "xml", "docx", "test_case_json", "directory", "state", "mode", "method",
            "verdict", "params", "sanity", "error", "message", "code", "status", "retry_after",
            "plan_id", "expires_at", "lab", "parameters", "steps",
            "effective_settings", "fixed_settings",
        )
        result.update(redact({key: payload[key] for key in fields if key in payload}))
        if name == "ask_user_question":
            result.update(select_fields(payload, ("pending", "callId", "notice")))
            if "answers" in payload:
                result["answers"] = answer_batch(payload, prompts)
    elif result["is_error"]:
        result["error"] = redact(text)
    if result["is_error"]:
        result["rate_limit"] = bool(RATE_LIMIT.search(text))
    return result


def collect(rows, prompts):
    turns = {}
    calls = {}
    active_turn = None
    for row in rows:
        kind = row["type"]
        data = row.get("data", {})
        seq = row.get("seq")
        user = user_text(row)
        if kind == "turn/start":
            active_turn = data["turn"]
        turn = data.get("turn", active_turn)
        if turn is None:
            continue
        entry = turns.setdefault(turn, {
            "turn": turn,
            "prompts": [],
            "request": None,
            "calls": [],
            "assistant_visible_text": [],
            "status": "open",
            "errors": [],
            "retries": [],
            "question_replies": [],
        })
        if user in prompts:
            entry["prompts"].append(redact(user))
        elif kind == "request/header":
            entry["request"] = request_details(data["header"])
        elif kind == "tool/call":
            name = data["name"]
            call = {"seq": seq, "name": name, "call_id": data["callId"], "receipt": None}
            if name in ("skill", "ask_user_question") or name.startswith("mcp__stc__"):
                call["arguments"] = redact(json_value(data.get("arguments")))
            entry["calls"].append(call)
            calls[data["callId"]] = call
        elif kind == "tool/result":
            message = data["message"]
            call = calls.get(message.get("toolCallId"))
            if call:
                call["receipt"] = receipt(message, call["name"], prompts)
        elif kind == "user/message" and data.get("source", {}).get("kind") == "user-question-reply":
            source = data["source"]
            payload = json_value(public_text(data.get("content", [])))
            if isinstance(payload, dict) and payload.get("kind") == "answer_to_pending_question":
                entry["question_replies"].append({
                    "seq": seq,
                    "call_id": source.get("callId"),
                    "outcome": source.get("outcome"),
                    "questions": redact(payload.get("questions", [])),
                    "answers": answer_batch(payload, prompts),
                })
        elif kind == "assistant/message":
            message = data["message"]
            content = message.get("content", [])
            text = public_text(content)
            if message.get("role") == "assistant" and text:
                entry["assistant_visible_text"].append({
                    "seq": seq,
                    "text": redact(text),
                    "alongside_tool_call": any(
                        part.get("type") == "tool-call" for part in content
                    ),
                })
        elif kind == "turn/end":
            reason = data.get("reason", {})
            if isinstance(reason, dict):
                entry["status"] = reason.get("kind", "ended")
                if entry["status"] != "completed":
                    details = select_fields(reason, ("kind", "reason", "error"))
                    entry["errors"].append({"event": kind, "seq": seq, **details})
        elif kind in ("llm/retry", "llm/retry-started"):
            details = select_fields(data, (
                "retryId", "step", "provider", "mode", "policyKey",
                "retry", "maxRetries", "delayMs", "failure",
            ))
            entry["retries"].append({
                "event": kind, "seq": seq, "time": row.get("time"), **details,
            })
        elif "error" in kind or "limit" in kind:
            failure = {
                key: data[key]
                for key in ("message", "error", "code", "status", "retryAfter")
                if key in data
            }
            entry["errors"].append({"event": kind, **redact(failure)})

    output = []
    request = None
    for entry in turns.values():
        request = entry["request"] or request
        if not entry["prompts"] and not entry["question_replies"]:
            continue
        if entry["request"] is None and request is not None:
            entry["inherited_request"] = request
        failures = entry["errors"] + entry["retries"]
        entry["rate_limit_observed"] = any(map(provider_rate_limited, failures)) or any(
            bool((call["receipt"] or {}).get("rate_limit")) for call in entry["calls"]
        )
        if entry["status"] == "completed":
            eligible = [
                item["text"]
                for item in entry["assistant_visible_text"]
                if not item["alongside_tool_call"]
            ]
            entry["final_visible_text"] = eligible[-1] if eligible else None
        output.append(entry)
    return output
