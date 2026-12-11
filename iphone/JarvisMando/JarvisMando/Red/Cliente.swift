// Habla con el Mac: cada petición va firmada con la clave de este iPhone (Firma.swift).
// El Mac solo se alcanza por Tailscale (https://<mac>.<tu-red>.ts.net:8445). En el simulador, directo a
// http://127.0.0.1:8767 (el simulador corre en el propio Mac).
import Foundation

struct Enlace: Codable, Equatable {
    var url: String
    var disp: String
    var mac: String
}

enum FalloRed: LocalizedError {
    case sinEnlace, noContesta, rechazado(Int, String)
    var errorDescription: String? {
        switch self {
        case .sinEnlace: "Este iPhone no está enlazado."
        case .noContesta: "El Mac no contesta."
        case .rechazado(_, let t): t
        }
    }
}

actor Cliente {
    static let compartido = Cliente()

    private let sesion: URLSession = {
        let c = URLSessionConfiguration.ephemeral
        c.timeoutIntervalForRequest = 40
        c.waitsForConnectivity = false
        return URLSession(configuration: c)
    }()

    static var enlace: Enlace? {
        get { UserDefaults.standard.data(forKey: "enlace").flatMap { try? JSONDecoder().decode(Enlace.self, from: $0) } }
        set { UserDefaults.standard.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: "enlace") }
    }

    // MARK: - Enlazar (sin firma: con el código de un solo uso)

    func enlazar(url: String, codigo: String, nombre: String) async throws -> Enlace {
        let base = url.trimmingCharacters(in: .whitespaces).trimmingCharacters(in: CharacterSet(charactersIn: "/"))
        guard let destino = URL(string: base + "/enlazar") else { throw FalloRed.rechazado(0, "La dirección no vale.") }
        var peticion = URLRequest(url: destino)
        peticion.httpMethod = "POST"
        peticion.setValue("application/json", forHTTPHeaderField: "Content-Type")
        peticion.httpBody = try JSONSerialization.data(withJSONObject: [
            "codigo": codigo.replacingOccurrences(of: " ", with: "").uppercased(),
            "clave": try Firma.publica(), "nombre": nombre])
        let (datos, respuesta) = try await traer(peticion)
        guard respuesta.statusCode == 200,
              let json = try JSONSerialization.jsonObject(with: datos) as? [String: Any],
              let disp = json["disp"] as? String else {
            throw FalloRed.rechazado(respuesta.statusCode, Self.mensaje(datos) ?? "El Mac no ha aceptado el código.")
        }
        let enlace = Enlace(url: base, disp: disp, mac: json["mac"] as? String ?? "Mac")
        Self.enlace = enlace
        return enlace
    }

    /// ¿Contesta el Mac? (sin firma: distingue «Mac dormido» de «no me deja entrar»)
    func hola() async -> Bool {
        guard let e = Self.enlace, let url = URL(string: e.url + "/hola") else { return false }
        var p = URLRequest(url: url)
        p.timeoutInterval = 6
        return (try? await traer(p).1.statusCode) == 200
    }

    // MARK: - Peticiones firmadas

    func pedir<T: Decodable>(_ metodo: String, _ ruta: String, cuerpo: Any? = nil, datos: Data? = nil,
                             tiempo: TimeInterval = 20, como: T.Type = T.self) async throws -> T {
        let crudo = try await pedirDatos(metodo, ruta, cuerpo: cuerpo, datos: datos, tiempo: tiempo).0
        return try JSONDecoder().decode(T.self, from: crudo)
    }

    @discardableResult
    func pedirDatos(_ metodo: String, _ ruta: String, cuerpo: Any? = nil, datos: Data? = nil,
                    tiempo: TimeInterval = 20) async throws -> (Data, HTTPURLResponse) {
        guard let e = Self.enlace, let url = URL(string: e.url + ruta) else { throw FalloRed.sinEnlace }
        let cuerpoDatos = try datos ?? cuerpo.map { try JSONSerialization.data(withJSONObject: $0) } ?? Data()
        var p = URLRequest(url: url)
        p.httpMethod = metodo
        p.timeoutInterval = tiempo
        if metodo == "POST" {
            p.httpBody = cuerpoDatos
            p.setValue(datos == nil ? "application/json" : "application/octet-stream", forHTTPHeaderField: "Content-Type")
        }
        let hora = String(Int64(Date().timeIntervalSince1970 * 1000))
        let nonce = (0..<16).map { _ in String(format: "%02x", UInt8.random(in: 0...255)) }.joined()
        var rutaFirmada = url.path(percentEncoded: true)
        if let q = url.query(percentEncoded: true) { rutaFirmada += "?" + q }
        p.setValue(e.disp, forHTTPHeaderField: "X-Jarvis-Disp")
        p.setValue(hora, forHTTPHeaderField: "X-Jarvis-Hora")
        p.setValue(nonce, forHTTPHeaderField: "X-Jarvis-Nonce")
        p.setValue(try Firma.firmar(metodo: metodo, ruta: rutaFirmada, hora: hora, nonce: nonce, cuerpo: metodo == "POST" ? cuerpoDatos : Data()),
                   forHTTPHeaderField: "X-Jarvis-Firma")
        let (respuesta, http) = try await traer(p)
        guard (200..<300).contains(http.statusCode) else {
            throw FalloRed.rechazado(http.statusCode, Self.mensaje(respuesta) ?? "El Mac ha dicho que no (\(http.statusCode)).")
        }
        return (respuesta, http)
    }

    private func traer(_ p: URLRequest) async throws -> (Data, HTTPURLResponse) {
        do {
            let (d, r) = try await sesion.data(for: p)
            guard let http = r as? HTTPURLResponse else { throw FalloRed.noContesta }
            return (d, http)
        } catch let e as FalloRed {
            throw e
        } catch {
            throw FalloRed.noContesta
        }
    }

    private static func mensaje(_ d: Data) -> String? {
        (try? JSONSerialization.jsonObject(with: d) as? [String: Any])?["error"] as? String
    }
}

// MARK: - ¿Está Tailscale encendido en este iPhone?

import Darwin

/// Tailscale da a cada aparato una dirección 100.64.0.0/10 en una interfaz «utun»: si la hay, la red privada está.
func tailscaleEncendido() -> Bool {
    #if targetEnvironment(simulator)
    return true
    #else
    var lista: UnsafeMutablePointer<ifaddrs>?
    guard getifaddrs(&lista) == 0, let primera = lista else { return false }
    defer { freeifaddrs(lista) }
    var p: UnsafeMutablePointer<ifaddrs>? = primera
    while let actual = p {
        let i = actual.pointee
        if let dir = i.ifa_addr, dir.pointee.sa_family == UInt8(AF_INET), String(cString: i.ifa_name).hasPrefix("utun") {
            let ip = dir.withMemoryRebound(to: sockaddr_in.self, capacity: 1) { $0.pointee.sin_addr.s_addr }
            let b = withUnsafeBytes(of: ip) { Array($0) }
            if b[0] == 100 && (b[1] & 0xC0) == 64 { return true }
        }
        p = i.ifa_next
    }
    return false
    #endif
}
