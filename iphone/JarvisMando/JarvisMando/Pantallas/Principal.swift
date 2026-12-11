// 4. Principal: hablar con Jarvis. Esfera, estado, «Voz en el iPhone», conversación, pasos en vivo y, abajo, «+»,
// el campo de escribir y el micro (mantener = hablar mientras pulsas; un toque = escucha hasta que te callas).
// Ocupado: el micro pasa a «■ Parar». Con texto escrito: flecha de enviar.
import PhotosUI
import SwiftUI

struct Principal: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var escrito = ""
    @State private var pasosAbiertos = true
    @State private var foto: PhotosPickerItem?
    @State private var adjuntos: [String] = []
    @State private var eligiendo = false
    @FocusState private var escribiendo: Bool

    var body: some View {
        NavigationStack {
            VStack(spacing: 0) {
                barraSuperior
                ScrollViewReader { lector in
                    ScrollView {
                        VStack(spacing: 0) {
                            cabecera
                            conversacion.padding(.top, 20)
                            Color.clear.frame(height: 1).id("fin")
                        }
                        .padding(.horizontal, 16)
                    }
                    .scrollIndicators(.hidden)
                    .mask(LinearGradient(stops: [.init(color: .clear, location: 0), .init(color: .black, location: 0.04),
                                                 .init(color: .black, location: 1)], startPoint: .top, endPoint: .bottom))
                    .onChange(of: jarvis.mensajes.count) { withAnimation { lector.scrollTo("fin", anchor: .bottom) } }
                    .onChange(of: jarvis.tareaEnCurso?.pasos.count) { withAnimation { lector.scrollTo("fin", anchor: .bottom) } }
                }
                barraInferior
            }
            .background(Tema.fondo)
            .toolbar(.hidden, for: .navigationBar)
            .navigationDestination(for: String.self) { destino in
                if destino == "historial" { Historial() } else { Ajustes() }
            }
        }
        // La isla sigue lo que pasa en el iPhone (escuchar, hablar), no solo lo que dice el Mac
        .onChange(of: estadoVisible) { jarvis.actualizarIsla() }
        // Abierta con «Hablar con Jarvis» (Siri, Centro de control, Tocar atrás…): a escuchar
        .onAppear { escucharSiLoPiden() }
        .onChange(of: jarvis.quiereEscuchar) { escucharSiLoPiden() }
    }

    private func escucharSiLoPiden() {
        guard jarvis.quiereEscuchar else { return }
        jarvis.quiereEscuchar = false
        guard !jarvis.voz.escuchando else { return }
        Task { await jarvis.voz.escuchar(hastaCallarme: true) { jarvis.oido($0) } }
    }

    // MARK: Arriba

    private var barraSuperior: some View {
        HStack {
            HStack(spacing: 8) {
                Circle().fill(jarvis.conexion == .conectado ? Tema.verde : Tema.secundario).frame(width: 8, height: 8)
                Text(jarvis.nombreMac).font(Tema.letra(16, .medium)).foregroundStyle(Tema.texto)
            }
            .padding(.horizontal, 16).frame(height: 44)
            .glassEffect(.regular, in: Capsule())
            Spacer()
            NavigationLink(value: "historial") { iconoCristal("clock.arrow.circlepath") }.buttonStyle(.plain)
            NavigationLink(value: "ajustes") { iconoCristal("slider.horizontal.3") }.buttonStyle(.plain)
        }
        .padding(.horizontal, 16).padding(.top, 4)
    }

    private func iconoCristal(_ nombre: String) -> some View {
        Image(systemName: nombre).font(.system(size: 17, weight: .medium)).foregroundStyle(Tema.texto)
            .frame(width: 44, height: 44).glassEffect(.regular.interactive(), in: Circle())
    }

    private var estadoVisible: EstadoJarvis {
        if jarvis.voz.escuchando { return .escuchando }
        if jarvis.voz.hablando { return .hablando }
        return jarvis.estado
    }

    private var textoEstado: String {
        if jarvis.voz.escuchando { return "Escuchando" }
        if jarvis.voz.hablando { return "Hablando" }
        switch jarvis.estado {
        case .reposo: return jarvis.mensajes.isEmpty ? "¿Qué necesitas?" : "Libre"
        case .pensando: return "Pensando"
        case .permiso: return "Necesita tu permiso"
        case .error: return jarvis.aviso ?? "Algo ha fallado en el Mac"
        default: return jarvis.textoEstado.isEmpty ? "Trabajando" : jarvis.textoEstado + "…"
        }
    }

    private var cabecera: some View {
        @Bindable var jarvis = jarvis
        return VStack(spacing: 14) {
            Esfera(estado: estadoVisible, tamano: 250,
                   nivel: jarvis.voz.escuchando ? jarvis.voz.nivel : nil, halo: true)
                .padding(.top, 8)
            Text(textoEstado).font(Tema.letra(17, .medium)).foregroundStyle(Tema.texto)
                .contentTransition(.opacity).animation(.easeInOut, value: textoEstado)
            Toggle(isOn: $jarvis.vozEnIPhone) {
                Label("Voz en el iPhone", systemImage: "speaker.wave.2").font(Tema.letra(15)).foregroundStyle(Tema.secundario)
            }
            .tint(Color(claro: 0x1E9C90, oscuro: 0x1E9C90))
            .fixedSize()
            .padding(.leading, 14).padding(.trailing, 6).frame(height: 40)
            .background(Tema.tarjeta, in: Capsule()).overlay(Capsule().stroke(Tema.borde))
            .onChange(of: jarvis.vozEnIPhone) { _, si in if !si { jarvis.voz.callar() } }
        }
    }

    // MARK: Conversación

    private var conversacion: some View {
        VStack(alignment: .leading, spacing: 18) {
            ForEach(jarvis.mensajes) { m in
                if m.rol == "user" {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Tú · \(m.hora.horaCorta)").font(Tema.mono(11)).foregroundStyle(Tema.secundario)
                        Text(m.texto).font(Tema.letra(15)).foregroundStyle(Tema.texto).lineSpacing(3)
                    }
                    .padding(14)
                    .background(Tema.tarjeta, in: RoundedRectangle(cornerRadius: 18, style: .continuous))
                    .overlay(RoundedRectangle(cornerRadius: 18, style: .continuous).stroke(Tema.borde))
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 40)
                } else {
                    VStack(alignment: .leading, spacing: 4) {
                        Text("Jarvis · \(m.hora.horaCorta)").font(Tema.mono(11)).foregroundStyle(Tema.secundario)
                        Text(m.texto).font(Tema.letra(15)).foregroundStyle(Tema.texto).lineSpacing(3).textSelection(.enabled)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading).padding(.trailing, 40)
                }
            }
            if jarvis.voz.escuchando, !jarvis.voz.texto.isEmpty {  // lo que estoy diciendo, en vivo
                Text(jarvis.voz.texto).font(Tema.letra(15)).foregroundStyle(Tema.secundario).padding(14)
                    .overlay(RoundedRectangle(cornerRadius: 18).stroke(EstadoJarvis.escuchando.color,
                                                                      style: StrokeStyle(lineWidth: 1.5, dash: [5, 4])))
                    .frame(maxWidth: .infinity, alignment: .trailing).padding(.leading, 40)
            }
            if let t = jarvis.tareaEnCurso, !t.pasos.isEmpty { LineaPasos(tarea: t, abierta: $pasosAbiertos) }
        }
    }

    // MARK: Abajo

    private var barraInferior: some View {
        VStack(spacing: 6) {
            if !adjuntos.isEmpty {
                HStack {
                    Label("\(adjuntos.count) adjunto\(adjuntos.count == 1 ? "" : "s")", systemImage: "paperclip")
                        .font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                    Button("Quitar") { adjuntos = [] }.font(Tema.letra(13, .semibold))
                    Spacer()
                }
                .padding(.horizontal, 20)
            }
            HStack(spacing: 10) {
                PhotosPicker(selection: $foto, matching: .images) {
                    Image(systemName: "plus").font(.system(size: 20, weight: .medium)).foregroundStyle(Tema.texto)
                        .frame(width: 48, height: 48).glassEffect(.regular.interactive(), in: Circle())
                }
                .onChange(of: foto) { _, item in subir(item) }
                TextField("Escribe a Jarvis", text: $escrito, axis: .vertical)
                    .lineLimit(1...4).font(Tema.letra(16)).focused($escribiendo)
                    .padding(.horizontal, 18).padding(.vertical, 12).frame(minHeight: 48)
                    .background(Tema.tarjeta, in: Capsule()).overlay(Capsule().stroke(Tema.borde))
                    .submitLabel(.send).onSubmit(enviar)
                botonGrande
            }
            .padding(.horizontal, 16)
            if jarvis.voz.escuchando {
                Text("Suelta para enviar · desliza a la izquierda para cancelar")
                    .font(Tema.letra(12)).foregroundStyle(Tema.secundario)
            }
        }
        .padding(.top, 8).padding(.bottom, 8)
    }

    @ViewBuilder private var botonGrande: some View {
        if !escrito.trimmingCharacters(in: .whitespaces).isEmpty {
            Button(action: enviar) {
                Image(systemName: "arrow.up").font(.system(size: 20, weight: .semibold)).foregroundStyle(Tema.principalTexto)
                    .frame(width: 56, height: 56).background(Tema.principalFondo, in: Circle())
            }
            .buttonStyle(.plain)
        } else if jarvis.ocupado {
            Button { Task { await jarvis.pararTarea() } } label: {
                HStack(spacing: 8) {
                    RoundedRectangle(cornerRadius: 4).frame(width: 16, height: 16)
                    Text("Parar").font(Tema.letra(17, .semibold))
                }
                .foregroundStyle(Tema.principalTexto).padding(.horizontal, 22).frame(height: 56)
                .background(Tema.principalFondo, in: Capsule())
            }
            .buttonStyle(.plain)
        } else {
            BotonMicro()
        }
    }

    private func enviar() {
        let texto = escrito
        escrito = ""
        escribiendo = false
        let a = adjuntos
        adjuntos = []
        Task { await jarvis.mandar(texto, adjuntos: a) }
    }

    private func subir(_ item: PhotosPickerItem?) {
        guard let item else { return }
        Task {
            if let datos = try? await item.loadTransferable(type: Data.self),
               let ruta = await jarvis.adjuntar(datos, nombre: "foto-\(Int(Date().timeIntervalSince1970)).jpg") {
                adjuntos.append(ruta)
            }
            foto = nil
        }
    }
}

/// El micro: mantener pulsado = hablar mientras se pulsa (deslizar a la izquierda cancela); un toque = escucha
/// hasta que te callas, y otro toque mientras escucha = para y manda lo dicho. Grabando: verde azulado con un aro
/// que late con la voz.
struct BotonMicro: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var pulsadoDesde: Date?
    @State private var cancelar = false
    @State private var yaEscuchaba = false  // la pulsación ha empezado con el micro ya abierto: es para pararlo

    var body: some View {
        let grabando = jarvis.voz.escuchando
        ZStack {
            if grabando {
                Circle().stroke(EstadoJarvis.escuchando.color.opacity(0.35), lineWidth: 6)
                    .scaleEffect(1 + jarvis.voz.nivel * 0.35)
            }
            Image(systemName: cancelar ? "xmark" : "mic.fill").font(.system(size: 22, weight: .semibold))
                .foregroundStyle(grabando ? .white : Tema.principalTexto)
        }
        .frame(width: 56, height: 56)
        .background(grabando ? EstadoJarvis.escuchando.color : Tema.principalFondo, in: Circle())
        .animation(.easeOut(duration: 0.1), value: jarvis.voz.nivel)
        .gesture(
            DragGesture(minimumDistance: 0)
                .onChanged { g in
                    if pulsadoDesde == nil {
                        pulsadoDesde = Date()
                        yaEscuchaba = jarvis.voz.escuchando || jarvis.voz.arrancando
                        if !yaEscuchaba { empezar() }
                    }
                    cancelar = !yaEscuchaba && g.translation.width < -60
                }
                .onEnded { _ in
                    let toque = Date().timeIntervalSince(pulsadoDesde ?? Date()) < 0.35
                    pulsadoDesde = nil
                    if cancelar { jarvis.voz.terminar(cancelar: true) }
                    else if yaEscuchaba { jarvis.voz.terminar() }  // otro toque: para y manda lo dicho
                    else if !toque { jarvis.voz.terminar() }       // soltar tras mantener pulsado
                    // un toque: sigue escuchando hasta que te callas (Voz corta sola tras 1,6 s de silencio)
                    cancelar = false
                    yaEscuchaba = false
                }
        )
        .sensoryFeedback(.impact, trigger: grabando)
        .accessibilityLabel(grabando ? "Escuchando" : "Hablar con Jarvis")
    }

    private func empezar() {
        Task {
            await jarvis.voz.escuchar(hastaCallarme: true) { jarvis.oido($0) }
        }
    }
}

/// Línea de pasos: desplegada, los hechos con ✓ y el actual en negrita con punto violeta; plegada, solo el actual.
struct LineaPasos: View {
    let tarea: Tarea
    @Binding var abierta: Bool

    var body: some View {
        Tarjeta(radio: 20) {
            TimelineView(.periodic(from: .now, by: 1)) { _ in
                VStack(alignment: .leading, spacing: 10) {
                    Button { withAnimation(.snappy) { abierta.toggle() } } label: {
                        HStack(spacing: 10) {
                            Circle().fill(EstadoJarvis.trabajando.color).frame(width: 8, height: 8)
                            Text(abierta ? "Pasos" : (tarea.pasos.last?.texto ?? "Pasos")).font(Tema.letra(15, .semibold))
                                .foregroundStyle(Tema.texto)
                            Spacer()
                            Text(duracion(Date().timeIntervalSince1970 - tarea.creado)).font(Tema.mono(12)).foregroundStyle(Tema.secundario)
                            Image(systemName: abierta ? "chevron.up" : "chevron.down").font(.system(size: 13, weight: .semibold))
                                .foregroundStyle(Tema.secundario)
                        }
                    }
                    .buttonStyle(.plain)
                    if abierta {
                        ForEach(Array(tarea.pasos.enumerated()), id: \.offset) { i, p in
                            let actual = i == tarea.pasos.count - 1 && tarea.estado == "trabajando"
                            HStack(spacing: 12) {
                                if actual { Circle().fill(EstadoJarvis.trabajando.color).frame(width: 7, height: 7).frame(width: 16) }
                                else { Image(systemName: "checkmark").font(.system(size: 12, weight: .semibold)).foregroundStyle(Tema.secundario).frame(width: 16) }
                                Text(p.texto).font(Tema.letra(15, actual ? .semibold : .regular))
                                    .foregroundStyle(actual ? Tema.texto : Tema.secundario)
                                Spacer()
                                if actual { Text("\(i + 1) de \(tarea.pasos.count)").font(Tema.mono(12)).foregroundStyle(Tema.secundario) }
                            }
                        }
                    }
                }
                .padding(16)
            }
        }
    }
}
