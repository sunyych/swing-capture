package com.lumiaiq.MotionCapture

import org.junit.Assert.*
import org.junit.Test

class SubjectWindowTest {
    private val w = SubjectWindow.bounded(.5,.5,.5)
    private val t = Torso(.5,.5,.25,listOf(20.0,40.0,190.0))

    @Test fun mapsPortraitThroughSensorAspectAndClipsEdges() {
        assertEquals(listOf(1000,750,3000,2250), w.sensorBox(4000,3000,90))
        val edge = SubjectWindow.bounded(-1.0,2.0,.5)
        assertEquals(.25,edge.x,0.0)
        assertEquals(.75,edge.y,0.0)
        assertEquals(listOf(2000,1312,4000,2812),edge.sensorBox(4000,3000,90))
        assertEquals(listOf(0,188,2000,1688),edge.sensorBox(4000,3000,270))
    }

    @Test fun waitsForLockFiltersJitterAndLimitsPan() {
        val tracker = SubjectLock()
        repeat(3) { assertEquals(w,tracker.update(w,t,1000L+it*50)) }
        assertEquals(w,tracker.update(w,t.copy(x=.54),1200))
        val next = tracker.update(w,t.copy(x=.68),1300)
        assertTrue(next.x > .5 && next.x < .55)
        assertEquals(next,tracker.update(next,t.copy(x=.68),1400))
        assertEquals(w.fraction,next.fraction,0.0)
    }

    @Test fun differentShirtAndLongOcclusionNeverReacquire() {
        val tracker = SubjectLock()
        repeat(3) { tracker.update(w,t,1000L+it*50) }
        assertEquals(w, tracker.update(w,null,1250))
        val other = t.copy(x=.66,rgb=listOf(220.0,40.0,40.0))
        assertEquals(w,tracker.update(w,other,1800))
        assertEquals(w,tracker.update(w,t.copy(x=.66),2400))
        assertTrue(tracker.status.contains("冻结"))
        assertEquals(w,tracker.update(w,t.copy(x=.66),2900))
    }

    @Test fun aLatePasserByCannotAcquireAnEmptyWindow() {
        val tracker = SubjectLock()
        tracker.update(w,null,1000)
        repeat(4) { tracker.update(w,t,3700L+it*100) }
        assertTrue(tracker.status.contains("未锁定"))
    }

    @Test fun sustainedSlowdownOnly() {
        val guard = WindowFrameGuard()
        assertFalse(guard.shouldRestore(500000,60.0,1000))
        assertFalse(guard.shouldRestore(2000000,90.0,2100))
        assertFalse(guard.shouldRestore(2000000,120.0,3200))
        assertFalse(guard.shouldRestore(3000000,110.0,3500))
        assertTrue(guard.shouldRestore(4000000,111.0,4600))
    }
}
