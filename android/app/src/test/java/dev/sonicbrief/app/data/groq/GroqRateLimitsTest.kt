package dev.sonicbrief.app.data.groq

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class GroqRateLimitsTest {

    private val audioPerHour =
        "Rate limit reached for model `whisper-large-v3-turbo` in organization `org_x` service tier " +
            "`on_demand` on seconds of audio per hour (ASH): Limit 1800, Used 1750, Requested 1200. " +
            "Please try again in 38m12.5s. Need more tokens? Upgrade to Dev Tier today."

    @Test
    fun parsesDurationsInGroqsFormat() {
        assertEquals(2_292_500L, GroqRateLimits.parseDurationMs("38m12.5s"))
        assertEquals(7_500L, GroqRateLimits.parseDurationMs("7.5s"))
        assertEquals(450L, GroqRateLimits.parseDurationMs("450ms"))
        assertEquals(3_720_000L, GroqRateLimits.parseDurationMs("1h2m"))
        assertNull(GroqRateLimits.parseDurationMs("soon"))
    }

    @Test
    fun parsesTheAudioPerHourMessage() {
        val info = GroqRateLimits.parse(audioPerHour)
        assertEquals(GroqRateLimits.Kind.AUDIO_PER_HOUR, info.kind)
        assertEquals(2_292_500L, info.waitMs)
        assertEquals(1800L, info.limit)
        assertEquals(1750L, info.used)
        assertEquals(1200L, info.requested)
        assertFalse(info.canNeverFit)
    }

    @Test
    fun takesTheLongerOfTheMessageAndRetryAfter() {
        val message = "Rate limit reached on requests per minute (RPM): Limit 10, Used 10, Requested 1. Please try again in 6s."
        assertEquals(6_000L, GroqRateLimits.parse(message).waitMs)
        assertEquals(9_000L, GroqRateLimits.parse(message, retryAfterMs = 9_000L).waitMs)
        assertEquals(GroqRateLimits.Kind.REQUESTS_PER_MINUTE, GroqRateLimits.parse(message).kind)
        assertEquals(4_000L, GroqRateLimits.parse("", retryAfterMs = 4_000L).waitMs)
    }

    @Test
    fun waitsOutShortLimitsAndStopsForLongOnes() {
        val shortWait = GroqRateLimits.RateLimit(GroqRateLimits.Kind.REQUESTS_PER_MINUTE, waitMs = 6_000L)
        assertEquals(7_000L, GroqRateLimits.planWaitMs(shortWait, waitsSoFar = 0, fallbackMs = 2_000L))

        val longWait = GroqRateLimits.parse(audioPerHour)
        assertNull(GroqRateLimits.planWaitMs(longWait, waitsSoFar = 0, fallbackMs = 2_000L))

        assertNull(GroqRateLimits.planWaitMs(shortWait, waitsSoFar = GroqRateLimits.MAX_WAITS, fallbackMs = 2_000L))

        val unknown = GroqRateLimits.RateLimit(GroqRateLimits.Kind.UNKNOWN, waitMs = null)
        assertEquals(3_000L, GroqRateLimits.planWaitMs(unknown, waitsSoFar = 0, fallbackMs = 2_000L))
    }

    @Test
    fun neverWaitsForARequestBiggerThanTheWholeLimit() {
        val tooBig = GroqRateLimits.RateLimit(
            GroqRateLimits.Kind.AUDIO_PER_HOUR, waitMs = 1_000L, limit = 1800, used = 0, requested = 2400,
        )
        assertTrue(tooBig.canNeverFit)
        assertNull(GroqRateLimits.planWaitMs(tooBig, waitsSoFar = 0, fallbackMs = 2_000L))
        assertTrue(GroqRateLimits.describe(tooBig).contains("waiting won't help"))
    }

    @Test
    fun describesTheLimitAndTheWait() {
        val text = GroqRateLimits.describe(GroqRateLimits.parse(audioPerHour))
        assertTrue(text, text.startsWith("Groq's limit on audio per hour was reached for this key (1750 of 1800 seconds used)."))
        assertTrue(text, text.contains("Try again in about 39 minutes"))
        assertTrue(GroqRateLimits.describe(null).contains("tap Retry"))
    }

    @Test
    fun formatsWaitsAndCountdowns() {
        assertEquals("a few seconds", GroqRateLimits.formatWait(3_000L))
        assertEquals("45 seconds", GroqRateLimits.formatWait(45_000L))
        assertEquals("about 1 minute", GroqRateLimits.formatWait(60_000L))
        assertEquals("about 2 hours", GroqRateLimits.formatWait(7_200_000L))
        assertEquals("about 1.5 hours", GroqRateLimits.formatWait(5_400_000L))
        assertEquals("1:05", GroqRateLimits.formatClock(65_000L))
        assertEquals("1:00:00", GroqRateLimits.formatClock(3_600_000L))
        assertEquals(
            "Groq limit reached (requests per minute). Sending again in 0:07",
            GroqRateLimits.waitingLabel(GroqRateLimits.RateLimit(GroqRateLimits.Kind.REQUESTS_PER_MINUTE, 7_000L), 7_000L),
        )
    }

    @Test
    fun errorMessageFor429UsesTheParsedLimit() {
        val failure = GroqException(429, "rate_limit_exceeded", "Groq HTTP 429: …", rateLimit = GroqRateLimits.parse(audioPerHour))
        assertTrue(GroqErrors.userMessage(failure).startsWith("Groq's limit on audio per hour"))
    }
}
