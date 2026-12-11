// «Oye Siri, Jarvis»: Siri pregunta «¿Qué quieres?», se lo dices y contesta Siri en voz alta, sin abrir la app ni
// mirar el móvil (pensado para el coche, con el iPhone por Bluetooth). Lo que es del iPhone se hace aquí mismo:
// «llévame a…» abre Waze (Estado/Navegar.swift; si Waze no ubica bien el sitio, Siri pregunta si en Maps) y «abre X»
// abre la app (Estado/OrdenesMovil.swift). Lo demás va al Mac como cualquier orden de la app (la música, a Spotify en
// el iPhone, sin Claude).
//
// Si para hacerlo Jarvis necesita tu permiso, Siri te dice qué y la pregunta queda en la app (con aviso), donde se
// contesta como siempre: con Face ID y «Permitir siempre» si quieres que lo recuerde. Si tiene una duda, Siri te la
// lee y la tienes también en la app; contestas en la app o con otro «Oye Siri, Jarvis» (sigue la misma conversación).
//
// Pide el iPhone desbloqueado: la clave que firma las órdenes solo se abre así (y así nadie manda órdenes a tu Mac
// con tu móvil bloqueado). En el soporte del coche basta con mirarlo (Face ID).
// (Apple rechaza la build si la descripción de la acción dice «Mac» o «Siri».)
import AppIntents
import UIKit

struct PedirAJarvis: AppIntent {
    static let title: LocalizedStringResource = "Pedir algo a Jarvis"
    static let description = IntentDescription(
        "Le dices a Jarvis lo que quieres y te contesta en voz alta: música en Spotify, una ruta con Waze o cualquier encargo para tu ordenador.")
    static let supportedModes: IntentModes = [.background, .foreground(.dynamic)]
    static let authenticationPolicy: IntentAuthenticationPolicy = .requiresAuthentication

    @Parameter(title: "Qué quieres", requestValueDialog: IntentDialog("¿Qué quieres?"))
    var orden: String

    init() {}

    @MainActor
    func perform() async throws -> some IntentResult & ProvidesDialog {
        let texto = orden.trimmingCharacters(in: .whitespacesAndNewlines)
        if var ruta = Navegar.ruta(para: texto) {
            do { ruta = try await Navegar.preparar(ruta) }  // una ubicación de WhatsApp: sus coordenadas, del Mac
            catch { return .result(dialog: IntentDialog(stringLiteral: error.localizedDescription)) }
            if ruta.aproximada != nil {  // Waze no la ubica bien: Siri pregunta si en Maps (contestas «sí» o «no»)
                let si = IntentChoiceOption(title: "Sí"), no = IntentChoiceOption(title: "No")
                let eleccion = try? await requestChoice(between: [si, no], dialog: IntentDialog(stringLiteral: ruta.conPregunta))
                if eleccion == si {
                    try await delante()
                    if let app = await Navegar.abrirEnMaps(ruta) {
                        return .result(dialog: IntentDialog(stringLiteral: "Te lo abro en \(app). Dale a «Iniciar» cuando quieras."))
                    }
                    let waze = await Navegar.abrir(ruta)
                    return .result(dialog: IntentDialog(stringLiteral: waze ? "No encuentro Maps en el iPhone; te llevo con Waze." : "No encuentro Waze ni Maps en el iPhone."))
                }
                try await delante()
                let waze = await Navegar.abrir(ruta)
                return .result(dialog: IntentDialog(stringLiteral: waze ? "Vale, sigo con Waze." : "No encuentro Waze en el iPhone; te abro su web."))
            }
            try await delante()
            let waze = await Navegar.abrir(ruta)
            return .result(dialog: IntentDialog(stringLiteral: waze ? ruta.dicho : "No encuentro Waze en el iPhone; te abro su web."))
        }
        if let app = OrdenesMovil.app(para: texto) {
            try await delante()
            let abierta = await UIApplication.shared.open(app.url)
            return .result(dialog: IntentDialog(stringLiteral: abierta ? "Abro \(app.nombre)." : "No encuentro \(app.nombre) en el iPhone."))
        }
        let (respuesta, abrir) = await Encargo.hacer(texto)
        if let url = abrir {  // el Mac ha decidido abrir Waze (herramienta waze): se abre aquí
            try await delante()
            await UIApplication.shared.open(url)
        }
        return .result(dialog: IntentDialog(stringLiteral: respuesta))
    }

    /// iOS solo deja abrir otra app (Waze…) desde la que está delante: se trae Jarvis delante un momento.
    @MainActor
    private func delante() async throws {
        if UIApplication.shared.applicationState != .active {
            try await continueInForeground(nil, alwaysConfirm: false)
        }
        for _ in 0..<20 where UIApplication.shared.applicationState != .active {
            try? await Task.sleep(for: .milliseconds(100))
        }
    }
}

/// Manda la orden al Mac y espera la respuesta (como mucho ~25 s: Siri no espera más). Lo que tarde más, sigue en
/// el Mac y llega como aviso al acabar.
@MainActor
enum Encargo {
    /// (lo que dice Siri, una app que abrir en el iPhone si el Mac lo ha pedido: Waze)
    static func hacer(_ texto: String) async -> (String, URL?) {
        guard !texto.isEmpty else { return ("No te he oído nada.", nil) }
        guard Cliente.enlace != nil else { return ("Jarvis aún no está enlazado con tu Mac. Ábrelo y enlázalo primero.", nil) }
        var abrir: URL?
        let empiezo = Date().timeIntervalSince1970
        do {
            let antes: RespuestaEventos = try await Cliente.compartido.pedir("GET", "/eventos?desde=0&esperar=0", tiempo: 10)
            var seq = antes.seq
            struct R: Decodable { var tarea: String }
            let r: R = try await Cliente.compartido.pedir("POST", "/mensaje", cuerpo: ["texto": texto, "adjuntos": [String]()], tiempo: 10)
            Acciones.deSiri.insert(r.tarea)  // la contesta Siri: la app no la repite en voz alta
            let limite = Date().addingTimeInterval(24)
            while limite.timeIntervalSinceNow > 1 {
                let espera = Int(min(10, limite.timeIntervalSinceNow))
                let e: RespuestaEventos = try await Cliente.compartido.pedir("GET", "/eventos?desde=\(seq)&esperar=\(espera)",
                                                                             tiempo: Double(espera) + 8)
                seq = e.seq
                if let a = e.eventos.last(where: { $0.tipo == "abrir" }), let u = a.url, let url = URL(string: u),
                   url.scheme == "waze" {
                    abrir = url
                }
                if let m = e.eventos.last(where: { $0.tipo == "mensaje" && $0.rol == "bot" && $0.tarea == r.tarea }),
                   let respuesta = m.texto {
                    return (respuesta, abrir)
                }
                if let a = e.aprobaciones.first(where: { $0.estado == "pendiente" && $0.pedido >= empiezo - 1 }) {
                    return ("Para eso necesito tu permiso: \(a.que). Te lo he dejado en la app de Jarvis.", abrir)
                }
            }
            return (abrir == nil ? "Sigo con ello en el Mac. Te aviso en el móvil cuando acabe." : "Te abro Waze.", abrir)
        } catch FalloRed.noContesta {
            return (tailscaleEncendido() ? "Tu Mac no contesta. Puede que esté dormido o apagado."
                : "No llego a tu Mac: enciende Tailscale en el iPhone.", nil)
        } catch {
            return ("No he podido hablar con el Mac: \(error.localizedDescription)", nil)
        }
    }
}
