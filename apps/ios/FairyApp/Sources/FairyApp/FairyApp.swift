import SwiftUI

@main
struct FairyDesktopApplication: App {
    @StateObject private var model = FairyModel()
    #if os(macOS)
    @State private var macSection: MacSection? = .conversation
    @StateObject private var petController = DesktopPetController()
    #endif

    var body: some Scene {
        #if os(macOS)
        Window("Fairy", id: "main") {
            ContentView(macSection: $macSection)
                .environmentObject(model)
                .environmentObject(petController)
        }
        .windowStyle(.titleBar)
        .windowToolbarStyle(.unifiedCompact)
        .commands { WorkspaceNavigationCommands(selection: $macSection) }
        MenuBarExtra("Fairy", systemImage: "sparkles") {
            FairyMenuBarView()
                .environmentObject(model)
                .environmentObject(petController)
        }
        .menuBarExtraStyle(.window)
        #else
        WindowGroup {
            ContentView()
                .environmentObject(model)
        }
        #endif
    }
}
