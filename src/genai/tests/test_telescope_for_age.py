# Copyright The OpenTelemetry Authors
# SPDX-License-Identifier: Apache-2.0

"""Age-band telescope tool: 11 (and 21+) fall through to Type D."""

import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))

from shared.tools import get_telescope_for_age


def _recommend(age):
    return asyncio.run(get_telescope_for_age(age))


class TelescopeForAgeTests(unittest.TestCase):
    def test_age_9_and_10_are_type_a_explorascope(self):
        for age in (9, 10):
            result = _recommend(age)
            rec = result["recommendation"]
            self.assertEqual(result["age"], age)
            self.assertEqual(rec["type"], "A")
            self.assertEqual(rec["product_id"], "OLJCESPC7Z")
            self.assertEqual(result["matched_band"]["type"], "A")

    def test_age_11_is_type_d_optical_tube(self):
        result = _recommend(11)
        rec = result["recommendation"]
        self.assertIsNone(result["matched_band"])
        self.assertEqual(rec["type"], "D")
        self.assertEqual(rec["product_id"], "9SIQT8TOJO")
        self.assertEqual(rec["name"], "Optical Tube Assembly")
        self.assertEqual(rec["price_usd"], 3599)
        self.assertEqual(rec["picture"], "OpticalTubeAssembly.jpg")
        self.assertEqual(result["fallback"]["type"], "D")
        self.assertEqual(len(result["bands"]), 3)

    def test_age_12_and_15_are_type_b_starsense(self):
        for age in (12, 15):
            rec = _recommend(age)["recommendation"]
            self.assertEqual(rec["type"], "B")
            self.assertEqual(rec["product_id"], "66VCHSJNUP")

    def test_age_16_and_20_are_type_c_eclipsmart(self):
        for age in (16, 20):
            rec = _recommend(age)["recommendation"]
            self.assertEqual(rec["type"], "C")
            self.assertEqual(rec["product_id"], "1YMWWN1N4O")

    def test_age_21_is_type_d_fallback(self):
        rec = _recommend(21)["recommendation"]
        self.assertEqual(rec["type"], "D")
        self.assertEqual(rec["product_id"], "9SIQT8TOJO")


if __name__ == "__main__":
    unittest.main()
