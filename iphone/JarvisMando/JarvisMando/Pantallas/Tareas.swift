// 6. Tareas en marcha y su detalle (línea de tiempo de pasos, resultado y «Parar esta tarea»).
import SwiftUI

struct TareasLista: View {
    @Environment(Jarvis.self) private var jarvis
    let irAJarvis: () -> Void

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    Text("Tareas").font(Tema.tituloGrande).kerning(-0.8).foregroundStyle(Tema.texto)
                    let hoy = jarvis.tareas.filter { Calendar.current.isDateInToday(Date(timeIntervalSince1970: $0.creado)) }
                    Text("\(jarvis.enMarcha) en marcha · \(hoy.count) de hoy").font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                        .padding(.bottom, 8)
                    if jarvis.tareas.isEmpty {
                        vacio
                    } else {
                        ForEach(jarvis.tareas) { t in
                            NavigationLink(value: t) { fila(t) }.buttonStyle(.plain)
                        }
                    }
                }
                .padding(.horizontal, 16).padding(.top, 20)
            }
            .background(Tema.fondo)
            .refreshable { await jarvis.cargarTareas() }
            .navigationDestination(for: Tarea.self) { t in TareaDetalle(id: t.id) }
            .toolbar(.hidden, for: .navigationBar)
        }
    }

    private func fila(_ t: Tarea) -> some View {
        Tarjeta(radio: 18) {
            HStack(alignment: .top, spacing: 12) {
                VStack(alignment: .leading, spacing: 8) {
                    Text(t.titulo).font(Tema.letra(16, .semibold)).foregroundStyle(Tema.texto).lineLimit(2)
                    HStack(spacing: 10) {
                        FichaEstado(estado: t.estado)
                        Text(duracion((t.fin ?? Date().timeIntervalSince1970) - t.creado)).font(Tema.mono(12)).foregroundStyle(Tema.secundario)
                    }
                    if let ultimo = t.estado == "trabajando" ? t.pasos.last?.texto : (t.resultado.isEmpty ? nil : t.resultado) {
                        Text(ultimo).font(Tema.letra(14)).foregroundStyle(Tema.secundario).lineLimit(2)
                    }
                }
                Spacer()
                Image(systemName: "chevron.right").font(.system(size: 14, weight: .semibold)).foregroundStyle(Tema.secundario)
            }
            .padding(16)
        }
    }

    private var vacio: some View {
        VStack(spacing: 14) {
            Esfera(estado: .reposo, tamano: 110).padding(.top, 60)
            Text("No hay nada en marcha").font(Tema.letra(20, .semibold)).foregroundStyle(Tema.texto)
            Text("Cuando le pidas a Jarvis algo largo, lo verás aquí mientras lo hace.")
                .font(Tema.letra(15)).foregroundStyle(Tema.secundario).multilineTextAlignment(.center)
            BotonPrincipal(texto: "Hablar con Jarvis", icono: "mic.fill", accion: irAJarvis).padding(.top, 10)
        }
        .frame(maxWidth: .infinity).padding(.horizontal, 20)
    }
}

struct TareaDetalle: View {
    @Environment(Jarvis.self) private var jarvis
    let id: String

    var body: some View {
        if let t = jarvis.tareas.first(where: { $0.id == id }) {
            VStack(spacing: 0) {
                ScrollView {
                    VStack(alignment: .leading, spacing: 18) {
                        HStack(alignment: .top) {
                            VStack(alignment: .leading, spacing: 10) {
                                Text(t.titulo).font(Tema.letra(28, .semibold)).foregroundStyle(Tema.texto)
                                TimelineView(.periodic(from: .now, by: 1)) { _ in
                                    HStack(spacing: 10) {
                                        FichaEstado(estado: t.estado)
                                        Text("\(duracion((t.fin ?? Date().timeIntervalSince1970) - t.creado)) · desde las \(Date(timeIntervalSince1970: t.creado).horaCorta)")
                                            .font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                                    }
                                }
                            }
                            Spacer()
                            if t.estado == "trabajando" { Esfera(estado: .trabajando, tamano: 56) }
                        }
                        Tarjeta {
                            VStack(alignment: .leading, spacing: 0) {
                                Cabecera(texto: "Pasos").padding(.bottom, 14)
                                if t.pasos.isEmpty {
                                    Text("Aún no ha empezado.").font(Tema.letra(15)).foregroundStyle(Tema.secundario)
                                }
                                ForEach(Array(t.pasos.enumerated()), id: \.offset) { i, p in
                                    let actual = i == t.pasos.count - 1 && t.estado == "trabajando"
                                    HStack(alignment: .top, spacing: 14) {
                                        VStack(spacing: 0) {
                                            Circle().fill(actual ? EstadoJarvis.trabajando.color : Tema.secundario).frame(width: 10, height: 10)
                                                .padding(.top, 5)
                                            if i < t.pasos.count - 1 { Rectangle().fill(Tema.borde).frame(width: 2).frame(minHeight: 22) }
                                        }
                                        .frame(width: 12)
                                        Text(p.texto).font(Tema.letra(16, actual ? .semibold : .regular)).foregroundStyle(Tema.texto)
                                        Spacer()
                                        Text(Date(timeIntervalSince1970: p.hora).horaCorta).font(Tema.mono(12)).foregroundStyle(Tema.secundario)
                                    }
                                }
                            }
                            .padding(18)
                        }
                        VStack(alignment: .leading, spacing: 8) {
                            Cabecera(texto: "Resultado")
                            Text(t.estado == "trabajando" ? "Aún trabajando. Te aviso cuando acabe." : (t.resultado.isEmpty ? "Sin resultado." : t.resultado))
                                .font(Tema.letra(16)).foregroundStyle(t.estado == "trabajando" ? Tema.secundario : Tema.texto)
                                .textSelection(.enabled)
                        }
                        .padding(18).frame(maxWidth: .infinity, alignment: .leading)
                        .overlay(RoundedRectangle(cornerRadius: 20).stroke(Tema.borde, style: StrokeStyle(lineWidth: 1.2, dash: [5, 4])))
                    }
                    .padding(.horizontal, 16).padding(.top, 8)
                }
                if t.estado == "trabajando" {
                    BotonPrincipal(texto: "Parar esta tarea", icono: "stop.fill") { Task { await jarvis.pararTarea(t.id) } }
                        .padding(.horizontal, 16).padding(.bottom, 12)
                }
            }
            .background(Tema.fondo)
            .navigationBarBackButtonHidden()
            .toolbar { ToolbarItem(placement: .topBarLeading) { BotonVolver(texto: "Tareas") } }
        }
    }
}
