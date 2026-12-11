// El estado de la app: conexión con el Mac, conversación, tareas y aprobaciones.
// Los cambios llegan del Mac con una espera larga (GET /eventos?esperar=25): en cuanto pasa algo, se entera.
import ActivityKit
import LocalAuthentication
import SwiftUI

enum Conexion: Equatable {
    case comprobando, conectado, sinTailscale, macDormido
}

@MainActor @Observable
final class Jarvis {
    // Enlace y conexión
    var enlace: Enlace? = Cliente.enlace
    var conexion: Conexion = .comprobando
    var ultimoContacto: Date? = UserDefaults.standard.object(forKey: "ultimoContacto") as? Date
    var nombreMac: String { enlace?.mac ?? "Mac" }

    // Lo que hace Jarvis
    var estado: EstadoJarvis = .reposo
    var textoEstado = ""
    var mensajes: [MensajeChat] = []
    var tareas: [Tarea] = []
    var tareaActual: String?
    var aprobacion: Aprobacion?
    var enMarcha = 0
    var aviso: String?   // un error corto para enseñar abajo
    var quiereEscuchar = false  // abierta con «Hablar con Jarvis» (Siri, Centro de control…): escucha al entrar
    @ObservationIgnored var actividad: Activity<ActividadJarvis>?  // la de la Dynamic Island (Estado/Isla.swift)
    @ObservationIgnored var ultimaIsla = Date.distantPast  // para no mandar el volumen a la isla más de ~3 veces/s
    @ObservationIgnored var fondo: UIBackgroundTaskIdentifier = .invalid  // tras hablarle desde fuera de la app
    /// Una ruta que Waze no ubica bien, esperando a que digas si la abro en Maps (Navegar.preguntaMaps).
    @ObservationIgnored var pendienteMaps: Navegar.Ruta?

    // Ajustes (los guarda el iPhone)
    @ObservationIgnored @AppStorage("vozEnIPhone") var vozEnIPhone = true
    @ObservationIgnored @AppStorage("faceIDGraves") var faceIDGraves = true
    @ObservationIgnored @AppStorage("bloqueo") var bloqueoSegundos = 60

    let voz = Voz()
    private var seq = 0
    private var bucle: Task<Void, Never>?

    init() {
        voz.alCambiar = { [weak self] in self?.actualizarIsla() }
    }

    var enlazado: Bool { enlace != nil }
    var ocupado: Bool { tareaActual != nil }
    var tareaEnCurso: Tarea? { tareas.first { $0.id == tareaActual } }

    // MARK: - Bucle de eventos

    func empezar() {
        guard enlazado, bucle == nil else { return }
        bucle = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.vuelta()
            }
        }
    }

    func parar() {
        bucle?.cancel()
        bucle = nil
    }

    @ObservationIgnored private var fallos = 0

    private func vuelta() async {
        // Sin conexión aún, la primera pregunta vuelve al momento (si no, el punto se queda gris hasta 25 s)
        do {
            let r: RespuestaEventos = try await Cliente.compartido.pedir("GET", "/eventos?desde=\(seq)&esperar=\(conexion == .conectado ? 25 : 0)", tiempo: 35)
            if conexion != .conectado { await cargarTareas() }
            conexion = .conectado
            fallos = 0
            ultimoContacto = Date()
            UserDefaults.standard.set(ultimoContacto, forKey: "ultimoContacto")
            aplicar(r)
        } catch FalloRed.rechazado(let codigo, let texto) {
            if codigo == 401 && texto.contains("no está enlazado") {
                desenlazarLocal()  // el Mac ya no conoce esta clave (pánico o desenlazado desde allí)
                return
            }
            // Una petición repetida (iOS la reenvía al volver la red, p. ej. al reconectar Tailscale) o una firma que
            // no cuadra no son motivo para olvidar el enlace: antes, con esto, la app pedía otra vez el QR
            if codigo == 409 { return }
            aviso = texto
            try? await Task.sleep(for: .seconds(5))
        } catch {
            // Una petición cancelada (la app pasa un momento a segundo plano, sale un permiso de iOS…) no es que
            // el Mac no conteste. Y un fallo suelto tampoco: solo se avisa al segundo seguido.
            if Task.isCancelled || error is CancellationError || (error as? URLError)?.code == .cancelled { return }
            fallos += 1
            if fallos >= 2 { conexion = tailscaleEncendido() ? .macDormido : .sinTailscale }
            try? await Task.sleep(for: .seconds(fallos >= 2 ? 4 : 1))
        }
    }

    private func aplicar(_ r: RespuestaEventos) {
        let primera = seq == 0
        seq = r.seq
        if let e = enlace, e.mac != r.mac { enlace?.mac = r.mac; Cliente.enlace = enlace }
        enMarcha = r.en_marcha
        aprobacion = r.aprobaciones.first
        for ev in r.eventos where !primera || ev.tipo == "tarea" {
            switch ev.tipo {
            case "mensaje":
                guard let texto = ev.texto, let rol = ev.rol else { continue }
                if rol == "user", mensajes.last?.rol == "user", mensajes.last?.texto == texto { continue }  // ya puesto al enviar
                mensajes.append(MensajeChat(rol: rol, texto: texto, hora: Date(timeIntervalSince1970: ev.hora)))
                if rol == "bot", vozEnIPhone, !Acciones.deSiri.contains(ev.tarea ?? "") { voz.decir(texto) }
            case "tarea":
                if let t = ev.info { actualizar(t) }
            case "abrir":
                // El Mac va a poner música y Spotify no está despierto en el iPhone (Spotify Connect no lo ve): se
                // abre aquí, porque iOS solo deja abrir otra app desde la que está delante. Solo Spotify y solo
                // si el aviso es de ahora mismo (no al volver a la app horas después).
                // También Waze: una ruta que ha decidido Claude en el Mac (herramienta waze) se abre aquí.
                if let u = ev.url, let url = URL(string: u), ["spotify", "waze"].contains(url.scheme ?? ""),
                   Date().timeIntervalSince1970 - ev.hora < 20, UIApplication.shared.applicationState == .active {
                    UIApplication.shared.open(url)
                }
            default: break
            }
        }
        estado = EstadoJarvis(rawValue: r.estado.estado) ?? .reposo
        if voz.hablando { estado = .hablando }
        textoEstado = r.estado.texto
        actualizarIsla()
    }

    private func actualizar(_ t: Tarea) {
        if let i = tareas.firstIndex(where: { $0.id == t.id }) { tareas[i] = t } else { tareas.insert(t, at: 0) }
        if t.estado == "trabajando" { tareaActual = t.id } else if tareaActual == t.id { tareaActual = nil }
    }

    func cargarTareas() async {
        struct R: Decodable { var tareas: [Tarea] }
        if let r: R = try? await Cliente.compartido.pedir("GET", "/tareas") {
            tareas = r.tareas
            tareaActual = r.tareas.first { $0.estado == "trabajando" }?.id
        }
    }

    // MARK: - Órdenes

    /// Lo que se ha oído: pasa a «Pensando» ya (la isla no se cierra entre escuchar y pensar) y se manda al Mac.
    func oido(_ texto: String) {
        estado = .pensando
        if UIApplication.shared.applicationState != .active { mantenerVivo() }
        Task { await mandar(texto) }
    }

    /// Fuera de la app, el rato que deja iOS (~30 s) para oír la respuesta; luego sigue la isla por push.
    func mantenerVivo() {
        empezar()
        guard fondo == .invalid else { return }
        fondo = UIApplication.shared.beginBackgroundTask(withName: "Respuesta") { [weak self] in self?.soltarFondo() }
    }

    func soltarFondo() {
        guard fondo != .invalid else { return }
        if UIApplication.shared.applicationState != .active { parar() }
        UIApplication.shared.endBackgroundTask(fondo)
        fondo = .invalid
    }

    func mandar(_ texto: String, adjuntos: [String] = []) async {
        let limpio = texto.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !limpio.isEmpty else { return }
        mensajes.append(MensajeChat(rol: "user", texto: limpio, hora: Date()))
        // La respuesta a «¿quieres que la abra en Maps?»: sí → Maps; cualquier otra cosa → Waze (y, si no era un «no»,
        // es otra orden y sigue)
        if let ruta = pendienteMaps {
            pendienteMaps = nil
            let maps = Navegar.quiereMaps(limpio)
            if maps == true, let app = await Navegar.abrirEnMaps(ruta) {
                contestar("Te lo abro en \(app). Dale a «Iniciar» cuando quieras.")
                return
            }
            let waze = await Navegar.abrir(ruta)
            if maps != nil {
                contestar(maps == true ? "No encuentro Maps en el iPhone; te llevo con Waze." : waze ? "Vale, sigo con Waze." : "No encuentro Waze en el iPhone; te abro su web.")
                return
            }
        }
        // «Llévame a Bilbao»: Waze en el iPhone, sin el Mac (Estado/Navegar.swift)
        if adjuntos.isEmpty, var ruta = Navegar.ruta(para: limpio) {
            var dicho: String
            do {
                ruta = try await Navegar.preparar(ruta)  // una ubicación de WhatsApp: sus coordenadas, del Mac
                if ruta.aproximada != nil {  // Waze no la ubica bien: se pregunta antes de abrir nada
                    pendienteMaps = ruta
                    contestar(ruta.conPregunta, hablar: false)  // la dice esperarRespuestaMaps, esperando a que acabe
                    Task { await esperarRespuestaMaps(ruta) }
                    return
                }
                dicho = await Navegar.abrir(ruta) ? ruta.dicho : "No encuentro Waze en el iPhone; te abro su web."
            } catch {
                dicho = error.localizedDescription
            }
            contestar(dicho)
            return
        }
        // «Abre Spotify» es para el móvil (salvo «en el ordenador»): se hace aquí, sin el Mac (Estado/OrdenesMovil.swift)
        if adjuntos.isEmpty, let app = OrdenesMovil.app(para: limpio) {
            let abierta = await UIApplication.shared.open(app.url)
            let dicho = abierta ? "Abro \(app.nombre)."
                : "No encuentro \(app.nombre) en el iPhone. Si es en el ordenador, dime «abre \(app.nombre) en el ordenador»."
            mensajes.append(MensajeChat(rol: "bot", texto: dicho, hora: Date()))
            estado = .reposo
            textoEstado = ""
            actualizarIsla()
            return
        }
        estado = .pensando
        textoEstado = "Pensando"
        do {
            struct R: Decodable { var tarea: String }
            let r: R = try await Cliente.compartido.pedir("POST", "/mensaje", cuerpo: ["texto": limpio, "adjuntos": adjuntos])
            tareaActual = r.tarea
        } catch {
            aviso = error.localizedDescription
            estado = .error
        }
    }

    /// Una respuesta hecha en el iPhone (sin el Mac): al chat, en voz alta y Jarvis en reposo.
    private func contestar(_ dicho: String, hablar: Bool = true) {
        mensajes.append(MensajeChat(rol: "bot", texto: dicho, hora: Date()))
        if hablar, vozEnIPhone { voz.decir(dicho) }
        estado = .reposo
        textoEstado = ""
        actualizarIsla()
    }

    /// Pregunta si la abro en Maps y, cuando acaba de decirlo (para no oírse), escucha la respuesta, que llega por
    /// oido() → mandar(). Se dice siempre en voz alta, aunque «Voz en el iPhone» esté apagado: vas conduciendo y
    /// tienes que contestar. Si no dices nada, Waze, que es lo de siempre. Si no puede escuchar (sin micro o sin
    /// permiso), la pregunta queda en el chat y se contesta escribiendo.
    private func esperarRespuestaMaps(_ ruta: Navegar.Ruta) async {
        await voz.decirYEsperar(ruta.conPregunta)
        try? await Task.sleep(for: .milliseconds(300))
        guard pendienteMaps == ruta else { return }  // ya ha contestado escribiendo
        guard await voz.escuchar(hastaCallarme: true, alAcabar: { [weak self] dicho in self?.oido(dicho) }) else { return }
        for _ in 0..<500 where voz.escuchando || voz.arrancando { try? await Task.sleep(for: .milliseconds(150)) }
        try? await Task.sleep(for: .milliseconds(500))
        guard pendienteMaps == ruta else { return }  // ha contestado: lo ha hecho mandar()
        pendienteMaps = nil
        let waze = await Navegar.abrir(ruta)
        contestar(waze ? "Como no me dices nada, te llevo con Waze." : "No encuentro Waze en el iPhone; te abro su web.")
    }

    func adjuntar(_ datos: Data, nombre: String) async -> String? {
        struct R: Decodable { var ruta: String }
        let n = nombre.addingPercentEncoding(withAllowedCharacters: .urlQueryAllowed) ?? "adjunto"
        return (try? await Cliente.compartido.pedir("POST", "/adjunto?nombre=\(n)", datos: datos, tiempo: 60, como: R.self))?.ruta
    }

    func pararTarea(_ id: String? = nil) async {
        voz.callar()
        _ = try? await Cliente.compartido.pedirDatos("POST", "/parar", cuerpo: ["tarea": id ?? tareaActual ?? ""])
    }

    /// «Permitir» pide Face ID antes de mandarse (si está activado en Ajustes). decision: "una" | "siempre" | "no".
    func responder(_ a: Aprobacion, _ decision: String) async {
        if decision != "no", faceIDGraves {
            guard await Self.faceID("Permitir: \(a.que)") else { return }
        }
        _ = try? await Cliente.compartido.pedirDatos("POST", "/aprobacion/\(a.id)", cuerpo: ["decision": decision])
        aprobacion = nil
    }

    // MARK: - Enlace

    /// Enlaza, pero no entra aún en la app: antes se enseña el paso 3 («Listo») hasta pulsar «Empezar» (activar).
    func enlazar(url: String, codigo: String) async throws -> Enlace {
        try await Cliente.compartido.enlazar(url: url, codigo: codigo, nombre: UIDevice.current.name)
    }

    func activar(_ e: Enlace) {
        conexion = .comprobando
        enlace = e
        empezar()
    }

    func desenlazar() async {
        _ = try? await Cliente.compartido.pedirDatos("POST", "/desenlazar")
        desenlazarLocal()
    }

    func panico() async {
        _ = try? await Cliente.compartido.pedirDatos("POST", "/panico")
        desenlazarLocal()
    }

    private func desenlazarLocal() {
        parar()
        Cliente.enlace = nil
        Firma.borrar()
        enlace = nil
        seq = 0
        mensajes = []
        tareas = []
    }

    // MARK: - Face ID

    static func faceID(_ motivo: String) async -> Bool {
        let ctx = LAContext()
        var error: NSError?
        #if targetEnvironment(simulator)
        // Simulador: Face ID si está inscrito (Features › Face ID); si no, entra sin más, para poder probar
        guard ctx.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: &error) else { return true }
        return (try? await ctx.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: motivo)) ?? false
        #else
        guard ctx.canEvaluatePolicy(.deviceOwnerAuthentication, error: &error) else { return false }
        return (try? await ctx.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: motivo)) ?? false
        #endif
    }
}
