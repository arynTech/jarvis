// 10. Ajustes: Mac enlazado, seguridad, voz, notificaciones, permisos recordados, registro de actividad y el botón
// de pánico (separado, con confirmación).
import SwiftUI

struct Ajustes: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var registro: [EntradaRegistro] = []
    @State private var permisos: [PermisoRecordado] = []
    @State private var confirmarPanico = false
    @State private var confirmarDesenlazar = false
    @AppStorage("notifTarea") private var notifTarea = true
    @AppStorage("notifAprobacion") private var notifAprobacion = true
    @AppStorage("notifAvisos") private var notifAvisos = true

    var body: some View {
        @Bindable var jarvis = jarvis
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text("Ajustes").font(Tema.tituloGrande).kerning(-0.8).foregroundStyle(Tema.texto).padding(.bottom, 8)

                Cabecera(texto: "Mac enlazado")
                Tarjeta {
                    HStack(spacing: 14) {
                        Image(systemName: "desktopcomputer").font(.system(size: 20)).frame(width: 44, height: 44)
                            .background(Tema.suave, in: RoundedRectangle(cornerRadius: 12))
                        VStack(alignment: .leading, spacing: 2) {
                            Text(jarvis.nombreMac).font(Tema.letra(17, .semibold)).foregroundStyle(Tema.texto)
                            HStack(spacing: 6) { Circle().fill(jarvis.conexion == .conectado ? Tema.verde : Tema.secundario).frame(width: 7, height: 7)
                                Text(jarvis.conexion == .conectado ? "Conectado por Tailscale" : "Sin conexión").font(Tema.letra(14)).foregroundStyle(Tema.secundario) }
                        }
                        Spacer()
                    }
                    .padding(16)
                    Separador()
                    HStack {
                        Text("Última conexión").font(Tema.letra(16))
                        Spacer()
                        Text(jarvis.conexion == .conectado ? "ahora" : (jarvis.ultimoContacto?.horaCorta ?? "—")).font(Tema.mono(13)).foregroundStyle(Tema.secundario)
                    }
                    .padding(.horizontal, 18).frame(minHeight: 52)
                    Separador()
                    Button { confirmarDesenlazar = true } label: {
                        Text("Desenlazar este iPhone").font(Tema.letra(16)).foregroundStyle(Tema.rojo)
                            .frame(maxWidth: .infinity, minHeight: 52, alignment: .leading).padding(.horizontal, 18)
                    }
                    .buttonStyle(.plain)
                }

                Cabecera(texto: "Seguridad").padding(.top, 12)
                Tarjeta {
                    HStack {
                        Text("Face ID al abrir").font(Tema.letra(16))
                        Spacer()
                        Text("Siempre").font(Tema.letra(15)).foregroundStyle(Tema.secundario)
                        Image(systemName: "lock").foregroundStyle(Tema.secundario)
                    }
                    .padding(.horizontal, 18).frame(minHeight: 56)
                    Separador()
                    FilaInterruptor(texto: "Face ID para acciones graves", valor: $jarvis.faceIDGraves)
                    Separador()
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Volver a bloquear").font(Tema.letra(16))
                        Picker("Volver a bloquear", selection: $jarvis.bloqueoSegundos) {
                            Text("Inmediato").tag(0); Text("1 min").tag(60); Text("5 min").tag(300)
                        }
                        .pickerStyle(.segmented)
                    }
                    .padding(18)
                }
                Text("Face ID al abrir no se puede quitar: es lo que protege tu Mac.").font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                    .padding(.horizontal, 4)

                Cabecera(texto: "Voz").padding(.top, 12)
                Tarjeta {
                    FilaInterruptor(texto: "Hablar las respuestas en el iPhone", valor: $jarvis.vozEnIPhone)
                    Separador()
                    HStack(spacing: 12) {
                        Text("Volumen").font(Tema.letra(16))
                        Image(systemName: "speaker").foregroundStyle(Tema.secundario)
                        Slider(value: Binding(get: { Double(jarvis.voz.volumen) }, set: { jarvis.voz.volumen = Float($0) }))
                            .tint(Tema.texto)
                        Image(systemName: "speaker.wave.2").foregroundStyle(Tema.secundario)
                    }
                    .padding(.horizontal, 18).frame(minHeight: 56)
                }

                Cabecera(texto: "Notificaciones").padding(.top, 12)
                Tarjeta {
                    FilaInterruptor(texto: "Tarea terminada", valor: $notifTarea)
                    Separador()
                    FilaInterruptor(texto: "Aprobación pendiente", valor: $notifAprobacion)
                    Separador()
                    FilaInterruptor(texto: "Avisos", valor: $notifAvisos)
                }
                Text("«Avisos» son los recordatorios que le pides a Jarvis («avísame a las 6 de…»). Llegan aunque la app esté cerrada.")
                    .font(Tema.letra(13)).foregroundStyle(Tema.secundario).padding(.horizontal, 6)

                Cabecera(texto: "Permisos recordados").padding(.top, 12)
                Tarjeta {
                    if permisos.isEmpty {
                        Text("Nada todavía. Cuando permitas algo «siempre», saldrá aquí y Jarvis no te lo volverá a preguntar.")
                            .font(Tema.letra(14)).foregroundStyle(Tema.secundario).padding(18)
                    }
                    ForEach(Array(permisos.enumerated()), id: \.element.id) { i, p in
                        if i > 0 { Separador() }
                        HStack(alignment: .top, spacing: 12) {
                            VStack(alignment: .leading, spacing: 3) {
                                Text(p.accion).font(Tema.mono(13)).foregroundStyle(Tema.texto).lineLimit(3)
                                Text("Desde el \(Date(timeIntervalSince1970: p.desde).formatted(.dateTime.day().month())) · usado \(p.veces) \(p.veces == 1 ? "vez" : "veces")")
                                    .font(Tema.letra(12)).foregroundStyle(Tema.secundario)
                            }
                            Spacer()
                            Button("Quitar") { Task { await quitarPermiso(p.id) } }
                                .font(Tema.letra(14, .medium)).foregroundStyle(Tema.rojo).buttonStyle(.plain)
                        }
                        .padding(.horizontal, 18).padding(.vertical, 12)
                    }
                }

                Cabecera(texto: "Registro de actividad").padding(.top, 12)
                Tarjeta {
                    ForEach(Array(registro.prefix(4).enumerated()), id: \.offset) { i, r in
                        if i > 0 { Separador() }
                        FilaRegistro(entrada: r)
                    }
                    if !registro.isEmpty { Separador() }
                    NavigationLink { RegistroCompleto(registro: registro) } label: {
                        HStack {
                            Text("Ver todo el registro").font(Tema.letra(16)).foregroundStyle(Tema.texto)
                            Spacer()
                            Image(systemName: "chevron.right").foregroundStyle(Tema.secundario)
                        }
                        .padding(.horizontal, 18).frame(minHeight: 52)
                    }
                    .buttonStyle(.plain)
                }

                VStack(spacing: 14) {
                    BotonPrincipal(texto: "Cortar el acceso de todos los aparatos", icono: "power", color: Tema.panico,
                                   colorTexto: .white) { confirmarPanico = true }
                    Text("Para a Jarvis en el Mac y anula todas las claves. Te pedirá confirmación, y luego tendrás que volver a enlazar.")
                        .font(Tema.letra(14)).foregroundStyle(Tema.secundario).multilineTextAlignment(.center)
                }
                .padding(18)
                .overlay(RoundedRectangle(cornerRadius: 22).stroke(Tema.rojo.opacity(0.45), lineWidth: 1.5))
                .padding(.top, 24)

                Text("Jarvis \(Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "1.0") (\(Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? "1")) · TestFlight")
                    .font(Tema.mono(12)).foregroundStyle(Tema.secundario).frame(maxWidth: .infinity).padding(.vertical, 20)
            }
            .padding(.horizontal, 16).padding(.top, 8)
        }
        .background(Tema.fondo)
        .navigationBarBackButtonHidden()
        .toolbar { ToolbarItem(placement: .topBarLeading) { BotonVolver(texto: "Jarvis") } }
        .task { await cargar() }
        .onChange(of: [notifTarea, notifAprobacion, notifAvisos]) { Push.mandarToken() }
        .alert("¿Cortar todo el acceso?", isPresented: $confirmarPanico) {
            Button("Cortar el acceso", role: .destructive) { Task { await jarvis.panico() } }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("Jarvis se para en el Mac y se anulan las claves de todos tus aparatos. Para volver, tendrás que enlazar de nuevo.")
        }
        .alert("¿Desenlazar este iPhone?", isPresented: $confirmarDesenlazar) {
            Button("Desenlazar", role: .destructive) { Task { await jarvis.desenlazar() } }
            Button("Cancelar", role: .cancel) {}
        } message: {
            Text("Para volver a usar Jarvis desde aquí tendrás que escanear otro código en el Mac.")
        }
    }

    private func cargar() async {
        struct R: Decodable { var registro: [EntradaRegistro] }
        struct P: Decodable { var permisos: [PermisoRecordado] }
        registro = (try? await Cliente.compartido.pedir("GET", "/registro?n=100", como: R.self))?.registro ?? []
        permisos = (try? await Cliente.compartido.pedir("GET", "/permisos", como: P.self))?.permisos ?? []
    }

    private func quitarPermiso(_ id: String) async {
        _ = try? await Cliente.compartido.pedirDatos("DELETE", "/permisos/\(id)")
        await cargar()
    }
}

struct FilaRegistro: View {
    let entrada: EntradaRegistro
    var body: some View {
        HStack(alignment: .top, spacing: 14) {
            Text(Date(timeIntervalSince1970: entrada.hora).horaCorta).font(Tema.mono(13)).foregroundStyle(Tema.secundario)
            VStack(alignment: .leading, spacing: 2) {
                Text(entrada.tipo.capitalizedPrimera).font(Tema.letra(13, .semibold)).foregroundStyle(color)
                Text(entrada.texto).font(Tema.letra(15)).foregroundStyle(Tema.texto)
            }
            Spacer()
        }
        .padding(.horizontal, 18).padding(.vertical, 12)
    }

    private var color: Color {
        let t = entrada.tipo
        if t.contains("denegada") || t.contains("pánico") || t.contains("bloqueo") { return Tema.rojo }
        if t.contains("caducada") || t.contains("sin conexión") { return Tema.ambarTexto }
        if t.contains("permitida") || t == "enlace" { return Tema.verde }
        return Tema.secundario
    }
}

struct RegistroCompleto: View {
    let registro: [EntradaRegistro]
    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text("Registro").font(Tema.tituloGrande).foregroundStyle(Tema.texto)
                Tarjeta {
                    ForEach(Array(registro.enumerated()), id: \.offset) { i, r in
                        if i > 0 { Separador() }
                        FilaRegistro(entrada: r)
                    }
                }
            }
            .padding(.horizontal, 16)
        }
        .background(Tema.fondo)
        .navigationBarBackButtonHidden()
        .toolbar { ToolbarItem(placement: .topBarLeading) { BotonVolver(texto: "Ajustes") } }
    }
}

