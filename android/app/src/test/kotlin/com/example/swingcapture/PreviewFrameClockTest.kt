package com.lumiaiq.MotionCapture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PreviewFrameClockTest {
    @Test
    fun usesSourceIntervalsAndIgnoresDuplicateFrames() {
        val clock = PreviewFrameClock()
        assertEquals(1000L, clock.accept(9000000000L, 1000L))
        assertNull(clock.accept(9000000000L, 1010L))
        assertEquals(1033L, clock.accept(9033333333L, 1060L))
        assertEquals(1100L, clock.accept(9100000000L, 1110L))
        assertEquals(1200L, clock.accept(0L, 1200L))
        clock.reset()
        assertEquals(1300L, clock.accept(0L, 1300L))
    }
}
