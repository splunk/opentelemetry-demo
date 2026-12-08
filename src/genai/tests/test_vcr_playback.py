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

from genai.patch_vcr import VCR, begin_vcr_prompt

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


if __name__ == "__main__":
    unittest.main()
