// Notificaciones push: el Mac (jarvis/apns.py) avisa con la app cerrada cuando acaba una tarea, cuando necesita
// permiso o cuando salta un aviso de Jarvis, y pone al día la Dynamic Island aunque la app esté en segundo plano.
//
// La app pide permiso, se apunta en APNs y le pasa al Mac su token y qué avisos quiere (Ajustes › Notificaciones).
// Con la app delante no salen los de tarea y permiso: ya los enseña la propia app.
import SwiftUI
import UIKit
import UserNotifications

enum Push {
    /// Las compilaciones de Xcode van por el APNs de pruebas; las de TestFlight, por el de verdad.
    static var entorno: String {
        #if DEBUG
        "sandbox"
        #else
        "produccion"
        #endif
    }

    static var avisos: [String: Bool] {
        let d = UserDefaults.standard
        return ["tarea": d.object(forKey: "notifTarea") as? Bool ?? true,
                "aprobacion": d.object(forKey: "notifAprobacion") as? Bool ?? true,
                "avisos": d.object(forKey: "notifAvisos") as? Bool ?? true]
    }

    /// Pide permiso (solo la primera vez sale la pregunta) y se apunta en APNs; el token llega a `Delegado`.
    static func registrar() {
        Task {
            let centro = UNUserNotificationCenter.current()
            let ok = (try? await centro.requestAuthorization(options: [.alert, .sound, .badge, .timeSensitive])) ?? false
            if ok { UIApplication.shared.registerForRemoteNotifications() }
        }
    }

    /// Lo manda al Mac (también cuando cambias los interruptores de Ajustes).
    static func mandarToken() {
        guard let token = UserDefaults.standard.string(forKey: "tokenPush") else { return }
        Task { _ = try? await Cliente.compartido.pedirDatos("POST", "/push", cuerpo: ["token": token, "entorno": entorno, "avisos": avisos]) }
    }

    /// El token de una actividad de la isla: con él el Mac la pone al día sin la app. Vacío = ya no hay actividad.
    static func mandarTokenIsla(_ token: String) {
        Task { _ = try? await Cliente.compartido.pedirDatos("POST", "/isla", cuerpo: ["token": token, "entorno": entorno]) }
    }

    static func hex(_ datos: Data) -> String { datos.map { String(format: "%02x", $0) }.joined() }
}

final class Delegado: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        UNUserNotificationCenter.current().delegate = self
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        UserDefaults.standard.set(Push.hex(deviceToken), forKey: "tokenPush")
        Push.mandarToken()
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        print("Push: no me he podido apuntar (\(error.localizedDescription))")
    }

    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification) async
        -> UNNotificationPresentationOptions {
        let categoria = notification.request.content.userInfo["categoria"] as? String ?? ""
        return categoria == "avisos" ? [.banner, .sound, .list] : []
    }
}
