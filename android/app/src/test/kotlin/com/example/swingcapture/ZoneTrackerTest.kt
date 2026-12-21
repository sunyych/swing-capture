package com.lumiaiq.MotionCapture

import org.junit.Assert.*
import org.junit.Test

class ZoneTrackerTest {
    private val person = Occupant(.5f,.26f,listOf(30,60,80))
    private val next = person.copy(rgb=listOf(205,180,180))
    @Test fun rejectsBriefPassersAndOcclusion() {
        val tracker=ZoneTracker()
        fun sample(range: IntRange, p: Occupant?) = (range step 100).count { tracker.update(it.toLong(),p) }
        assertEquals(0,sample(0..2000,person.copy(x=.05f)))
        assertEquals(1,sample(2100..6000,person))
        assertEquals(0,sample(6100..8200,null))
        assertEquals(0,sample(8300..10500,person))
        assertEquals(0,sample(10600..12500,next))
        assertEquals(0,sample(12600..16100,person))
        assertEquals(1,sample(16200..22500,next))
        sample(22600..27000,null)
        assertEquals(1,sample(27100..32000,next))
    }
    @Test fun rejectsLowContrastAndProducesLocalHistograms() {
        assertNull(faceFeatures(IntArray(1024){110}))
        val samples=IntArray(1024){(it*97)%255}
        assertEquals(900,faceFeatures(samples)!!.sumOf { it.toInt() })
        assertArrayEquals(faceFeatures(samples),faceFeatures(samples))
    }
}
