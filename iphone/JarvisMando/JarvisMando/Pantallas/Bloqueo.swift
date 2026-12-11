// 1. Bloqueo: siempre al abrir. Lanza Face ID solo al abrir; el botón es para reintentar.
import SwiftUI

struct Bloqueo: View {
    let alEntrar: () -> Void
    @State private var fallo = false
    @State private var probando = false

    var body: some View {
        VStack(spacing: 0) {
            Spacer()
            Esfera(estado: fallo ? .error : .reposo, tamano: 200)
            Text("Jarvis").font(Tema.letra(30, .semibold)).foregroundStyle(Tema.texto).padding(.top, 28)
            Text(fallo ? "No te he reconocido. Vuelve a intentarlo." : "Desbloquea para hablar con Jarvis")
                .font(Tema.letra(16)).foregroundStyle(Tema.secundario).padding(.top, 8)
            if fallo {
                HStack(spacing: 8) {
                    Image(systemName: "faceid")
                    Text("Face ID no ha funcionado").font(Tema.letra(14, .semibold))
                }
                .foregroundStyle(Tema.rojo).padding(.horizontal, 14).padding(.vertical, 8)
                .background(Tema.rojo.opacity(0.1), in: Capsule()).padding(.top, 18)
            }
            Spacer()
            BotonPrincipal(texto: fallo ? "Reintentar" : "Desbloquear con Face ID", icono: "faceid") { probar() }
                .disabled(probando)
            Text("Solo tú puedes abrir Jarvis en este iPhone.")
                .font(Tema.letra(13)).foregroundStyle(Tema.secundario).padding(.top, 14)
        }
        .padding(.horizontal, 20).padding(.bottom, 24)
        .task { probar() }
    }

    private func probar() {
        guard !probando else { return }
        probando = true
        Task {
            let ok = await Jarvis.faceID("Abrir Jarvis")
            probando = false
            withAnimation { fallo = !ok }
            if ok { alEntrar() }
        }
    }
}
