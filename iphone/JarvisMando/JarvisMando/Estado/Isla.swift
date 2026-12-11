// La actividad en directo (Dynamic Island y pantalla de bloqueo) y las formas de hablarle a Jarvis sin entrar antes en
// la app: Siri («Oye Siri, habla con Jarvis»), el botón del Centro de control o de la pantalla de bloqueo, Atajos y
// «Tocar atrás» (Ajustes › Accesibilidad › Tocar). Escuchar sin abrir la app no se puede: iOS no da el micro a una app
// cerrada (se probó en los builds 6 a 9; ver EscucharJarvis).
//
// iOS no enseña en la isla la actividad de la app que tienes delante: sale al salir de la app (o con la pantalla
// bloqueada); con la app delante, la isla de dentro es `IslaDentro` (Diseno/IslaDentro.swift). En segundo plano la
// pone al día el Mac por push (Push.swift, jarvis/apns.py); sin clave de notificaciones, solo unos 30 s.
import ActivityKit
import AppIntents
import SwiftUI

extension Jarvis {
    /// Lo que se ve en la isla: lo del iPhone (escuchar, hablar) manda sobre lo que dice el Mac.
    var estadoIsla: (estado: String, texto: String) {
        if voz.escuchando { return ("escuchando", voz.texto) }
        if voz.hablando { return ("hablando", mensajes.last(where: { $0.rol == "bot" })?.texto ?? "") }
        switch estado {
        case .pensando: return ("pensando", "")
        case .trabajando: return ("trabajando", textoEstado)
        case .permiso: return ("permiso", aprobacion?.que ?? "")
        default: return (estado.rawValue, "")
        }
    }

    /// Arranca, pone al día o cierra la actividad según el estado.
    func actualizarIsla() {
        guard ActivityAuthorizationInfo().areActivitiesEnabled else { return }
        let (e, texto) = estadoIsla
        let corto = String(texto.prefix(120))
        let activo = !["reposo", "error"].contains(e)
        // Escuchando, la esfera de la isla cambia con tu voz: el volumen en 5 escalones
        let nivel: Double? = e == "escuchando" ? (voz.nivel * 4).rounded() / 4 : nil
        if activo {
            let contenido = ActividadJarvis.ContentState(estado: e, texto: corto, nivel: nivel)
            if let a = actividad {
                let antes = a.content.state
                guard antes != contenido else { return }
                // Solo ha cambiado el volumen: como mucho ~3 veces por segundo (iOS no da para más)
                if antes.estado == e, antes.texto == corto, Date().timeIntervalSince(ultimaIsla) < 0.3 { return }
                ultimaIsla = Date()
                Task { await a.update(ActivityContent(state: contenido, staleDate: Date().addingTimeInterval(120))) }
            } else {
                _ = try? pedirActividad(contenido)
            }
        } else if let a = actividad {
            actividad = nil
            Push.mandarTokenIsla("")
            // Al acabar, «Hecho» con el principio de la respuesta unos segundos. Un error, o escuchar sin que digas
            // nada, la quitan sin más
            let soloEscuchaba = a.content.state.estado == "escuchando"
            let final = ActividadJarvis.ContentState(estado: "hecho",
                                                     texto: String((mensajes.last(where: { $0.rol == "bot" })?.texto ?? "").prefix(120)))
            Task {
                if e == "error" || soloEscuchaba { await a.end(nil, dismissalPolicy: .immediate) }
                else { await a.end(ActivityContent(state: final, staleDate: nil), dismissalPolicy: .after(Date().addingTimeInterval(6))) }
            }
        }
    }

    /// Abre la actividad de la isla. Con `pushType: .token` el Mac la puede poner al día por push con la app en segundo
    /// plano; si iOS no da token, sin él.
    @discardableResult
    func pedirActividad(_ contenido: ActividadJarvis.ContentState) throws -> Activity<ActividadJarvis> {
        let atributos = ActividadJarvis(mac: nombreMac)
        let nueva = try (try? Activity.request(attributes: atributos, content: ActivityContent(state: contenido, staleDate: nil),
                                               pushType: .token))
            ?? Activity.request(attributes: atributos, content: ActivityContent(state: contenido, staleDate: nil))
        actividad = nueva
        ultimaIsla = Date()
        Task { for await t in nueva.pushTokenUpdates { Push.mandarTokenIsla(Push.hex(t)) } }
        // Fuera de la app, la isla se abre grande un momento (como al llamar a Siri) y luego queda pequeña
        if UIApplication.shared.applicationState != .active {
            Task {
                await nueva.update(ActivityContent(state: contenido, staleDate: nil),
                                   alertConfiguration: AlertConfiguration(title: "Jarvis", body: "Te escucho",
                                                                          sound: .named("silencio.caf")))
            }
        }
        return nueva
    }

    /// Cierra las que quedaran de otra vez (la app se cerró a medias).
    func limpiarIslas() {
        for a in Activity<ActividadJarvis>.activities where a.id != actividad?.id {
            Task { await a.end(nil, dismissalPolicy: .immediate) }
        }
    }

    /// Si se ha abierto con «Hablar con Jarvis» hace poco, pide escuchar (lo recoge la pantalla principal).
    func mirarSiHayQueEscuchar() {
        guard let cuando = UserDefaults.standard.object(forKey: "hablarAlAbrir") as? Date else { return }
        UserDefaults.standard.removeObject(forKey: "hablarAlAbrir")
        if Date().timeIntervalSince(cuando) < 20 { quiereEscuchar = true }
    }
}

/// La acción que tenía el doble toque atrás en los builds 6 a 9, cuando se intentó escuchar sin abrir la app. iOS no
/// lo deja: con la app cerrada no da el micro («Session activation failed»), solo a Siri y a las apps de Apple. Se
/// queda con su nombre para que el atajo que ya la usa siga valiendo, pero ahora abre Jarvis escuchando, como
/// «Hablar con Jarvis».
struct EscucharJarvis: AppIntent {
    static let title: LocalizedStringResource = "Abrir Jarvis escuchando"
    static let description = IntentDescription("Abre Jarvis escuchando, para hablarle directamente.")
    static let supportedModes: IntentModes = .foreground(.immediate)

    @MainActor
    func perform() async throws -> some IntentResult {
        UserDefaults.standard.set(Date(), forKey: "hablarAlAbrir")
        NotificationCenter.default.post(name: Acciones.escuchar, object: nil)
        return .result()
    }
}

/// Las frases de Siri y las acciones para Atajos (y para «Tocar atrás»).
struct AtajosJarvis: AppShortcutsProvider {
    static var appShortcuts: [AppShortcut] {
        AppShortcut(intent: HablarConJarvis(),
                    phrases: ["Habla con \(.applicationName)", "Hablar con \(.applicationName)",
                              "Abre \(.applicationName) escuchando", "Oye \(.applicationName)"],
                    shortTitle: "Hablar con Jarvis", systemImageName: "waveform")
        // Para el coche: Siri pregunta «¿Qué quieres?» y contesta ella, sin abrir la app (Estado/PedirAJarvis.swift)
        AppShortcut(intent: PedirAJarvis(),
                    phrases: ["\(.applicationName)", "Dile a \(.applicationName)", "Pide a \(.applicationName)",
                              "Pídele a \(.applicationName)", "Pregunta a \(.applicationName)", "Pedir a \(.applicationName)"],
                    shortTitle: "Pedir algo a Jarvis", systemImageName: "car.fill")
    }
}
