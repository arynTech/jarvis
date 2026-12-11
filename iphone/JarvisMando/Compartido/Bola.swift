// La esfera de puntos de Jarvis, la misma que la de la app del Mac (jarvis/ui/index.html, clase JarvisSphere): 1500
// puntos repartidos con la espiral de Fibonacci, que giran con una inclinación fija y se ondulan con tres ondas. Cada
// estado tiene su velocidad, onda y radio, y al cambiar se pasa de uno a otro poco a poco. Mismos números que el Mac,
// para que se vea igual: si se cambia allí, hay que cambiarlo aquí.
//
// La comparten la app y la extensión (la Dynamic Island): por eso no depende de nada más de la app.
import SwiftUI

/// Los cuatro modos de la esfera del Mac.
enum ModoBola: String, Codable, Hashable {
    case idle, listening, thinking, speaking
}

/// Colores de la esfera del Mac (`COLORS` de index.html) y el rojo de los permisos y errores del iPhone.
enum ColorBola {
    static let verde = Color(red: 0x1E / 255, green: 0x9C / 255, blue: 0x90 / 255)    // reposo y escuchando
    static let violeta = Color(red: 0x6E / 255, green: 0x50 / 255, blue: 0xE8 / 255)  // pensando
    static let naranja = Color(red: 0xE2 / 255, green: 0x66 / 255, blue: 0x1F / 255)  // hablando
    static let rojo = Color(red: 0xD9 / 255, green: 0x3A / 255, blue: 0x2B / 255)     // permiso o error
}

/// Del estado que manda el Mac (o el del iPhone) a cómo se mueve la esfera y de qué color.
func aspectoBola(_ estado: String) -> (modo: ModoBola, color: Color) {
    switch estado {
    case "escuchando": (.listening, ColorBola.verde)
    case "pensando", "trabajando": (.thinking, ColorBola.violeta)
    case "hablando": (.speaking, ColorBola.naranja)
    case "permiso": (.thinking, ColorBola.rojo)
    case "error": (.idle, ColorBola.rojo)
    default: (.idle, ColorBola.verde)
    }
}

/// El motor de la esfera: guarda el giro, la fase de las ondas y los parámetros que se van acercando a los del estado.
final class MotorBola {
    struct Parametros {
        var speed, amp, f1, f2, radius: Double
    }

    static let presets: [ModoBola: Parametros] = [
        .idle: Parametros(speed: 0.22, amp: 0.0, f1: 0, f2: 0, radius: 132),
        .listening: Parametros(speed: 0.30, amp: 0.09, f1: 2.6, f2: 2.1, radius: 132),
        .thinking: Parametros(speed: 0.80, amp: 0.10, f1: 1.7, f2: 1.3, radius: 128),
        .speaking: Parametros(speed: 0.40, amp: 0.075, f1: 3.4, f2: 2.7, radius: 130),
    ]

    /// Distribución de Fibonacci: n puntos uniformes sobre la esfera (el Mac usa 1500).
    static func puntos(_ n: Int) -> [SIMD3<Double>] {
        let ga = Double.pi * (3 - 5.0.squareRoot())
        return (0..<n).map { i in
            let y = 1 - Double(i) / Double(n - 1) * 2, r = (1 - y * y).squareRoot(), th = ga * Double(i)
            return SIMD3(cos(th) * r, y, sin(th) * r)
        }
    }

    private static var cache: [Int: [SIMD3<Double>]] = [:]
    private static func puntosCacheados(_ n: Int) -> [SIMD3<Double>] {
        if let p = cache[n] { return p }
        let p = puntos(n)
        cache[n] = p
        return p
    }

    var cur: Parametros
    var rot = 0.0, p1 = 0.0, p2 = 0.0, t = 0.0
    private var ultimo: Date?

    init(modo: ModoBola = .idle) { cur = MotorBola.presets[modo]! }

    /// Una foto fija (la Dynamic Island no puede animar): el estado ya asentado, en un momento con algo de onda.
    static func quieto(_ modo: ModoBola) -> MotorBola {
        let m = MotorBola(modo: modo)
        m.rot = 0.9; m.t = 1.3
        m.p1 = m.cur.f1 * 1.3; m.p2 = m.cur.f2 * 1.3
        return m
    }

    /// Avanza hasta `ahora`, como `frame()` del Mac: transición suave entre estados y fases que se acumulan.
    func avanzar(hasta ahora: Date, modo: ModoBola) {
        let dt = min(0.05, ultimo.map { ahora.timeIntervalSince($0) } ?? 0)
        ultimo = ahora
        guard dt > 0 else { return }
        t += dt
        let objetivo = MotorBola.presets[modo]!, k = 1 - pow(0.02, dt)
        cur.speed += (objetivo.speed - cur.speed) * k
        cur.amp += (objetivo.amp - cur.amp) * k
        cur.f1 += (objetivo.f1 - cur.f1) * k
        cur.f2 += (objetivo.f2 - cur.f2) * k
        cur.radius += (objetivo.radius - cur.radius) * k
        rot += cur.speed * dt
        p1 += cur.f1 * dt
        p2 += cur.f2 * dt
    }

    /// Dibuja la esfera en un cuadrado de `lado` puntos. `nivel`: volumen 0…1 (el micro al escuchar, la voz al
    /// hablar); nil al hablar = latido simulado, como el Mac cuando no le llega el volumen.
    func dibujar(_ ctx: GraphicsContext, lado: CGFloat, modo: ModoBola, color: Color, nivel: Double?,
                 sobreOscuro: Bool = false) {
        // El Mac la dibuja en 340 px: aquí se escala. En tamaños pequeños, menos puntos y más gordos, para que siga
        // leyéndose como la misma esfera de puntos y no como una mancha.
        let escala = Double(lado) / 340
        let n = escala >= 0.45 ? 1500 : max(260, Int(1500 * escala / 0.45))
        let grosor = (1500 / Double(n)).squareRoot()
        let pts = MotorBola.puntosCacheados(n)

        var voz = 0.0
        if modo == .speaking {
            voz = nivel ?? max(0, sin(t * 5.1) * 0.6 + sin(t * 8.3) * 0.4)
        } else if modo == .listening {
            voz = nivel ?? 0  // escuchando: se ondula con tu voz y en silencio queda lisa
        }
        let R = cur.radius * (1 + 0.035 * voz + (modo == .idle ? 0.012 * sin(t * 1.25) : 0))
        let amp = cur.amp * (modo == .speaking ? 0.6 + 0.8 * voz : modo == .listening ? voz : 1)
        let cr = cos(rot), sr = sin(rot), tilt = -0.32, ct = cos(tilt), st = sin(tilt)
        let S = 340.0

        // Opacidad por profundidad (0.08 + 0.92·d²) en 24 escalones: 24 rellenos en vez de 1500, igual a la vista
        let escalones = 24
        var caminos = [Path](repeating: Path(), count: escalones)
        for p in pts {
            let x = p.x, y = p.y, z = p.z
            var d = 0.0
            if amp > 0.001 {
                d = amp * (sin(3 * x + p1) * sin(2.7 * y + p2) + 0.6 * sin(4.2 * z + 2.1 * x - p2)
                           + 0.35 * sin(6 * y + 5 * z + p1 * 1.6))
            }
            let r = R * (1 + d)
            let X = x * cr + z * sr, Z = -x * sr + z * cr
            let Y2 = y * ct - Z * st, Z2 = y * st + Z * ct
            let f = 560 / (560 - Z2 * r), depth = (Z2 + 1) / 2
            let radio = max(0.22 + 0.4 * depth, (0.55 + 0.95 * depth) * f * grosor * escala)  // ≥ medio píxel
            let cx = (S / 2 + X * r * f) * escala, cy = (S / 2 + Y2 * r * f) * escala
            // Sobre el negro de la Dynamic Island los puntos de atrás casi no se ven: allí empiezan más opacos
            let alfa = sobreOscuro ? 0.35 + 0.65 * depth * depth : 0.08 + 0.92 * depth * depth
            let i = min(escalones - 1, max(0, Int(alfa * Double(escalones))))
            caminos[i].addEllipse(in: CGRect(x: cx - radio, y: cy - radio, width: radio * 2, height: radio * 2))
        }
        for i in 0..<escalones where !caminos[i].isEmpty {
            ctx.fill(caminos[i], with: .color(color.opacity((Double(i) + 0.5) / Double(escalones))))
        }
    }
}

/// La esfera animada (en la app).
struct BolaAnimada: View {
    var modo: ModoBola
    var color: Color
    var lado: CGFloat
    var nivel: Double? = nil
    var pausada = false

    @State private var motor = MotorBola()

    var body: some View {
        TimelineView(.animation(paused: pausada)) { contexto in
            Canvas { ctx, _ in
                motor.avanzar(hasta: contexto.date, modo: modo)
                motor.dibujar(ctx, lado: lado, modo: modo, color: color, nivel: nivel)
            }
        }
        .frame(width: lado, height: lado)
        .animation(.easeInOut(duration: 0.4), value: color)
    }
}

/// La esfera quieta (la Dynamic Island y la pantalla de bloqueo no pueden animar: iOS solo redibuja al cambiar el
/// estado, con su propia transición).
struct BolaQuieta: View {
    var estado: String
    var lado: CGFloat
    var sobreOscuro = true
    var nivel: Double? = nil  // escuchando: tu volumen; cada cambio la dibuja con otra onda (la isla no anima de otra forma)

    var body: some View {
        let (modo, color) = aspectoBola(estado)
        Canvas { ctx, _ in
            let motor = MotorBola.quieto(modo)
            if let nivel { motor.rot += nivel * 1.9; motor.p1 += nivel * 2.3; motor.p2 += nivel * 1.7 }
            motor.dibujar(ctx, lado: lado, modo: modo, color: sobreOscuro ? color.mix(with: .white, by: 0.25) : color,
                          nivel: modo == .listening ? (nivel.map { 0.25 + 0.75 * $0 } ?? 0.6) : nil, sobreOscuro: sobreOscuro)
        }
        .frame(width: lado, height: lado)
    }
}
