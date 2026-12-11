// Widget «Hablar»: el micrófono en la pantalla de inicio (pequeño) y en la de bloqueo (redondo). Un toque abre
// Jarvis escuchando (jarvismando://hablar).
import SwiftUI
import WidgetKit

struct MicroEntrada: TimelineEntry { let date: Date }

struct MicroProveedor: TimelineProvider {
    func placeholder(in context: Context) -> MicroEntrada { MicroEntrada(date: .now) }
    func getSnapshot(in context: Context, completion: @escaping (MicroEntrada) -> Void) { completion(MicroEntrada(date: .now)) }
    func getTimeline(in context: Context, completion: @escaping (Timeline<MicroEntrada>) -> Void) {
        completion(Timeline(entries: [MicroEntrada(date: .now)], policy: .never))
    }
}

struct MicroVista: View {
    @Environment(\.widgetFamily) private var familia
    @Environment(\.widgetRenderingMode) private var modo

    var body: some View {
        switch familia {
        case .accessoryCircular:
            ZStack {
                AccessoryWidgetBackground()
                Image(systemName: "mic.fill").font(.title2)
            }
            .widgetAccentable()
        default:
            VStack(spacing: 10) {
                if modo == .fullColor {
                    ZStack {
                        Circle().fill(Color.primary).frame(width: 64, height: 64)
                        Image(systemName: "mic.fill").font(.system(size: 28, weight: .semibold))
                            .foregroundStyle(Color(uiColor: .systemBackground))
                    }
                } else {
                    // Pantalla de inicio transparente o teñida: aro fino y el micrófono, del color que ponga iOS
                    ZStack {
                        Circle().stroke(Color.primary.opacity(0.6), lineWidth: 1.5).frame(width: 64, height: 64)
                        Image(systemName: "mic.fill").font(.system(size: 26, weight: .semibold))
                    }
                    .widgetAccentable()
                }
                Text("Hablar").font(.system(size: 15, weight: .semibold))
            }
        }
    }
}

struct MicroWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "jarvismando.micro", provider: MicroProveedor()) { _ in
            MicroVista()
                .containerBackground(for: .widget) { Color(uiColor: .systemBackground) }
                .widgetURL(URL(string: "jarvismando://hablar"))
        }
        .configurationDisplayName("Hablar con Jarvis")
        .description("Abre Jarvis escuchando.")
        .supportedFamilies([.systemSmall, .accessoryCircular])
    }
}
