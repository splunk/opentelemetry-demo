# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""User texts recorded in the VCR cassette (must match live /prompt exactly).

The demo never calls a paid LLM. Unrecorded questions miss the cassette and
``/prompt`` 500s (dummy ``local-llm.com`` 301). Loadgen ``AGENT_PROMPTS`` and
chatbot sample buttons must use these strings.

Add a workshop question by:
  1. appending the exact user text below,
  2. recording both LLM turns (tool-call + final answer) in
     ``fixtures/vcr_cassettes/*_cassette.yaml``,
  3. using the same string in loadgen and the chatbot UI.
"""

# Demo / loadgen sample questions (recorded, both LLM turns).
DEMO_PROMPTS = (
    "Show all available products in the store.",
    "What currencies are supported by the Astronomy Shop?",
    "What current promotions are available on binoculars?",
)

# Rookies Agent Observability workshop questions. Record both LLM turns
# before expecting /prompt 200s in replay-only mode.
WORKSHOP_PROMPTS = (
    "Recommend a telescope for a 9-year-old.",
    "Recommend a telescope for an 11-year-old.",
    "Recommend a telescope for a 15-year-old.",
)
