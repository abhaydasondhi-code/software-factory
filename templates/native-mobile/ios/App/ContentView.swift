import SwiftUI

struct ContentView: View {
    @State private var name = ""

    var body: some View {
        NavigationStack {
            Form {
                TextField("Your name", text: $name)
                Text(Greeting.forName(name))
                    .font(.headline)
            }
            .navigationTitle("App")
        }
    }
}

#Preview {
    ContentView()
}
