// 8. Hoy: el resumen tal como lo diría Jarvis (sin horas), lo del día (las horas solo al tocar) y los avisos y tareas
// programadas de Jarvis, que se pueden cancelar. La agenda sale del Calendario del Mac.
import SwiftUI

struct HoyVista: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var hoy: Hoy?
    @State private var abierta: String?
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 16) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Hoy").font(Tema.tituloGrande).kerning(-0.8).foregroundStyle(Tema.texto)
                    Text(Date().formatted(.dateTime.weekday(.wide).day().month(.wide).locale(Locale(identifier: "es_ES"))))
                        .font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                }
                if let hoy {
                    resumen(hoy)
                    if !hoy.cosas.isEmpty { cosas(hoy.cosas) }
                    Cabecera(texto: "Avisos y tareas de Jarvis").padding(.top, 8)
                    programado(hoy.programado)
                } else if let error {
                    Text(error).font(Tema.letra(15)).foregroundStyle(Tema.secundario)
                } else {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 60)
                }
            }
            .padding(.horizontal, 16).padding(.top, 20).padding(.bottom, 20)
        }
        .background(Tema.fondo)
        .refreshable { await cargar() }
        .task { await cargar() }
    }

    private func resumen(_ h: Hoy) -> some View {
        Tarjeta(radio: 22) {
            VStack(alignment: .leading, spacing: 14) {
                HStack(spacing: 12) {
                    Esfera(estado: .hablando, tamano: 30)
                    Text("Jarvis").font(Tema.letra(16, .semibold)).foregroundStyle(Tema.texto)
                    Spacer()
                    if !h.resumen.isEmpty {
                        Button { jarvis.voz.decir(h.resumen) } label: {
                            Image(systemName: "speaker.wave.2").foregroundStyle(Tema.texto).frame(width: 36, height: 36)
                                .background(Tema.suave, in: Circle())
                        }
                        .buttonStyle(.plain)
                    }
                }
                Text(h.agenda ? (h.resumen.isEmpty ? "Hoy no tienes nada en la agenda." : h.resumen)
                              : "No puedo leer el Calendario del Mac.")
                    .font(Tema.letra(18)).foregroundStyle(Tema.texto).lineSpacing(4)
            }
            .padding(18)
        }
    }

    private func cosas(_ lista: [CosaHoy]) -> some View {
        Tarjeta(radio: 20) {
            ForEach(Array(lista.enumerated()), id: \.offset) { i, c in
                if i > 0 { Separador() }
                Button { withAnimation(.snappy) { abierta = abierta == c.titulo ? nil : c.titulo } } label: {
                    HStack(spacing: 14) {
                        Circle().fill(color(c.tipo)).frame(width: 9, height: 9)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(c.titulo).font(Tema.letra(16)).foregroundStyle(Tema.texto).lineLimit(abierta == c.titulo ? nil : 1)
                            if abierta == c.titulo {
                                Text([c.hora, c.lugar].filter { !$0.isEmpty }.joined(separator: " · "))
                                    .font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                            }
                        }
                        Spacer()
                        Text(c.tipo.capitalizedPrimera).font(Tema.letra(14)).foregroundStyle(Tema.secundario)
                        Image(systemName: abierta == c.titulo ? "chevron.down" : "chevron.right")
                            .font(.system(size: 13, weight: .semibold)).foregroundStyle(Tema.secundario)
                    }
                    .padding(.horizontal, 18).frame(minHeight: 56).contentShape(Rectangle())
                }
                .buttonStyle(.plain)
            }
        }
    }

    private func programado(_ lista: [Programado]) -> some View {
        Tarjeta(radio: 20) {
            if lista.isEmpty {
                Text("No hay nada programado.").font(Tema.letra(15)).foregroundStyle(Tema.secundario).padding(18)
            }
            ForEach(Array(lista.enumerated()), id: \.element.id) { i, p in
                if i > 0 { Separador() }
                HStack(spacing: 14) {
                    Image(systemName: p.cuando.hasPrefix("Cada") || p.cuando.hasPrefix("Todos") || !p.cuando.contains("/")
                          ? "arrow.triangle.2.circlepath" : "bell")
                        .foregroundStyle(Tema.secundario).frame(width: 24)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("\(p.cuando): \(p.texto)").font(Tema.letra(16)).foregroundStyle(Tema.texto)
                        Text(p.tipo == "tarea" ? "La hace Jarvis solo" : "Aviso en el móvil y en el Mac")
                            .font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                    }
                    Spacer()
                    Button("Cancelar") { Task { await cancelar(p) } }
                        .font(Tema.letra(15, .medium)).foregroundStyle(Tema.rojo)
                        .padding(.horizontal, 14).frame(height: 36).background(Tema.suave, in: Capsule())
                        .buttonStyle(.plain)
                }
                .padding(.horizontal, 16).padding(.vertical, 12)
            }
        }
    }

    private func color(_ tipo: String) -> Color {
        switch tipo {
        case "evento": EstadoJarvis.escuchando.color
        case "tarea": EstadoJarvis.pensando.color
        default: Tema.secundario
        }
    }

    private func cargar() async {
        do { hoy = try await Cliente.compartido.pedir("GET", "/hoy") } catch { self.error = error.localizedDescription }
    }

    private func cancelar(_ p: Programado) async {
        _ = try? await Cliente.compartido.pedirDatos("DELETE", "/programado/\(p.id)")
        await cargar()
    }
}
