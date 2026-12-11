// La extensión de Jarvis fuera de la app:
// - La actividad en directo: Dynamic Island y pantalla de bloqueo mientras Jarvis escucha, piensa, trabaja o habla,
//   con la misma esfera que el Mac (quieta: iOS no deja animar aquí; cambia de forma y color con cada estado).
// - El botón «Jarvis» para el Centro de control y la pantalla de bloqueo, que lo abre escuchando.
// - El widget del micrófono (Microfono.swift), para la pantalla de inicio y la de bloqueo.
import ActivityKit
import AppIntents
import SwiftUI
import WidgetKit

@main
struct IslaJarvis: WidgetBundle {
    var body: some Widget {
        ActividadWidget()
        BotonJarvis()
        MicroWidget()
    }
}

private func etiqueta(_ estado: String) -> String { etiquetaIsla(estado) }

struct ActividadWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: ActividadJarvis.self) { contexto in
            // Pantalla de bloqueo
            HStack(spacing: 14) {
                BolaQuieta(estado: contexto.state.estado, lado: 56, sobreOscuro: false)
                VStack(alignment: .leading, spacing: 3) {
                    Text(etiqueta(contexto.state.estado)).font(.headline).foregroundStyle(aspectoBola(contexto.state.estado).color)
                    if !contexto.state.texto.isEmpty {
                        Text(contexto.state.texto).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                    }
                }
                Spacer(minLength: 0)
                if contexto.state.estado != "hecho" {
                    Button(intent: PararJarvis()) { Image(systemName: "stop.fill") }
                        .buttonStyle(.bordered).tint(.secondary)
                }
            }
            .padding(16)
            .activityBackgroundTint(Color(white: 0.97))
            .activitySystemActionForegroundColor(.black)
        } dynamicIsland: { contexto in
            let estado = contexto.state.estado
            return DynamicIsland {
                DynamicIslandExpandedRegion(.leading) {
                    BolaQuieta(estado: estado, lado: 52, nivel: contexto.state.nivel).padding(.leading, 4)
                }
                DynamicIslandExpandedRegion(.center) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(etiqueta(estado)).font(.headline).foregroundStyle(aspectoBola(estado).color)
                        if !contexto.state.texto.isEmpty {
                            Text(contexto.state.texto).font(.subheadline).foregroundStyle(.white.opacity(0.75)).lineLimit(2)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                DynamicIslandExpandedRegion(.trailing) {
                    if estado != "hecho" {
                        Button(intent: PararJarvis()) { Image(systemName: "stop.fill") }
                            .buttonStyle(.bordered).tint(.white)
                    }
                }
            } compactLeading: {
                BolaQuieta(estado: estado, lado: 24, nivel: contexto.state.nivel)
            } compactTrailing: {
                // Más ancho que el hueco que da iOS, se cortaba por delante («scuchando»): ancho fijo y, si no cabe,
                // la letra encoge
                Text(estado == "permiso" ? "Permiso" : etiqueta(estado))
                    .font(.caption2.weight(.semibold)).foregroundStyle(aspectoBola(estado).color)
                    .lineLimit(1).minimumScaleFactor(0.6).frame(maxWidth: 56, alignment: .trailing)
            } minimal: {
                BolaQuieta(estado: estado, lado: 22, nivel: contexto.state.nivel)
            }
            .keylineTint(aspectoBola(estado).color)
        }
    }
}

/// El botón del Centro de control y de la pantalla de bloqueo: abre Jarvis escuchando.
struct BotonJarvis: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "jarvismando.hablar") {
            ControlWidgetButton(action: HablarConJarvis()) {
                Label("Jarvis", systemImage: "circle.hexagongrid.fill")
            }
        }
        .displayName("Hablar con Jarvis")
        .description("Abre Jarvis escuchando.")
    }
}
