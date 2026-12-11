// 7. Ver el Mac: una captura bajo pedido (GET /captura), con zoom. Solo mirar: desde aquí no se controla el Mac.
import SwiftUI

struct VerMac: View {
    @State private var imagen: UIImage?
    @State private var hora: Date?
    @State private var cargando = false
    @State private var error: String?
    @State private var pantallas: [Pantalla] = []
    @State private var pantalla = 1
    @State private var zoom: CGFloat = 1
    @State private var zoomBase: CGFloat = 1
    @State private var desplazado: CGSize = .zero
    @State private var desplazadoBase: CGSize = .zero

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Tu Mac").font(Tema.tituloGrande).kerning(-0.8).foregroundStyle(Tema.texto)
                    TimelineView(.periodic(from: .now, by: 5)) { _ in
                        Text(hora.map { "Captura de las \($0.formatted(date: .omitted, time: .standard)) · hace \(hace($0))" } ?? "Sin captura todavía")
                            .font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                    }
                }
                Spacer()
                Button { Task { await cargar() } } label: {
                    Label(cargando ? "…" : "Actualizar", systemImage: "arrow.clockwise").font(Tema.letra(15, .medium))
                        .foregroundStyle(Tema.texto).padding(.horizontal, 16).frame(height: 44)
                }
                .buttonStyle(.plain).glassEffect(.regular.interactive(), in: Capsule()).disabled(cargando)
            }
            if pantallas.count > 1 {
                Picker("Pantalla", selection: $pantalla) {
                    ForEach(pantallas) { p in Text(p.nombre).tag(p.n) }
                }
                .pickerStyle(.segmented)
                .onChange(of: pantalla) { Task { await cargar() } }
            }
            GeometryReader { g in
                ZStack(alignment: .topLeading) {
                    Tema.tarjeta
                    if let imagen {
                        Image(uiImage: imagen).resizable().scaledToFit()
                            .frame(width: g.size.width, height: g.size.height)
                            .scaleEffect(zoom).offset(desplazado)
                            .gesture(MagnifyGesture().onChanged { zoom = max(1, min(6, zoomBase * $0.magnification)) }
                                .onEnded { _ in zoomBase = zoom; if zoom == 1 { desplazado = .zero; desplazadoBase = .zero } })
                            .simultaneousGesture(DragGesture().onChanged { v in
                                guard zoom > 1 else { return }
                                desplazado = CGSize(width: desplazadoBase.width + v.translation.width,
                                                    height: desplazadoBase.height + v.translation.height)
                            }.onEnded { _ in desplazadoBase = desplazado })
                        if zoom > 1.05 {
                            Text(String(format: "%.1f×", zoom)).font(Tema.mono(12, .semibold)).padding(.horizontal, 10).padding(.vertical, 5)
                                .glassEffect(.regular, in: Capsule()).padding(12)
                        }
                    } else {
                        VStack(spacing: 10) {
                            if cargando { ProgressView() } else {
                                Image(systemName: "desktopcomputer").font(.system(size: 34)).foregroundStyle(Tema.secundario)
                                Text(error ?? "Pulsa Actualizar para ver la pantalla.").font(Tema.letra(15))
                                    .foregroundStyle(Tema.secundario).multilineTextAlignment(.center)
                            }
                        }
                        .frame(maxWidth: .infinity, maxHeight: .infinity).padding()
                    }
                }
                .clipShape(RoundedRectangle(cornerRadius: 22, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 22, style: .continuous).stroke(Tema.borde))
            }
            HStack {
                Text("Solo para mirar. Pellizca para acercar.").font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                Spacer()
                BotonCristal(icono: "minus", tamano: 40) { withAnimation { zoom = max(1, zoom - 0.5); zoomBase = zoom; if zoom == 1 { desplazado = .zero; desplazadoBase = .zero } } }
                BotonCristal(icono: "plus", tamano: 40) { withAnimation { zoom = min(6, zoom + 0.5); zoomBase = zoom } }
            }
        }
        .padding(.horizontal, 16).padding(.top, 20).padding(.bottom, 8)
        .background(Tema.fondo)
        .task {
            struct R: Decodable { var pantallas: [Pantalla] }
            pantallas = (try? await Cliente.compartido.pedir("GET", "/pantallas", como: R.self))?.pantallas ?? []
            if imagen == nil { await cargar() }
        }
    }

    private func cargar() async {
        cargando = true
        error = nil
        do {
            let (datos, _) = try await Cliente.compartido.pedirDatos("GET", "/captura?pantalla=\(pantalla)", tiempo: 30)
            imagen = UIImage(data: datos)
            hora = Date()
            zoom = 1; zoomBase = 1; desplazado = .zero; desplazadoBase = .zero
        } catch {
            self.error = error.localizedDescription
        }
        cargando = false
    }

    private func hace(_ d: Date) -> String {
        let s = Int(Date().timeIntervalSince(d))
        return s < 60 ? "\(s) s" : "\(s / 60) min"
    }
}
