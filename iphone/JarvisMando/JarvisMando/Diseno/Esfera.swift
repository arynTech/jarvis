// La esfera de Jarvis en la app: la misma que la del Mac (Compartido/Bola.swift), con el color y el movimiento de
// cada estado. Lo único propio del iPhone: el error la sacude un momento y sin conexión sale quieta y apagada.
import SwiftUI

struct Esfera: View {
    var estado: EstadoJarvis
    var tamano: CGFloat = 168
    /// Nivel de voz de 0 a 1 (escuchando: el micro; hablando: la voz de Jarvis). nil = como el Mac sin volumen.
    var nivel: Double? = nil
    var apagada = false
    /// El halo de color de detrás (el `.stage::before` del Mac): solo en la grande de la pantalla principal
    var halo = false

    @Environment(\.accessibilityReduceMotion) private var sinMovimiento
    @State private var sacudida: CGFloat = 0

    var body: some View {
        let (modo, color) = aspectoBola(estado.rawValue)
        BolaAnimada(modo: modo, color: color, lado: tamano, nivel: nivel, pausada: sinMovimiento || apagada)
            .background {
                if halo {
                    Circle().fill(RadialGradient(colors: [brillo, brillo.opacity(0)], center: .center,
                                                 startRadius: 0, endRadius: tamano))
                        .frame(width: tamano * 2, height: tamano * 2)
                        .animation(.easeInOut(duration: 0.6), value: estado)
                        .allowsHitTesting(false)
                }
            }
            .offset(x: sacudida)
            .opacity(apagada ? 0.55 : 1)
            .saturation(apagada ? 0 : 1)
            .onChange(of: estado) { _, nuevo in
                guard nuevo == .error, !sinMovimiento else { return }
                withAnimation(.spring(response: 0.12, dampingFraction: 0.2)) { sacudida = tamano * 0.03 }
                withAnimation(.spring(response: 0.3, dampingFraction: 0.4).delay(0.12)) { sacudida = 0 }
            }
            .accessibilityHidden(true)
    }

    /// `--glow` de cada estado en el Mac
    private var brillo: Color {
        switch aspectoBola(estado.rawValue).modo {
        case .thinking: Color(red: 120 / 255, green: 90 / 255, blue: 1, opacity: 0.16)
        case .speaking: Color(red: 1, green: 130 / 255, blue: 70 / 255, opacity: 0.16)
        default: Color(red: 60 / 255, green: 190 / 255, blue: 175 / 255, opacity: 0.16)
        }
    }
}

#Preview {
    VStack(spacing: 20) {
        Esfera(estado: .reposo, tamano: 260)
        HStack { Esfera(estado: .escuchando, tamano: 60); Esfera(estado: .pensando, tamano: 60)
                 Esfera(estado: .hablando, tamano: 60); Esfera(estado: .error, tamano: 60) }
    }.padding().background(Tema.fondo)
}
