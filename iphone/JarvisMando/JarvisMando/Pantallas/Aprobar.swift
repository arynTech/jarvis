// 5. Aprobar una acción grave: qué quiere hacer, por qué es delicado, aviso si lo pide tras leer algo de fuera, el
// comando plegado y «No» / «Permitir». Permitir pide Face ID. Además de lo del diseño: «Permitir siempre» (Jarvis lo
// recuerda y no vuelve a preguntar esa misma acción; se quita en Ajustes › Permisos recordados).
import SwiftUI

struct Aprobar: View {
    @Environment(Jarvis.self) private var jarvis
    @Environment(\.dismiss) private var cerrar
    let aprobacion: Aprobacion
    @State private var verComando = false

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Label("Jarvis necesita tu permiso", systemImage: "exclamationmark.triangle")
                .font(Tema.letra(15, .semibold)).foregroundStyle(Tema.rojo)
            Text(titulo).font(Tema.letra(24, .semibold)).foregroundStyle(Tema.texto).padding(.top, 14)
            if !aprobacion.porque.isEmpty {
                Text(aprobacion.porque).font(Tema.letra(16)).foregroundStyle(Tema.secundario).padding(.top, 8)
            }
            if !aprobacion.fuera.isEmpty {
                HStack(alignment: .top, spacing: 12) {
                    Image(systemName: esWeb ? "globe" : "envelope").font(.system(size: 17))
                    (Text("Esto lo pide después de leer \(esWeb ? "una web" : "un correo").").bold()
                     + Text(" Asegúrate de que lo quieres tú."))
                        .font(Tema.letra(15))
                }
                .foregroundStyle(Tema.ambarTexto).padding(16)
                .background(Tema.ambarFondo, in: RoundedRectangle(cornerRadius: 18))
                .padding(.top, 18)
            }
            VStack(alignment: .leading, spacing: 0) {
                Button { withAnimation(.snappy) { verComando.toggle() } } label: {
                    HStack {
                        Image(systemName: "apple.terminal")
                        Text("Ver el comando exacto").font(Tema.letra(15))
                        Spacer()
                        Image(systemName: verComando ? "chevron.up" : "chevron.down")
                    }
                    .foregroundStyle(Tema.secundario).padding(.horizontal, 16).frame(height: 52)
                }
                .buttonStyle(.plain)
                if verComando {
                    Text(aprobacion.comando).font(Tema.mono(13)).foregroundStyle(Tema.texto).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading).padding(12)
                        .background(Tema.suave, in: RoundedRectangle(cornerRadius: 12)).padding([.horizontal, .bottom], 12)
                }
            }
            .background(Tema.tarjeta.opacity(0.7), in: RoundedRectangle(cornerRadius: 18))
            .overlay(RoundedRectangle(cornerRadius: 18).stroke(Tema.borde))
            .padding(.top, 18)
            Spacer(minLength: 20)
            HStack(spacing: 12) {
                BotonSecundario(texto: "No") { responder("no") }
                BotonPrincipal(texto: "Permitir", icono: "faceid") { responder("una") }
            }
            Button { responder("siempre") } label: {
                Text("Permitir siempre esta acción").font(Tema.letra(15, .semibold)).foregroundStyle(Tema.texto)
                    .frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(.plain).padding(.top, 6)
            Text("Pedido a las \(Date(timeIntervalSince1970: aprobacion.pedido).horaCorta) · si no contestas, no se hace")
                .font(Tema.mono(12)).foregroundStyle(Tema.secundario).frame(maxWidth: .infinity).padding(.top, 6)
        }
        .padding(.horizontal, 24).padding(.top, 28).padding(.bottom, 16)
        .presentationBackground(.regularMaterial)
        .interactiveDismissDisabled()
    }

    private var esWeb: Bool { aprobacion.fuera.lowercased().contains("web") || aprobacion.fuera.lowercased().contains("chrome") }

    /// «run_shell: rm -rf …» → «rm -rf …»; lo legible va arriba, lo exacto en «Ver el comando».
    private var titulo: String {
        let t = aprobacion.que
        if let i = t.firstIndex(of: ":"), t[..<i].allSatisfy({ $0.isLetter || $0 == "_" }) {
            return String(t[t.index(after: i)...]).trimmingCharacters(in: .whitespaces).capitalizedPrimera
        }
        return t.capitalizedPrimera
    }

    private func responder(_ d: String) {
        Task {
            await jarvis.responder(aprobacion, d)
            if jarvis.aprobacion == nil { cerrar() }
        }
    }
}

extension String {
    var capitalizedPrimera: String { prefix(1).uppercased() + dropFirst() }
}
