#!/usr/bin/python

# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

import contextvars
import json
import logging
import os
import uuid
from difflib import SequenceMatcher

import vcr
import vcr.stubs.httpx_stubs

logging.getLogger("vcr").setLevel(logging.ERROR)


# Cassette bodies are stored as plain JSON strings (see clean_response) for
# human-readable, diffable fixtures. httpx.ByteStream requires bytes, so
# encode the body back to bytes before vcrpy reconstructs the response for
# playback; without this, replay raises a TypeError deep in httpx's async
# body reader.
_original_deserialize_response = vcr.stubs.httpx_stubs._deserialize_response


def patched_deserialize_response(vcr_response, httpx_module):
    body = vcr_response.get("body", {}).get("string")
    if isinstance(body, str):
        vcr_response["body"]["string"] = body.encode("utf-8")
    return _original_deserialize_response(vcr_response, httpx_module)


use_vcr = os.getenv("USE_VCR", "False").lower() == "true"
if use_vcr:
    vcr.stubs.httpx_stubs._deserialize_response = patched_deserialize_response


# Cassette is LLM chat only. MCP streamable-HTTP (httpx2) reconnects while
# the cassette context is still open; those POSTs must hit mcp:8011, not
# raise CannotOverwriteExistingCassetteException.
_LLM_URI_MARKERS = ("/chat/completions", "/v1/messages")


def keep_llm_requests(request):
    """Drop non-LLM requests so vcrpy sends them to the real server."""
    uri = getattr(request, "uri", "") or ""
    if any(marker in uri for marker in _LLM_URI_MARKERS):
        return request
    if "vcr.local" in uri:
        return request
    return None


def normalize_body(request):
    try:
        if request.body:
            encoding = "utf-8"
            if hasattr(request.body, "decode"):
                data = json.loads(request.body.decode(encoding))
            else:
                data = json.loads(request.body)
            request.body = json.dumps(data, sort_keys=True).encode(encoding)
            request.headers = {}
            request.uri = "https://vcr.local/"
            request.method = "POST"
    except Exception:
        pass
    return request


def clean_response(response):
    status_code = response.get("status", {}).get("code")
    if status_code is not None and not (200 <= int(status_code) < 300):
        logging.warning("VCR: not recording response (HTTP %s)", status_code)
        return None

    response["headers"] = {}
    try:
        body = response.get("body", {}).get("string")
        if isinstance(body, bytes):
            body = body.decode("utf-8")

        data = json.loads(body)

        if isinstance(data, dict) and "error" in data and "choices" not in data:
            logging.warning(
                "VCR: not recording response (provider error payload)"
            )
            return None
        # id/created are required by the openai response schema, so they are
        # normalized to fixed values instead of removed, keeping fixtures
        # deterministic without failing response validation on replay.
        if "id" in data:
            data["id"] = "chatcmpl-fixture"
        if "created" in data:
            data["created"] = 0
        for key in [
            "system_fingerprint",
            "prompt_filter_results",
            "service_tier",
        ]:
            data.pop(key, None)

        for choice in data.get("choices", []):
            choice.pop("provider_specific_fields", None)
            message = choice.get("message", {})
            message.pop("provider_specific_fields", None)
            message.pop("annotations", None)

        response["body"]["string"] = json.dumps(data, sort_keys=True)
    except Exception:
        pass
    return response


# When MCP is enabled, tool schemas and tool-result messages are wrapped
# differently than the built-in tools, so the request body sent to the LLM
# differs slightly to the recorded request. Exact body matching then misses the
# cassette. This threshold controls how close a recorded request must be to
# live one for it to be a match. 1.0 == exact; lower == fuzzier.
VCR_MATCH_THRESHOLD = float(os.getenv("VCR_MATCH_THRESHOLD", "0.85"))


def _parse_body(request):
    """Parse a request body into a dict, or None if it isn't JSON."""
    body = getattr(request, "body", None)
    if body is None:
        return None
    if hasattr(body, "decode"):
        try:
            body = body.decode("utf-8")
        except Exception:
            return None
    try:
        return json.loads(body)
    except Exception:
        return None


def _system_content(messages):
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "system":
            return msg.get("content") or ""
    return ""


def _user_contents(messages):
    """User texts in order. Workshop ages (9/11/15) are 0.95+ similar."""
    texts = []
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "user":
            texts.append(_stringify(msg.get("content") or ""))
    return texts


def _normalize_message(msg):
    """Drop live-only fields that would otherwise fail a cassette hit.

    Tool-call ids are minted per LLM response, and LangChain rewrites
    assistant content as ``null`` vs a short string. After the first
    completion those diffs dominate the last-message score (weight 0.6)
    and drop duplicate follow-up rows below the 0.85 threshold.
    """
    if not isinstance(msg, dict):
        return msg
    role = msg.get("role")
    if role == "tool":
        return {"role": "tool", "content": "<tool-result>"}
    if role == "assistant" and (msg.get("tool_calls") or msg.get("function_call")):
        calls = []
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            fn = tc.get("function") or {}
            calls.append(
                {
                    "type": "function",
                    "function": {
                        "name": fn.get("name"),
                        "arguments": fn.get("arguments"),
                    },
                }
            )
        return {
            "role": "assistant",
            "content": "<tool-call>",
            "tool_calls": calls,
        }
    return msg


def _stringify(value):
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, sort_keys=True)
    except Exception:
        return str(value)


def body_similarity(r1, r2):
    """Return a similarity score in [0, 1] between two LLM request bodies.

      * requests with a different number of messages never match (score 0),
        which prevents replaying an earlier turn's response;
      * the newest message is weighted most heavily, since that is what
        actually changes between otherwise-identical requests.

    Falls back to a whole-body ratio when either body isn't JSON with a
    ``messages`` list (e.g. embeddings or other endpoints).
    """
    d1 = _parse_body(r1)
    d2 = _parse_body(r2)

    m1 = d1.get("messages") if isinstance(d1, dict) else None
    m2 = d2.get("messages") if isinstance(d2, dict) else None

    if not isinstance(m1, list) or not isinstance(m2, list):
        # Whole-body fallback for non-chat requests.
        return SequenceMatcher(None, _stringify(d1), _stringify(d2)).ratio()

    if len(m1) != len(m2):
        return 0.0

    if not m1:
        return 1.0

    # Runaway-agent cassette rows share the loadgen user text but a
    # different system prompt. Last-message weighting would still clear
    # 0.85 on turn 1 and then miss the follow-up.
    sys1, sys2 = _system_content(m1), _system_content(m2)
    if (sys1 or sys2) and SequenceMatcher(None, sys1, sys2).ratio() < 0.95:
        return 0.0

    # Age workshop prompts differ by a digit and still clear 0.85. Tool
    # results are normalized to <tool-result>, so turn 2 would steal too.
    if _user_contents(m1) != _user_contents(m2):
        return 0.0

    n1 = [_normalize_message(m) for m in m1]
    n2 = [_normalize_message(m) for m in m2]

    full_ratio = SequenceMatcher(None, _stringify(n1), _stringify(n2)).ratio()
    last_ratio = SequenceMatcher(
        None, _stringify(n1[-1]), _stringify(n2[-1])
    ).ratio()
    # Adding more weight to the recent message
    return 0.4 * full_ratio + 0.6 * last_ratio


def similar_body_matcher(r1, r2):
    """Fuzzy, turn-aware body matcher for VCR.

    Requests match when identical or when their similarity meets
    VCR_MATCH_THRESHOLD, letting the agent replay a recorded LLM response even
    when the live request differs slightly (e.g. MCP-wrapped tool results).
    """
    score = body_similarity(r1, r2)
    if score >= VCR_MATCH_THRESHOLD:
        return
    raise AssertionError(
        f"request bodies differ beyond threshold "
        f"(score={score:.4f} < {VCR_MATCH_THRESHOLD:.4f})"
    )


_CASSETTE_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "fixtures", "vcr_cassettes"
)

# once: replay an existing cassette; never record a live LLM call. A miss
# raises instead of hitting LLM_BASE_URL (cost). First-time cassette
# creation still records if the file is absent (local fixture authoring).
# Host recording only: VCR_RECORD_MODE=new_episodes (never set in k8s).
VCR = vcr.VCR(
    cassette_library_dir=os.getenv("VCR_CASSETTE_DIR", _CASSETTE_DIR),
    record_mode=os.getenv("VCR_RECORD_MODE", "once"),
    serializer="yaml",
    path_transformer=vcr.VCR.ensure_suffix(".yaml"),
    filter_headers=["authorization", "x-api-key", "api-key"],
    match_on=["similar_body"],
    ignore_localhost=True,
    ignore_hosts=["mcp", "frontend", "frontend-proxy", "flagd", "llm"],
    before_record_request=[keep_llm_requests, normalize_body],
    before_record_response=clean_response,
    decode_compressed_response=True,
)
VCR.register_matcher("similar_body", similar_body_matcher)

# play_counts survive on vcrpy's cached Cassette. They must be isolated
# per /prompt: loadgen + chatbot retry overlap, and a shared Counter lets
# one prompt consume the matching follow-up row so the next 301s.
_vcr_prompt_id = contextvars.ContextVar("vcr_prompt_id", default=None)
_MAX_PROMPT_PLAY_COUNTS = 64


def begin_vcr_prompt():
    """Start a /prompt so cassette rows can replay again.

    Call once per agent ``/prompt`` (or equivalent) before the first LLM
    HTTP call. Within that prompt, already-played rows stay skipped so
    turn 2 cannot reuse turn 1's response. Other in-flight prompts keep
    their own counts.
    """
    _vcr_prompt_id.set(uuid.uuid4().hex)


def _is_chat_request(request):
    body = _parse_body(request)
    messages = body.get("messages") if isinstance(body, dict) else None
    return isinstance(messages, list)


def _is_telemetry_request(request):
    uri = getattr(request, "uri", "") or ""
    if any(
        marker in uri
        for marker in ("/v1/traces", "/v1/logs", "/v1/metrics", "/mcp")
    ):
        return True
    if keep_llm_requests(request) is None:
        return True
    return not _is_chat_request(request)


def _play_counts_for(cassette):
    """Per-prompt row usage on the cached cassette object."""
    pid = _vcr_prompt_id.get() or "_none"
    by_prompt = getattr(cassette, "_splunk_play_by_prompt", None)
    order = getattr(cassette, "_splunk_play_order", None)
    if by_prompt is None:
        by_prompt = {}
        order = []
        cassette._splunk_play_by_prompt = by_prompt
        cassette._splunk_play_order = order
    counts = by_prompt.get(pid)
    n = len(cassette.requests)
    if counts is None:
        counts = [0] * n
        by_prompt[pid] = counts
        order.append(pid)
        while len(order) > _MAX_PROMPT_PLAY_COUNTS:
            old = order.pop(0)
            if old != pid:
                by_prompt.pop(old, None)
    elif len(counts) < n:
        counts.extend([0] * (n - len(counts)))
    return counts


# vcrpy's by default returns the FIRST recorded request that matches. With
# a fuzzy matcher several recordings may clear the threshold.
# Patch playback to instead return the CLOSEST match.
def _install_best_match_playback():
    from vcr.cassette import Cassette
    from vcr.errors import UnhandledHTTPRequestError

    def play_response(self, request):
        counts = _play_counts_for(self)
        best_idx = None
        best_score = -1.0
        best_unused_below = -1.0
        best_any = -1.0
        for idx, recorded in enumerate(self.requests):
            if _is_telemetry_request(recorded):
                continue
            try:
                score = body_similarity(recorded, request)
            except Exception:
                score = 0.0
            if score > best_any:
                best_any = score
            if counts[idx] > 0:
                continue
            if score > best_unused_below:
                best_unused_below = score
            if score >= VCR_MATCH_THRESHOLD and score > best_score:
                best_score = score
                best_idx = idx
        if best_idx is None:
            n_msgs = None
            parsed = _parse_body(request)
            if isinstance(parsed, dict) and isinstance(parsed.get("messages"), list):
                n_msgs = len(parsed["messages"])
            logging.warning(
                "VCR miss: no unused row >= %.4f (best unused=%.4f, "
                "best any=%.4f, messages=%s)",
                VCR_MATCH_THRESHOLD,
                best_unused_below,
                best_any,
                n_msgs,
            )
            raise UnhandledHTTPRequestError(
                f"No unplayed cassette request within threshold "
                f"({VCR_MATCH_THRESHOLD:.4f}) for {request}"
            )
        counts[best_idx] += 1
        logging.info(
            "VCR best-match playback: entry %d (score=%.4f)",
            best_idx,
            best_score,
        )
        return self.responses[best_idx]

    Cassette.play_response = play_response


# Always patch playback so import order vs USE_VCR cannot skip the reset.
try:
    _install_best_match_playback()
except Exception as e:
    logging.error("Could not install best-match VCR playback: %s", e)
