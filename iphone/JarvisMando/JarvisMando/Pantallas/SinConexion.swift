// 3. Sin conexión: el Mac no responde. La cadena «Este iPhone → Red privada → Mac» enseña dónde está el problema,
// para que se vea que no es un fallo de la app.
import SwiftUI

struct SinConexion: View {
    @Environment(Jarvis.self) private var jarvis
    @Environment(\.openURL) private var abrir
    @State private var probando = false

    private var sinRed: Bool { jarvis.conexion == .sinTailscale }

    var body: some View {
        VStack(spacing: 0) {
            Spacer()
            Esfera(estado: .reposo, tamano: 150, apagada: true)
            Text(sinRed ? "Activa Tailscale" : "Tu Mac está apagado o dormido")
                .font(Tema.letra(28, .semibold)).foregroundStyle(Tema.texto).multilineTextAlignment(.center).padding(.top, 24)
            Text(sinRed ? "Jarvis llega a tu Mac por tu red privada, y ahora está apagada en este iPhone."
                        : "La red va bien, pero el Mac no contesta. Enciéndelo o despiértalo y vuelve a probar.")
                .font(Tema.letra(16)).foregroundStyle(Tema.secundario).multilineTextAlignment(.center).padding(.top, 10)
            Tarjeta {
                fila("iphone", "Este iPhone", "Bien", .bien)
                Separador()
                fila("network", "Red privada (Tailscale)", sinRed ? "Apagada" : "Bien", sinRed ? .mal : .bien)
                Separador()
                fila("desktopcomputer", jarvis.nombreMac, sinRed ? "Sin saber" : "No contesta", sinRed ? .nose : .mal)
            }
            .padding(.top, 24)
            Text("No es un fallo de la app." + (jarvis.ultimoContacto.map { " Último contacto: \(cuando($0))" } ?? ""))
                .font(Tema.letra(13)).foregroundStyle(Tema.secundario).padding(.top, 12)
            Spacer()
            VStack(spacing: 12) {
                if sinRed {
                    BotonPrincipal(texto: "Abrir Tailscale", icono: "arrow.up.forward.app") { abrir(URL(string: "tailscale://")!) }
                }
                BotonSecundario(texto: probando ? "Probando…" : "Reintentar", icono: "arrow.clockwise") { reintentar() }
            }
        }
        .padding(.horizontal, 20).padding(.bottom, 24)
    }

    private enum Marca { case bien, mal, nose }

    private func fila(_ icono: String, _ titulo: String, _ estado: String, _ marca: Marca) -> some View {
        HStack(spacing: 12) {
            Image(systemName: icono).frame(width: 24).foregroundStyle(Tema.secundario)
            Text(titulo).font(Tema.letra(15)).foregroundStyle(Tema.texto)
            Spacer()
            Text(estado).font(Tema.letra(14)).foregroundStyle(Tema.secundario)
            switch marca {
            case .bien: Image(systemName: "checkmark.circle.fill").foregroundStyle(Tema.verde)
            case .mal: Image(systemName: "exclamationmark.circle.fill").foregroundStyle(Tema.ambarTexto)
            case .nose: Circle().stroke(Tema.secundario, style: StrokeStyle(lineWidth: 1.5, dash: [3, 3])).frame(width: 18, height: 18)
            }
        }
        .padding(.horizontal, 16).frame(minHeight: 52)
    }

    private func cuando(_ d: Date) -> String {
        Calendar.current.isDateInToday(d) ? "hoy, \(d.horaCorta)" : d.formatted(.dateTime.day().month().hour().minute())
    }

    private func reintentar() {
        probando = true
        Task {
            jarvis.parar()
            jarvis.conexion = .comprobando
            jarvis.empezar()
            try? await Task.sleep(for: .seconds(1.5))
            probando = false
        }
    }
}
