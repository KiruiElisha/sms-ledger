package com.smsledger.app

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class UpdaterTest {
    @Test
    fun `the build number is the version, so 0_1_100 is newer than 0_1_99`() {
        assertEquals(99L, Updater.codeOf("android-v0.1.99"))
        assertEquals(100L, Updater.codeOf("android-v0.1.100"))
    }

    @Test
    fun `a release of anything else is never taken for the app`() {
        listOf("v0.1.15", "android-v0.1", "android-v0.1.15-beta", "bridge-v0.1.15", "").forEach {
            assertNull(it, Updater.codeOf(it))
        }
    }
}
