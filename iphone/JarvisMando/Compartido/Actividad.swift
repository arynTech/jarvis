// Lo que comparten la app y la extensión de la Dynamic Island: los datos de la actividad en directo y las acciones
// (abrir Jarvis escuchando y parar lo que está haciendo). Las acciones abren o despiertan la app y se hacen en ella,
// que es la que tiene la clave para hablar con el Mac.
import ActivityKit
import AppIntents
import Foundation

/// La actividad en directo mientras Jarvis escucha, piensa, trabaja o habla.
struct ActividadJarvis: ActivityAttributes {
    struct ContentState: Codable, Hashable {
        var estado: String   // escuchando, pensando, trabajando, hablando, permiso, hecho
        var texto: String    // el paso actual o lo que dice
        var nivel: Double? = nil  // escuchando: el volumen de tu voz (la esfera cambia con él); el Mac no lo manda
    }
    var mac: String
}

/// Lo que hacen las acciones dentro de la app (la app lo rellena al arrancar; en la extensión se queda vacío).
@MainActor
enum Acciones {
    static var parar: (() async -> Void)?
    static let escuchar = Notification.Name("JarvisEscuchar")
    /// Órdenes dichas a Siri («Oye Siri, Jarvis»): su respuesta la dice Siri, así que la app no la repite en voz alta.
    static var deSiri: Set<String> = []
}

/// «Hablar con Jarvis»: abre la app escuchando. Sirve para Siri («Oye Siri, habla con Jarvis»), el botón del Centro
/// de control y la pantalla de bloqueo, Atajos y «Tocar atrás».
struct HablarConJarvis: AppIntent {
    static let title: LocalizedStringResource = "Hablar con Jarvis"
    static let description = IntentDescription("Abre Jarvis escuchando, para hablarle directamente.")
    static let openAppWhenRun = true

    func perform() async throws -> some IntentResult {
        UserDefaults.standard.set(Date(), forKey: "hablarAlAbrir")
        await MainActor.run { NotificationCenter.default.post(name: Acciones.escuchar, object: nil) }
        return .result()
    }
}

/// El botón de parar de la Dynamic Island.
struct PararJarvis: LiveActivityIntent {
    static let title: LocalizedStringResource = "Parar a Jarvis"

    func perform() async throws -> some IntentResult {
        await Acciones.parar?()
        return .result()
    }
}

/// El nombre de cada estado en la isla (la de iOS y la de dentro de la app).
func etiquetaIsla(_ estado: String) -> String {
    switch estado {
    case "escuchando": "Escuchando"
    case "pensando": "Pensando"
    case "trabajando": "Trabajando"
    case "hablando": "Hablando"
    case "permiso": "Necesita permiso"
    case "hecho": "Hecho"
    case "error": "Ha fallado"
    default: "Jarvis"
    }
}
