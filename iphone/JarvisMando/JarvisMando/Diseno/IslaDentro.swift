// La isla de dentro de la app. iOS no enseña la actividad en directo de la app que tienes delante, así que con la
// app abierta la isla la dibuja la propia app: una cápsula negra que sale de la Dynamic Island (en un iPhone sin
// isla, flota debajo de la barra de estado) con la bola animada de verdad, igual que en el Mac. Un toque la abre
// con lo que está haciendo y el botón de parar.
import SwiftUI

struct IslaDentro: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var abierta = false
    @State private var hecho: String?  // «Hecho» unos segundos al acabar, como la de iOS

    // Medidas de la Dynamic Island (iPhone 14 Pro en adelante): 126 × 37 pt, a 11 pt del borde
    private let ancho = 126.0, alto = 37.0, margen = 11.0

    var body: some View {
        let (estado, texto) = mostrado
        let activa = estado != "reposo"
        let conIsla = Self.hayIsla
        let (modo, color) = aspectoBola(estado)
        GeometryReader { g in
            let anchoAbierta = min(g.size.width - 22, 380)
            let w = !activa ? ancho : (abierta ? anchoAbierta : 290)
            let h = !activa ? alto : (abierta ? 120 : alto)
            ZStack(alignment: .top) {
                RoundedRectangle(cornerRadius: abierta && activa ? 44 : alto / 2, style: .continuous)
                    .fill(.black)
                    .frame(width: w, height: h)
                    .opacity(activa || conIsla ? 1 : 0)
                if activa {
                    Group {
                        if abierta { abiertaVista(estado: estado, texto: texto, modo: modo, color: color) }
                        else { compacta(estado: estado, modo: modo, color: color) }
                    }
                    .frame(width: w, height: h)
                    .transition(.opacity.animation(.easeIn(duration: 0.2).delay(0.15)))
                }
            }
            .frame(width: w, height: h)
            .contentShape(Rectangle())
            .onTapGesture { withAnimation(.spring(response: 0.42, dampingFraction: 0.78)) { abierta.toggle() } }
            .allowsHitTesting(activa)
            .frame(maxWidth: .infinity)
            .padding(.top, conIsla ? margen : g.safeAreaInsets.top + 4)
            .animation(.spring(response: 0.45, dampingFraction: 0.8), value: activa)
            .animation(.spring(response: 0.45, dampingFraction: 0.8), value: estado)
        }
        .ignoresSafeArea()
        // Como la de iOS: mientras está abierta no caben la hora ni la batería
        .statusBarHidden(activa && conIsla)
        .onChange(of: jarvis.estadoIsla.estado) { antes, ahora in
            // Al acabar una orden, «Hecho» con el principio de la respuesta
            if ahora == "reposo", ["pensando", "trabajando", "hablando"].contains(antes) {
                hecho = jarvis.mensajes.last(where: { $0.rol == "bot" })?.texto ?? ""
                Task {
                    try? await Task.sleep(for: .seconds(3))
                    withAnimation(.spring(response: 0.45, dampingFraction: 0.8)) { hecho = nil; abierta = false }
                }
            } else if ahora != "reposo" {
                hecho = nil
            }
        }
    }

    private var mostrado: (String, String) {
        let e = jarvis.estadoIsla
        if e.estado == "reposo", let hecho { return ("hecho", hecho) }
        return e
    }

    private func compacta(estado: String, modo: ModoBola, color: Color) -> some View {
        HStack(spacing: 0) {
            BolaAnimada(modo: modo, color: color.mix(with: .white, by: 0.2), lado: 28,
                        nivel: estado == "escuchando" ? jarvis.voz.nivel : nil)
                .padding(.leading, 6)
            Spacer(minLength: ancho)
            Text(estado == "permiso" ? "Permiso" : etiquetaIsla(estado))
                .font(Tema.letra(13, .semibold)).foregroundStyle(color.mix(with: .white, by: 0.2))
                .lineLimit(1).minimumScaleFactor(0.8)
                .frame(maxWidth: .infinity, alignment: .trailing)
                .padding(.trailing, 14)
        }
    }

    private func abiertaVista(estado: String, texto: String, modo: ModoBola, color: Color) -> some View {
        HStack(spacing: 14) {
            BolaAnimada(modo: modo, color: color.mix(with: .white, by: 0.2), lado: 56,
                        nivel: estado == "escuchando" ? jarvis.voz.nivel : nil)
            VStack(alignment: .leading, spacing: 3) {
                Text(etiquetaIsla(estado)).font(Tema.letra(16, .semibold)).foregroundStyle(color.mix(with: .white, by: 0.2))
                if !texto.isEmpty {
                    Text(texto).font(Tema.letra(14)).foregroundStyle(.white.opacity(0.75)).lineLimit(2)
                }
            }
            Spacer(minLength: 0)
            if estado != "hecho" {
                Button { parar(estado) } label: {
                    Image(systemName: "stop.fill").font(.system(size: 15, weight: .bold)).foregroundStyle(.white)
                        .frame(width: 44, height: 44).background(Circle().fill(.white.opacity(0.18)))
                }
                .buttonStyle(.plain)
                .accessibilityLabel("Parar")
            }
        }
        // Debajo de la cámara: arriba solo cabe la cápsula negra
        .padding(.horizontal, 18).padding(.top, Self.hayIsla ? 42 : 12).padding(.bottom, 12)
    }

    private func parar(_ estado: String) {
        switch estado {
        case "escuchando": jarvis.voz.terminar(cancelar: true)
        case "hablando": jarvis.voz.callar()
        default: Task { await jarvis.pararTarea() }
        }
        withAnimation(.spring(response: 0.42, dampingFraction: 0.78)) { abierta = false }
    }

    /// ¿Tiene Dynamic Island? Los que la tienen dejan arriba 51 pt o más de zona segura en vertical.
    static var hayIsla: Bool {
        let ventana = UIApplication.shared.connectedScenes.compactMap { ($0 as? UIWindowScene)?.keyWindow }.first
        return (ventana?.safeAreaInsets.top ?? 0) >= 51 && UIDevice.current.userInterfaceIdiom == .phone
    }
}
