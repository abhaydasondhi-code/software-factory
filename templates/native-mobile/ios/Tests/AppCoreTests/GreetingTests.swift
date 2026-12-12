import Testing
@testable import AppCore

@Suite struct GreetingTests {
    @Test func greetsByName() {
        #expect(Greeting.forName("  Asha ") == "Hello, Asha!")
    }

    @Test func blankNameGetsPlainHello() {
        #expect(Greeting.forName("   ") == "Hello!")
    }
}
