package com.factory.app.core

/** Pure logic lives in core/ (no Android imports) so JVM unit tests cover it quickly. */
object Greeting {
    fun forName(name: String): String {
        val trimmed = name.trim()
        return if (trimmed.isEmpty()) "Hello!" else "Hello, $trimmed!"
    }
}
