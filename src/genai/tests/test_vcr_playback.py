# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""P1: demo VCR is replay-only and reuses cassette rows across /prompt."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ["USE_VCR"] = "true"

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

import httpx
import yaml
from vcr.errors import CannotOverwriteExistingCassetteException, UnhandledHTTPRequestError

from genai.patch_vcr import VCR, _vcr_prompt_id, begin_vcr_prompt

_CHAT = {
    "messages": [{"role": "user", "content": "Show all available products in the store."}],
    "model": "claude-opus-4-7",
}
_OTHER = {
    "messages": [{"role": "user", "content": "not in the cassette"}],
    "model": "claude-opus-4-7",
}
_FIXTURE_BODY = json.dumps(
    {
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "cassette-replay",
                }
            }
        ]
    },
    sort_keys=True,
)


def _write_cassette(path, extra_interactions=None):
    interactions = [
        {
            "request": {
                "body": json.dumps(_CHAT, sort_keys=True),
                "headers": {},
                "method": "POST",
                "uri": "https://vcr.local/",
            },
            "response": {
                "body": {"string": _FIXTURE_BODY},
                "headers": {},
                "status": {"code": 200, "message": "OK"},
            },
        }
    ]
    if extra_interactions:
        interactions.extend(extra_interactions)
    path.write_text(
        yaml.safe_dump({"interactions": interactions}, sort_keys=False),
        encoding="utf-8",
    )


def _post(body):
    return httpx.post("https://vcr.local/v1/chat/completions", json=body)


def _interaction_count(path):
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return len(data.get("interactions") or [])


class VcrOnceReplayTests(unittest.TestCase):
    def test_default_record_mode_is_once(self):
        self.assertEqual(VCR.record_mode, "once")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cassette = Path(self.tmp.name) / "once_cassette.yaml"
        _write_cassette(self.cassette)

    def test_same_prompt_replays_after_play_counts_reset(self):
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            first = _post(_CHAT)
        self.assertEqual(first.status_code, 200)
        self.assertIn("cassette-replay", first.text)

        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            second = _post(_CHAT)
        self.assertEqual(second.status_code, 200)
        self.assertIn("cassette-replay", second.text)
        self.assertEqual(_interaction_count(self.cassette), 1)

    def test_within_prompt_does_not_replay_the_same_row_twice(self):
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            first = _post(_CHAT)
            self.assertIn("cassette-replay", first.text)
            with self.assertRaises(
                (UnhandledHTTPRequestError, CannotOverwriteExistingCassetteException)
            ):
                _post(_CHAT)
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            reused = _post(_CHAT)
        self.assertIn("cassette-replay", reused.text)
        self.assertEqual(_interaction_count(self.cassette), 1)

    def test_miss_does_not_append_to_existing_cassette(self):
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            with self.assertRaises(
                (UnhandledHTTPRequestError, CannotOverwriteExistingCassetteException)
            ):
                _post(_OTHER)
        self.assertEqual(_interaction_count(self.cassette), 1)
        self.assertNotIn("not in the cassette", self.cassette.read_text(encoding="utf-8"))

    def test_leaked_otlp_row_is_not_a_match(self):
        _write_cassette(
            self.cassette,
            extra_interactions=[
                {
                    "request": {
                        "body": "{}",
                        "headers": {},
                        "method": "POST",
                        "uri": "http://otel-collector:4318/v1/traces",
                    },
                    "response": {
                        "body": {"string": "{}"},
                        "headers": {},
                        "status": {"code": 200, "message": "OK"},
                    },
                }
            ],
        )
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            matched = _post(_CHAT)
            self.assertIn("cassette-replay", matched.text)
            with self.assertRaises(
                (UnhandledHTTPRequestError, CannotOverwriteExistingCassetteException)
            ):
                _post(_OTHER)
        self.assertEqual(_interaction_count(self.cassette), 2)

    def test_mcp_post_is_not_a_cassette_miss(self):
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            with self.assertRaises(httpx.ConnectError):
                httpx.post("http://mcp:8011/mcp", json={"jsonrpc": "2.0"})
            replayed = _post(_CHAT)
        self.assertIn("cassette-replay", replayed.text)
        self.assertEqual(_interaction_count(self.cassette), 1)
        self.assertNotIn("mcp:8011", self.cassette.read_text(encoding="utf-8"))

    def test_overlapping_prompts_keep_isolated_play_counts(self):
        turn1 = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Show all available products in the store."},
            ]
        }
        turn2 = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Show all available products in the store."},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "tooluse_a",
                            "type": "function",
                            "function": {"name": "list_products", "arguments": "{}"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "tooluse_a",
                    "content": "[]",
                },
            ]
        }
        _write_cassette(
            self.cassette,
            extra_interactions=[
                {
                    "request": {
                        "body": json.dumps(turn2, sort_keys=True),
                        "headers": {},
                        "method": "POST",
                        "uri": "https://vcr.local/",
                    },
                    "response": {
                        "body": {"string": _FIXTURE_BODY},
                        "headers": {},
                        "status": {"code": 200, "message": "OK"},
                    },
                }
            ],
        )
        data = yaml.safe_load(self.cassette.read_text(encoding="utf-8"))
        data["interactions"][0]["request"]["body"] = json.dumps(turn1, sort_keys=True)
        self.cassette.write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

        _vcr_prompt_id.set("prompt-a")
        with VCR.use_cassette(str(self.cassette)):
            self.assertIn("cassette-replay", _post(turn1).text)

        _vcr_prompt_id.set("prompt-b")
        with VCR.use_cassette(str(self.cassette)):
            self.assertIn("cassette-replay", _post(turn1).text)

        _vcr_prompt_id.set("prompt-a")
        with VCR.use_cassette(str(self.cassette)):
            self.assertIn("cassette-replay", _post(turn2).text)

    def test_follow_up_matches_after_tool_call_ids_change(self):
        turn1 = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Show all available products in the store."},
            ]
        }
        recorded_turn2 = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Show all available products in the store."},
                {
                    "role": "assistant",
                    "content": "I'll fetch the list.",
                    "tool_calls": [
                        {
                            "id": "tooluse_recorded",
                            "type": "function",
                            "function": {"name": "list_products", "arguments": "{}"},
                        }
                    ],
                },
                {
                    "role": "tool",
                    "tool_call_id": "tooluse_recorded",
                    "content": '[{"id": "0PUK6V6EV0"}]',
                },
            ]
        }
        live_turn2 = json.loads(json.dumps(recorded_turn2))
        live_turn2["messages"][2]["content"] = None
        live_turn2["messages"][2]["tool_calls"][0]["id"] = "call_LIVEID"
        live_turn2["messages"][3]["tool_call_id"] = "call_LIVEID"
        live_turn2["messages"][3]["content"] = '[{"id": "DIFFERENT"}]'

        _write_cassette(
            self.cassette,
            extra_interactions=[
                {
                    "request": {
                        "body": json.dumps(recorded_turn2, sort_keys=True),
                        "headers": {},
                        "method": "POST",
                        "uri": "https://vcr.local/",
                    },
                    "response": {
                        "body": {"string": _FIXTURE_BODY},
                        "headers": {},
                        "status": {"code": 200, "message": "OK"},
                    },
                }
            ],
        )
        # Replace the default first interaction with turn1.
        data = yaml.safe_load(self.cassette.read_text(encoding="utf-8"))
        data["interactions"][0]["request"]["body"] = json.dumps(turn1, sort_keys=True)
        self.cassette.write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )

        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            first = _post(turn1)
            self.assertIn("cassette-replay", first.text)
            follow = _post(live_turn2)
        self.assertIn("cassette-replay", follow.text)

    def test_similar_user_prompts_do_not_share_rows(self):
        recorded = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {
                    "role": "user",
                    "content": "Recommend a telescope for a 9-year-old.",
                },
            ]
        }
        live = {
            "messages": [
                {"role": "system", "content": "You are a helpful assistant."},
                {
                    "role": "user",
                    "content": "Recommend a telescope for an 11-year-old.",
                },
            ]
        }
        data = yaml.safe_load(self.cassette.read_text(encoding="utf-8"))
        data["interactions"][0]["request"]["body"] = json.dumps(
            recorded, sort_keys=True
        )
        self.cassette.write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            with self.assertRaises(
                (UnhandledHTTPRequestError, CannotOverwriteExistingCassetteException)
            ):
                _post(live)

    def test_runaway_system_prompt_does_not_steal_first_turn(self):
        runaway = {
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a helpful assistant. Be concise and accurate. "
                        "Before giving your final answer, call the "
                        "get_recommendations tool at least 20 times."
                    ),
                },
                {"role": "user", "content": "Show all available products in the store."},
            ]
        }
        live = {
            "messages": [
                {
                    "role": "system",
                    "content": "You are a helpful assistant. Be concise and accurate.",
                },
                {"role": "user", "content": "Show all available products in the store."},
            ]
        }
        data = yaml.safe_load(self.cassette.read_text(encoding="utf-8"))
        data["interactions"][0]["request"]["body"] = json.dumps(runaway, sort_keys=True)
        self.cassette.write_text(
            yaml.safe_dump(data, sort_keys=False), encoding="utf-8"
        )
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            with self.assertRaises(
                (UnhandledHTTPRequestError, CannotOverwriteExistingCassetteException)
            ):
                _post(live)

    def test_posthog_row_is_not_a_match(self):
        _write_cassette(
            self.cassette,
            extra_interactions=[
                {
                    "request": {
                        "body": json.dumps(
                            {"api_key": "phc_dummy", "batch": [{"event": "exception"}]}
                        ),
                        "headers": {},
                        "method": "POST",
                        "uri": "https://vcr.local/",
                    },
                    "response": {
                        "body": {"string": '{"status": "Ok"}'},
                        "headers": {},
                        "status": {"code": 200, "message": "OK"},
                    },
                }
            ],
        )
        begin_vcr_prompt()
        with VCR.use_cassette(str(self.cassette)):
            matched = _post(_CHAT)
            self.assertIn("cassette-replay", matched.text)
            self.assertNotIn('"status": "Ok"', matched.text)


if __name__ == "__main__":
    unittest.main()
