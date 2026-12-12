package com.factory.app.core

import org.junit.Assert.assertEquals
import org.junit.Test

class GreetingTest {
    @Test
    fun greetsByName() = assertEquals("Hello, Asha!", Greeting.forName("  Asha "))

    @Test
    fun blankNameGetsPlainHello() = assertEquals("Hello!", Greeting.forName("   "))
}
