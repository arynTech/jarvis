// Jarvis para iPhone: el mando a distancia de Jarvis, que vive en el Mac (iphone/diseno/LEEME.md).
// Orden de pantallas: bloqueo con Face ID → enlazar (la primera vez) → sin conexión (si el Mac no responde) → la app.
import SwiftUI

@main
struct JarvisMandoApp: App {
    @UIApplicationDelegateAdaptor(Delegado.self) private var delegado
    @State private var jarvis: Jarvis
    @State private var bloqueado = true
    @State private var salida: Date?
    @Environment(\.scenePhase) private var fase
    @State private var segundoPlano: UIBackgroundTaskIdentifier = .invalid

    init() {
        _jarvis = State(initialValue: Jarvis())
        // El botón «Parar» de la Dynamic Island se hace aquí, que es donde está la clave para hablar con el Mac
        Acciones.parar = { _ = try? await Cliente.compartido.pedirDatos("POST", "/parar", cuerpo: ["tarea": ""]) }
    }

    var body: some Scene {
        WindowGroup {
            Raiz(bloqueado: $bloqueado)
                .environment(jarvis)
                .tint(Tema.texto)
                .onAppear { jarvis.limpiarIslas() }
                .onReceive(NotificationCenter.default.publisher(for: Acciones.escuchar)) { _ in jarvis.mirarSiHayQueEscuchar() }
                // El widget del micrófono
                .onOpenURL { url in if url.host() == "hablar" { jarvis.quiereEscuchar = true } }
        }
        .onChange(of: fase) { _, nueva in
            switch nueva {
            case .background:
                salida = Date()
                if jarvis.actividad != nil {
                    // Con Jarvis trabajando, se sigue escuchando al Mac el rato que deja iOS (~30 s) para que la isla
                    // vaya al día; luego se para y se pone al día al volver
                    segundoPlano = UIApplication.shared.beginBackgroundTask(withName: "Jarvis") {
                        jarvis.parar()
                        UIApplication.shared.endBackgroundTask(segundoPlano)
                        segundoPlano = .invalid
                    }
                } else {
                    jarvis.parar()
                }
            case .active:
                if segundoPlano != .invalid { UIApplication.shared.endBackgroundTask(segundoPlano); segundoPlano = .invalid }
                jarvis.soltarFondo()
                jarvis.mirarSiHayQueEscuchar()
                // Vuelve a pedir Face ID tras el tiempo de Ajustes (Inmediato / 1 min / 5 min)
                if let salida, Date().timeIntervalSince(salida) >= Double(jarvis.bloqueoSegundos) { bloqueado = true }
                salida = nil
                if !bloqueado { jarvis.empezar() }
            default: break
            }
        }
    }
}

struct Raiz: View {
    @Environment(Jarvis.self) private var jarvis
    @Binding var bloqueado: Bool

    var body: some View {
        ZStack {
            Tema.fondo.ignoresSafeArea()
            if bloqueado {
                Bloqueo { bloqueado = false; jarvis.empezar(); if jarvis.enlazado { Push.registrar() } }
                    .transition(.opacity)
            } else if !jarvis.enlazado {
                Enlazar().transition(.opacity)
            } else if jarvis.conexion == .sinTailscale || jarvis.conexion == .macDormido {
                SinConexion().transition(.opacity)
            } else {
                Pestanas().transition(.opacity)
            }
            if !bloqueado && jarvis.enlazado { IslaDentro() }
        }
        .animation(.easeInOut(duration: 0.25), value: bloqueado)
        .animation(.easeInOut(duration: 0.25), value: jarvis.enlazado)
        .animation(.easeInOut(duration: 0.25), value: jarvis.conexion)
    }
}

struct Pestanas: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var pestana = 0

    var body: some View {
        @Bindable var jarvis = jarvis
        TabView(selection: $pestana) {
            Tab("Jarvis", systemImage: "circle.hexagongrid", value: 0) { Principal() }
            Tab("Tareas", systemImage: "list.bullet", value: 1) { TareasLista(irAJarvis: { pestana = 0 }) }
                .badge(jarvis.enMarcha)
            Tab("Mac", systemImage: "desktopcomputer", value: 2) { VerMac() }
            Tab("Hoy", systemImage: "calendar", value: 3) { HoyVista() }
        }
        .sheet(item: $jarvis.aprobacion) { a in
            Aprobar(aprobacion: a).presentationDetents([.large]).presentationCornerRadius(38)
        }
        .onChange(of: jarvis.quiereEscuchar) { _, si in if si { pestana = 0 } }
    }
}
