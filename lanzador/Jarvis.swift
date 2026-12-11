// Jarvis.app: abre Jarvis sin ventana de Terminal.
// Se queda vivo (sin icono en el Dock) mientras Jarvis funciona: así macOS atribuye a «Jarvis» los permisos de
// micrófono, pantalla, accesibilidad y automatización, como antes hacía con Terminal. Si lo abres otra vez,
// trae la ventana de Jarvis delante. Compilar: lanzador/construir.sh
import Cocoa

final class Lanzador: NSObject, NSApplicationDelegate {
    private var jarvis: Process?

    func applicationDidFinishLaunching(_ notification: Notification) {
        guard let script = Bundle.main.path(forResource: "lanzar", ofType: "sh") else { return NSApp.terminate(nil) }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/zsh")
        p.arguments = [script]
        p.terminationHandler = { _ in DispatchQueue.main.async { NSApp.terminate(nil) } }
        do { try p.run(); jarvis = p } catch { NSApp.terminate(nil) }
    }

    // Doble clic con Jarvis ya abierto: que se ponga delante (lo vigila ui_app.py)
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        let mostrar = FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent(".jarvis/mostrar")
        FileManager.default.createFile(atPath: mostrar.path, contents: nil)
        return false
    }
}

let app = NSApplication.shared
let lanzador = Lanzador()
app.delegate = lanzador
app.run()
