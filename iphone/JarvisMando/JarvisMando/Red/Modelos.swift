// Lo que manda el Mac (jarvis/mando.py), tal cual.
import Foundation

struct EstadoServidor: Decodable, Equatable {
    var estado: String
    var texto: String
}

struct Paso: Decodable, Hashable {
    var texto: String
    var hora: Double
}

struct Tarea: Decodable, Identifiable, Hashable {
    var id: String
    var titulo: String
    var estado: String
    var creado: Double
    var fin: Double?
    var pasos: [Paso]
    var resultado: String
}

struct Aprobacion: Decodable, Identifiable, Equatable {
    var id: String
    var que: String
    var porque: String
    var comando: String
    var fuera: String
    var pedido: Double
    var estado: String
}

struct Evento: Decodable {
    var seq: Int
    var tipo: String
    var hora: Double
    var rol: String?
    var texto: String?
    var tarea: String?
    var info: Tarea?
    var estado: String?
    var aprobacion: Aprobacion?
    var id: String?
    var url: String?
}

struct RespuestaEventos: Decodable {
    var seq: Int
    var eventos: [Evento]
    var estado: EstadoServidor
    var mac: String
    var en_marcha: Int
    var aprobaciones: [Aprobacion]
}

struct CosaHoy: Decodable, Hashable {
    var titulo: String
    var tipo: String
    var hora: String
    var lugar: String
}

struct Programado: Decodable, Identifiable, Hashable {
    var id: String
    var texto: String
    var tipo: String
    var cuando: String
}

struct Hoy: Decodable {
    var fecha: String
    var resumen: String
    var cosas: [CosaHoy]
    var programado: [Programado]
    var agenda: Bool
    var error: String?
}

struct Chat: Decodable, Identifiable, Hashable {
    var id: String
    var titulo: String
    var cuando: Double
    var iphone: Bool
    var telegram: Bool
}

struct EntradaRegistro: Decodable, Hashable {
    var hora: Double
    var tipo: String
    var texto: String
}

struct PermisoRecordado: Decodable, Identifiable, Hashable {
    var id: String
    var herramienta: String
    var accion: String
    var desde: Double
    var veces: Int
}

struct Pantalla: Decodable, Identifiable, Hashable {
    var n: Int
    var nombre: String
    var principal: Bool
    var id: Int { n }
}

struct MensajeChat: Identifiable, Equatable {
    let id = UUID()
    var rol: String  // "user" | "bot"
    var texto: String
    var hora: Date
}
