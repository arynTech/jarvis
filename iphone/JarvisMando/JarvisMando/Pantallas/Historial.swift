// 9. Historial: los chats anteriores agrupados por día, con buscador. Al tocar uno se sigue esa conversación.
import SwiftUI

struct Historial: View {
    @Environment(Jarvis.self) private var jarvis
    @Environment(\.dismiss) private var cerrar
    @State private var chats: [Chat] = []
    @State private var buscar = ""
    @State private var cargando = true

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                Text("Historial").font(Tema.tituloGrande).kerning(-0.8).foregroundStyle(Tema.texto)
                HStack {
                    Image(systemName: "magnifyingglass").foregroundStyle(Tema.secundario)
                    TextField("Buscar en tus chats", text: $buscar).font(Tema.letra(16))
                }
                .padding(.horizontal, 14).frame(height: 44).background(Tema.suave, in: RoundedRectangle(cornerRadius: 14))
                let filtrados = buscar.isEmpty ? chats : chats.filter { $0.titulo.localizedCaseInsensitiveContains(buscar) }
                if filtrados.isEmpty && !cargando {
                    Text(buscar.isEmpty ? "Aún no hay chats." : "Nada que coincida.").font(Tema.letra(15))
                        .foregroundStyle(Tema.secundario).frame(maxWidth: .infinity).padding(.top, 40)
                }
                ForEach(grupos(filtrados), id: \.0) { dia, lista in
                    Cabecera(texto: dia).padding(.top, 8)
                    Tarjeta(radio: 20) {
                        ForEach(Array(lista.enumerated()), id: \.element.id) { i, c in
                            if i > 0 { Separador() }
                            Button { abrir(c) } label: {
                                HStack(alignment: .firstTextBaseline) {
                                    VStack(alignment: .leading, spacing: 3) {
                                        Text(c.titulo).font(Tema.letra(16)).foregroundStyle(Tema.texto).lineLimit(2)
                                            .multilineTextAlignment(.leading)
                                        if c.iphone || c.telegram {
                                            Text(c.iphone ? "Desde el iPhone" : "Por Telegram").font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                                        }
                                    }
                                    Spacer()
                                    Text(Date(timeIntervalSince1970: c.cuando).horaCorta).font(Tema.mono(12)).foregroundStyle(Tema.secundario)
                                }
                                .padding(.horizontal, 18).padding(.vertical, 14).contentShape(Rectangle())
                            }
                            .buttonStyle(.plain)
                        }
                    }
                }
            }
            .padding(.horizontal, 16).padding(.top, 8)
        }
        .background(Tema.fondo)
        .navigationBarBackButtonHidden()
        .toolbar { ToolbarItem(placement: .topBarLeading) { BotonVolver(texto: "Jarvis") } }
        .task {
            struct R: Decodable { var chats: [Chat] }
            chats = (try? await Cliente.compartido.pedir("GET", "/historial", como: R.self))?.chats ?? []
            cargando = false
        }
    }

    private func grupos(_ lista: [Chat]) -> [(String, [Chat])] {
        let cal = Calendar.current
        var orden: [String] = [], porDia: [String: [Chat]] = [:]
        for c in lista {
            let d = Date(timeIntervalSince1970: c.cuando)
            let clave = cal.isDateInToday(d) ? "Hoy" : cal.isDateInYesterday(d) ? "Ayer"
                : d.formatted(.dateTime.weekday(.wide).day().locale(Locale(identifier: "es_ES"))).capitalizedPrimera
            if porDia[clave] == nil { orden.append(clave) }
            porDia[clave, default: []].append(c)
        }
        return orden.map { ($0, porDia[$0]!) }
    }

    private func abrir(_ c: Chat) {
        Task {
            struct M: Decodable { var rol: String; var texto: String }
            struct R: Decodable { var mensajes: [M] }
            if let r: R = try? await Cliente.compartido.pedir("POST", "/historial/abrir", cuerpo: ["id": c.id], tiempo: 30) {
                let hora = Date(timeIntervalSince1970: c.cuando)
                jarvis.mensajes = r.mensajes.map { MensajeChat(rol: $0.rol == "user" ? "user" : "bot", texto: $0.texto, hora: hora) }
            }
            cerrar()
        }
    }
}
