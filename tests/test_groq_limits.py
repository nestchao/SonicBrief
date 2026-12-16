"""Run with: .venv\\Scripts\\python.exe -m unittest tests.test_groq_limits"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

import groq_limits  # noqa: E402

ASH_MESSAGE = (
    "Rate limit reached for model `whisper-large-v3-turbo` in organization `org_01abc` "
    "service tier `on_demand` on seconds of audio per hour (ASH): Limit 1800, Used 1750, "
    "Requested 1200. Please try again in 38m12.5s. Need more tokens? Upgrade to Dev Tier today."
)


class ParseTests(unittest.TestCase):
    def test_reads_hourly_audio_limit(self):
        info = groq_limits.parse_rate_limit(ASH_MESSAGE)
        self.assertEqual(info.kind, "ash")
        self.assertEqual((info.limit, info.used, info.requested), (1800, 1750, 1200))
        self.assertAlmostEqual(info.wait_seconds, 38 * 60 + 12.5)
        self.assertFalse(info.can_never_fit)

    def test_reads_daily_and_request_limits(self):
        self.assertEqual(groq_limits.parse_rate_limit("on seconds of audio per day (ASD): Limit 7200").kind, "asd")
        self.assertEqual(groq_limits.parse_rate_limit("on requests per day (RPD): Limit 100").kind, "rpd")
        self.assertEqual(groq_limits.parse_rate_limit("on requests per minute (RPM): Limit 10").kind, "rpm")

    def test_durations(self):
        self.assertAlmostEqual(groq_limits.parse_duration("1h2m3s"), 3723)
        self.assertAlmostEqual(groq_limits.parse_duration("850ms"), 0.85)
        self.assertAlmostEqual(groq_limits.parse_duration("22.973s"), 22.973)
        self.assertIsNone(groq_limits.parse_duration("soon"))

    def test_retry_after_header_wins_when_longer(self):
        info = groq_limits.parse_rate_limit("Please try again in 5s.", retry_after="40")
        self.assertEqual(info.wait_seconds, 40)
        self.assertIsNone(groq_limits.parse_rate_limit("", retry_after="soon").wait_seconds)

    def test_unknown_message_still_parses(self):
        info = groq_limits.parse_rate_limit("<html>too many requests</html>")
        self.assertIsNone(info.kind)
        self.assertIsNone(info.wait_seconds)


class PlanTests(unittest.TestCase):
    def test_short_wait_is_taken(self):
        info = groq_limits.parse_rate_limit("requests per minute (RPM). Please try again in 6s.")
        self.assertEqual(groq_limits.plan_wait(info, 0, 0, 2.0, max_wait=900), 7.0)

    def test_wait_past_the_cap_fails_now(self):
        info = groq_limits.parse_rate_limit(ASH_MESSAGE)
        self.assertIsNone(groq_limits.plan_wait(info, 0, 0, 2.0, max_wait=900))
        self.assertIsNotNone(groq_limits.plan_wait(info, 0, 0, 2.0, max_wait=3600))

    def test_cap_counts_time_already_waited(self):
        info = groq_limits.parse_rate_limit("Please try again in 5m.")
        self.assertIsNone(groq_limits.plan_wait(info, 800, 1, 2.0, max_wait=900))

    def test_request_bigger_than_the_window_never_waits(self):
        info = groq_limits.parse_rate_limit("audio per hour (ASH): Limit 600, Used 0, Requested 1200. Please try again in 1s.")
        self.assertTrue(info.can_never_fit)
        self.assertIsNone(groq_limits.plan_wait(info, 0, 0, 2.0, max_wait=3600))

    def test_number_of_waits_is_bounded(self):
        info = groq_limits.parse_rate_limit("Please try again in 1s.")
        self.assertIsNone(groq_limits.plan_wait(info, 0, groq_limits.MAX_QUOTA_WAITS, 2.0))

    def test_missing_wait_uses_fallback(self):
        self.assertEqual(groq_limits.plan_wait(groq_limits.RateLimit(), 0, 0, 5.0, max_wait=900), 6.0)


class MessageTests(unittest.TestCase):
    def test_hourly_message_names_the_allowance_and_the_wait(self):
        text = groq_limits.describe(groq_limits.parse_rate_limit(ASH_MESSAGE))
        self.assertIn("hourly audio limit", text)
        self.assertIn("30 minutes of audio per hour", text)
        self.assertIn("about 38 minutes", text)
        self.assertIn("Local Whisper", text)

    def test_section_that_can_never_fit(self):
        info = groq_limits.parse_rate_limit("audio per hour (ASH): Limit 600, Used 0, Requested 1200.")
        self.assertIn("only allows 10 minutes per hour", groq_limits.describe(info))

    def test_generic_message(self):
        self.assertIn("rate-limiting", groq_limits.describe(groq_limits.RateLimit()))

    def test_clock(self):
        self.assertEqual(groq_limits.format_clock(272), "4:32")
        self.assertEqual(groq_limits.format_clock(3723), "1:02:03")


if __name__ == "__main__":
    unittest.main()
