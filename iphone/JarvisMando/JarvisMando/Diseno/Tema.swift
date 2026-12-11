// Colores, letra y piezas comunes del diseño (iphone/diseno/LEEME.md, apartado 2).
// La letra del diseño es Geist; mientras no esté metida en la app, va la del sistema (misma familia de formas).
import SwiftUI

extension Color {
    /// Un color que cambia entre claro y oscuro.
    init(claro: UInt32, oscuro: UInt32, alfaClaro: Double = 1, alfaOscuro: Double = 1) {
        self.init(uiColor: UIColor { rasgos in
            let (hex, alfa) = rasgos.userInterfaceStyle == .dark ? (oscuro, alfaOscuro) : (claro, alfaClaro)
            return UIColor(red: CGFloat((hex >> 16) & 0xFF) / 255, green: CGFloat((hex >> 8) & 0xFF) / 255,
                           blue: CGFloat(hex & 0xFF) / 255, alpha: alfa)
        })
    }
}

enum Tema {
    static let fondo = Color(claro: 0xECECEA, oscuro: 0x161615)
    static let tarjeta = Color(claro: 0xF6F6F4, oscuro: 0x21211F)
    static let borde = Color(claro: 0xE2E2DF, oscuro: 0x30302D)
    static let texto = Color(claro: 0x1A1A1C, oscuro: 0xEDEDEA)
    static let secundario = Color(claro: 0x6B6B70, oscuro: 0xA09F9A)
    static let suave = Color(claro: 0xE3E3E0, oscuro: 0x2C2C29)
    static let principalFondo = Color(claro: 0x1A1A1C, oscuro: 0xEDEDEA)
    static let principalTexto = Color(claro: 0xFFFFFF, oscuro: 0x161615)
    static let verde = Color(claro: 0x1F9D55, oscuro: 0x3FBF7F)
    static let interruptor = Color(claro: 0x1F9D55, oscuro: 0x30B26E)
    static let rojo = Color(claro: 0xB42318, oscuro: 0xF0614F)
    static let ambarTexto = Color(claro: 0x8A4A06, oscuro: 0xF0A04B)
    static let ambarFondo = Color(claro: 0xC47014, oscuro: 0xF0A04B, alfaClaro: 0.12, alfaOscuro: 0.13)
    static let panico = Color(red: 0xB4 / 255, green: 0x23 / 255, blue: 0x18 / 255)

    // Letra (Geist → sistema; Geist Mono → monoespaciada del sistema)
    static func letra(_ tamano: CGFloat, _ peso: Font.Weight = .regular) -> Font { .system(size: tamano, weight: peso) }
    static func mono(_ tamano: CGFloat, _ peso: Font.Weight = .regular) -> Font {
        .system(size: tamano, weight: peso, design: .monospaced)
    }
    static let tituloGrande = Font.system(size: 34, weight: .bold)
    static let cabecera = Font.system(size: 13, weight: .semibold)
}

// MARK: - Estados de Jarvis (la esfera y los textos)

enum EstadoJarvis: String, Codable {
    case reposo, escuchando, pensando, trabajando, hablando, error, permiso

    var color: Color {
        switch self {
        case .reposo: Color(claro: 0x8A8A8F, oscuro: 0xA3A39E)
        case .escuchando: Color(claro: 0x1E9C90, oscuro: 0x1E9C90)
        case .pensando, .trabajando: Color(claro: 0x6E50E8, oscuro: 0x8B72FF)
        case .hablando: Color(claro: 0xE2661F, oscuro: 0xE2661F)
        case .error, .permiso: Color(claro: 0xB42318, oscuro: 0xE5533F)
        }
    }
}

// MARK: - Piezas

/// Cabecera de sección: «MAC ENLAZADO», «SEGURIDAD»…
struct Cabecera: View {
    let texto: String
    var body: some View {
        Text(texto.uppercased()).font(Tema.cabecera).kerning(0.5).foregroundStyle(Tema.secundario)
            .frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 4)
    }
}

/// Tarjeta del diseño: fondo cálido, borde fino, radio 18–22.
struct Tarjeta<Contenido: View>: View {
    var radio: CGFloat = 20
    @ViewBuilder var contenido: Contenido
    var body: some View {
        VStack(alignment: .leading, spacing: 0) { contenido }
            .background(Tema.tarjeta, in: RoundedRectangle(cornerRadius: radio, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: radio, style: .continuous).stroke(Tema.borde, lineWidth: 1))
    }
}

/// Botón principal (56 de alto, píldora): «Desbloquear con Face ID», «Empezar», «Parar esta tarea»…
struct BotonPrincipal: View {
    let texto: String
    var icono: String? = nil
    var color: Color = Tema.principalFondo
    var colorTexto: Color = Tema.principalTexto
    let accion: () -> Void
    var body: some View {
        Button(action: accion) {
            HStack(spacing: 10) {
                if let icono { Image(systemName: icono).font(.system(size: 18, weight: .semibold)) }
                Text(texto).font(Tema.letra(17, .semibold))
            }
            .frame(maxWidth: .infinity, minHeight: 56)
            .foregroundStyle(colorTexto)
            .background(color, in: Capsule())
        }
        .buttonStyle(.plain)
    }
}

/// Botón secundario (52 de alto): «Abrir Tailscale», «Reintentar», «No»…
struct BotonSecundario: View {
    let texto: String
    var icono: String? = nil
    let accion: () -> Void
    var body: some View {
        Button(action: accion) {
            HStack(spacing: 8) {
                if let icono { Image(systemName: icono) }
                Text(texto).font(Tema.letra(16, .semibold))
            }
            .frame(maxWidth: .infinity, minHeight: 52)
            .foregroundStyle(Tema.texto)
            .background(Tema.tarjeta, in: Capsule())
            .overlay(Capsule().stroke(Tema.borde, lineWidth: 1))
        }
        .buttonStyle(.plain)
    }
}

/// Botón redondo de cristal (historial, ajustes, «+», volver).
struct BotonCristal: View {
    let icono: String
    var tamano: CGFloat = 44
    let accion: () -> Void
    var body: some View {
        Button(action: accion) {
            Image(systemName: icono).font(.system(size: 17, weight: .medium)).foregroundStyle(Tema.texto)
                .frame(width: tamano, height: tamano)
        }
        .buttonStyle(.plain)
        .glassEffect(.regular.interactive(), in: Circle())
    }
}

/// «‹ Jarvis», «‹ Tareas»: volver, en píldora de cristal.
struct BotonVolver: View {
    let texto: String
    @Environment(\.dismiss) private var cerrar
    var body: some View {
        Button { cerrar() } label: {
            HStack(spacing: 6) {
                Image(systemName: "chevron.left").font(.system(size: 15, weight: .semibold))
                Text(texto).font(Tema.letra(16, .medium))
            }
            .foregroundStyle(Tema.texto).padding(.horizontal, 16).frame(height: 44)
        }
        .buttonStyle(.plain)
        .glassEffect(.regular.interactive(), in: Capsule())
    }
}

/// Ficha de estado de una tarea: Trabajando / Hecho / Error / Parado.
struct FichaEstado: View {
    let estado: String
    var body: some View {
        let (texto, fondo, color, punto) = Self.estilo(estado)
        HStack(spacing: 6) {
            Circle().fill(punto).frame(width: 7, height: 7)
            Text(texto).font(Tema.letra(13, .semibold)).foregroundStyle(color)
        }
        .padding(.horizontal, 10).padding(.vertical, 5)
        .background(fondo, in: Capsule())
    }

    static func estilo(_ e: String) -> (String, Color, Color, Color) {
        switch e {
        case "trabajando":
            ("Trabajando", Color(claro: 0x6E50E8, oscuro: 0x9B85FF, alfaClaro: 0.10, alfaOscuro: 0.16),
             Color(claro: 0x5A3DD0, oscuro: 0xB9A8FF), Color(claro: 0x6E50E8, oscuro: 0x9B85FF))
        case "hecho":
            ("Hecho", Color(claro: 0x1F9D55, oscuro: 0x3FBF7F, alfaClaro: 0.10, alfaOscuro: 0.14),
             Color(claro: 0x17713E, oscuro: 0x6FD3A0), Color(claro: 0x1F9D55, oscuro: 0x3FBF7F))
        case "error":
            ("Error", Color(claro: 0xB42318, oscuro: 0xF0614F, alfaClaro: 0.08, alfaOscuro: 0.15),
             Color(claro: 0xB42318, oscuro: 0xF58A7C), Color(claro: 0xB42318, oscuro: 0xF0614F))
        default:
            ("Parado", Color(claro: 0x000000, oscuro: 0xFFFFFF, alfaClaro: 0.05, alfaOscuro: 0.08),
             Color(claro: 0x5E5E63, oscuro: 0xA09F9A), Color(claro: 0x8A8A8F, oscuro: 0x7A7A76))
        }
    }
}

/// Fila de ajustes con interruptor verde.
struct FilaInterruptor: View {
    let texto: String
    @Binding var valor: Bool
    var body: some View {
        Toggle(isOn: $valor) { Text(texto).font(Tema.letra(16)).foregroundStyle(Tema.texto) }
            .tint(Tema.interruptor).padding(.horizontal, 18).frame(minHeight: 56)
    }
}

struct Separador: View {
    var body: some View { Rectangle().fill(Tema.borde).frame(height: 1) }
}

extension Date {
    var horaCorta: String { formatted(.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits)) }
}

func duracion(_ segundos: TimeInterval) -> String {
    let s = max(0, Int(segundos))
    return s >= 3600 ? String(format: "%d:%02d:%02d", s / 3600, s / 60 % 60, s % 60) : String(format: "%d:%02d", s / 60, s % 60)
}
