// 2. Enlazar con el Mac (solo la primera vez): Tailscale → código QR (o a mano) → listo.
// El QR lo enseña el Mac con `python -m jarvis.mando --enlazar`: {"u": dirección, "c": código, "n": nombre del Mac}.
import AVFoundation
import SwiftUI

struct Enlazar: View {
    @Environment(Jarvis.self) private var jarvis
    @State private var paso = 1
    @State private var aMano = false
    @State private var url = ""
    @State private var codigo = ""
    @State private var error: String?
    @State private var enviando = false
    @State private var hayTailscale = tailscaleEncendido()
    @State private var listo: Enlace?
    @Environment(\.openURL) private var abrir

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Paso \(paso) de 3").font(Tema.mono(13)).foregroundStyle(Tema.secundario)
            HStack(spacing: 6) {
                ForEach(1...3, id: \.self) { i in
                    Capsule().fill(i <= paso ? Tema.texto : Tema.suave).frame(height: 4)
                }
            }
            .padding(.top, 10).padding(.bottom, 28)
            switch paso {
            case 1: tailscale
            case 2: escanear
            default: terminado
            }
        }
        .padding(.horizontal, 20).padding(.top, 20).padding(.bottom, 24)
        .animation(.easeInOut, value: paso)
    }

    // MARK: Paso 1

    private var tailscale: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Instala y conecta Tailscale").font(Tema.letra(28, .semibold)).foregroundStyle(Tema.texto)
            Text("Tu Mac solo se alcanza por tu red privada. Abre Tailscale en este iPhone y entra con la misma cuenta que en el Mac.")
                .font(Tema.letra(16)).foregroundStyle(Tema.secundario).padding(.top, 10)
            Tarjeta {
                HStack(spacing: 14) {
                    Image(systemName: "network").font(.system(size: 20)).frame(width: 44, height: 44)
                        .background(Tema.suave, in: RoundedRectangle(cornerRadius: 12))
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Tailscale").font(Tema.letra(16, .semibold))
                        Text(hayTailscale ? "Conectado" : "Aún no veo la conexión").font(Tema.letra(14)).foregroundStyle(Tema.secundario)
                    }
                    Spacer()
                    Text(hayTailscale ? "listo" : "esperando").font(Tema.mono(12))
                        .foregroundStyle(hayTailscale ? Tema.verde : Tema.secundario)
                }
                .padding(16)
            }
            .padding(.top, 24)
            Text("Paso al siguiente en cuanto esté conectado.").font(Tema.letra(14)).foregroundStyle(Tema.secundario).padding(.top, 12)
            Spacer()
            VStack(spacing: 12) {
                BotonPrincipal(texto: "Abrir Tailscale", icono: "arrow.up.forward.app") {
                    abrir(URL(string: "tailscale://")!) { ok in if !ok { abrir(URL(string: "https://apps.apple.com/app/tailscale/id1470499037")!) } }
                }
                BotonSecundario(texto: "No lo tengo: ir a la App Store") {
                    abrir(URL(string: "https://apps.apple.com/app/tailscale/id1470499037")!)
                }
            }
        }
        .task {
            while !Task.isCancelled && paso == 1 {
                hayTailscale = tailscaleEncendido()
                if hayTailscale { try? await Task.sleep(for: .seconds(0.8)); paso = 2; return }
                try? await Task.sleep(for: .seconds(1.5))
            }
        }
    }

    // MARK: Paso 2

    private var escanear: some View {
        VStack(alignment: .leading, spacing: 0) {
            Text("Escanea el código que sale en el Mac").font(Tema.letra(28, .semibold)).foregroundStyle(Tema.texto)
            Text("En el Mac, saca el código con «python -m jarvis.mando --enlazar» en la carpeta de Jarvis.").font(Tema.letra(16))
                .foregroundStyle(Tema.secundario).padding(.top, 10)
            if aMano {
                VStack(spacing: 12) {
                    campo("Dirección del Mac", texto: $url, teclado: .URL)
                    campo("Código (8 letras)", texto: $codigo, teclado: .asciiCapable)
                }
                .padding(.top, 24)
            } else {
                EscanerQR { leido in usarQR(leido) }
                    .frame(maxWidth: .infinity).aspectRatio(1, contentMode: .fit)
                    .clipShape(RoundedRectangle(cornerRadius: 28, style: .continuous))
                    .overlay(MarcoQR().padding(40))
                    .overlay(alignment: .bottom) {
                        Text("Apunta al código de la pantalla del Mac").font(Tema.letra(14, .medium)).foregroundStyle(.white)
                            .padding(.bottom, 16)
                    }
                    .padding(.top, 24)
            }
            if let error {
                Text(error).font(Tema.letra(14)).foregroundStyle(Tema.rojo).padding(.top, 12)
            }
            Spacer()
            if aMano {
                BotonPrincipal(texto: enviando ? "Enlazando…" : "Enlazar") { enviar() }
                    .disabled(enviando || url.isEmpty || codigo.count < 8)
                    .padding(.bottom, 12)
            }
            BotonSecundario(texto: aMano ? "Escanear el código" : "Escribir el código a mano", icono: aMano ? "qrcode.viewfinder" : "keyboard") {
                aMano.toggle(); error = nil
            }
            Text("El código vale una sola vez y caduca en 5 minutos.").font(Tema.letra(13)).foregroundStyle(Tema.secundario)
                .frame(maxWidth: .infinity).padding(.top, 12)
        }
        .onAppear {
            #if targetEnvironment(simulator)
            aMano = true
            if url.isEmpty { url = "http://127.0.0.1:8767" }
            #endif
        }
    }

    private func campo(_ titulo: String, texto: Binding<String>, teclado: UIKeyboardType) -> some View {
        TextField(titulo, text: texto)
            .keyboardType(teclado).textInputAutocapitalization(teclado == .URL ? .never : .characters)
            .autocorrectionDisabled().font(Tema.letra(17))
            .padding(.horizontal, 18).frame(height: 56)
            .background(Tema.tarjeta, in: RoundedRectangle(cornerRadius: 18))
            .overlay(RoundedRectangle(cornerRadius: 18).stroke(Tema.borde))
    }

    private func usarQR(_ texto: String) {
        guard !enviando, listo == nil, let d = texto.data(using: .utf8),
              let j = try? JSONSerialization.jsonObject(with: d) as? [String: String],
              let u = j["u"], let c = j["c"] else { return }
        url = u; codigo = c
        enviar()
    }

    private func enviar() {
        enviando = true; error = nil
        Task {
            do {
                listo = try await jarvis.enlazar(url: url, codigo: codigo)
                paso = 3
            } catch {
                self.error = error.localizedDescription
            }
            enviando = false
        }
    }

    // MARK: Paso 3

    private var terminado: some View {
        VStack(spacing: 0) {
            Spacer()
            Esfera(estado: .escuchando, tamano: 160)
            Text("Listo").font(Tema.letra(30, .semibold)).foregroundStyle(Tema.texto).padding(.top, 24)
            Tarjeta {
                HStack(spacing: 14) {
                    Image(systemName: "desktopcomputer").font(.system(size: 20)).frame(width: 44, height: 44)
                        .background(Tema.suave, in: RoundedRectangle(cornerRadius: 12))
                    VStack(alignment: .leading, spacing: 2) {
                        Text(listo?.mac ?? "Mac").font(Tema.letra(16, .semibold))
                        HStack(spacing: 6) { Circle().fill(Tema.verde).frame(width: 7, height: 7)
                            Text("Enlazado ahora").font(Tema.letra(14)).foregroundStyle(Tema.secundario) }
                    }
                    Spacer()
                }
                .padding(16)
            }
            .padding(.top, 24)
            Text("La clave de este iPhone queda guardada en su chip seguro y nunca sale de él.")
                .font(Tema.letra(14)).foregroundStyle(Tema.secundario).multilineTextAlignment(.center).padding(.top, 14)
            Spacer()
            BotonPrincipal(texto: "Empezar") { if let listo { jarvis.activar(listo) } }
        }
    }
}

/// Las cuatro esquinas blancas del visor.
struct MarcoQR: View {
    var body: some View {
        GeometryReader { g in
            let l: CGFloat = 34, w = g.size.width, h = g.size.height
            Path { p in
                for (x, y, dx, dy) in [(0.0, 0.0, 1.0, 1.0), (w, 0, -1, 1), (0, h, 1, -1), (w, h, -1, -1)] {
                    p.move(to: CGPoint(x: x, y: y + dy * l)); p.addLine(to: CGPoint(x: x, y: y)); p.addLine(to: CGPoint(x: x + dx * l, y: y))
                }
            }
            .stroke(.white, style: StrokeStyle(lineWidth: 4, lineCap: .round, lineJoin: .round))
        }
    }
}

/// Cámara que lee códigos QR.
struct EscanerQR: UIViewControllerRepresentable {
    let alLeer: (String) -> Void

    func makeUIViewController(context: Context) -> VistaEscaner {
        let v = VistaEscaner()
        v.alLeer = alLeer
        return v
    }

    func updateUIViewController(_ v: VistaEscaner, context: Context) {}

    final class VistaEscaner: UIViewController, AVCaptureMetadataOutputObjectsDelegate {
        var alLeer: ((String) -> Void)?
        private let sesion = AVCaptureSession()

        override func viewDidLoad() {
            super.viewDidLoad()
            view.backgroundColor = .black
            guard let camara = AVCaptureDevice.default(for: .video), let entrada = try? AVCaptureDeviceInput(device: camara),
                  sesion.canAddInput(entrada) else { return }
            sesion.addInput(entrada)
            let salida = AVCaptureMetadataOutput()
            guard sesion.canAddOutput(salida) else { return }
            sesion.addOutput(salida)
            salida.setMetadataObjectsDelegate(self, queue: .main)
            salida.metadataObjectTypes = [.qr]
            let capa = AVCaptureVideoPreviewLayer(session: sesion)
            capa.videoGravity = .resizeAspectFill
            capa.frame = view.bounds
            view.layer.addSublayer(capa)
            DispatchQueue.global(qos: .userInitiated).async { [sesion] in sesion.startRunning() }
        }

        override func viewDidLayoutSubviews() {
            super.viewDidLayoutSubviews()
            view.layer.sublayers?.first?.frame = view.bounds
        }

        override func viewWillDisappear(_ animated: Bool) {
            super.viewWillDisappear(animated)
            sesion.stopRunning()
        }

        /// La cámara entrega el mismo QR muchas veces por segundo: solo cuenta la primera (antes cada lectura repetida
        /// llegaba al Mac como un código ya usado y, al quinto, el Mac se bloqueaba por «intentos fallidos»).
        private var ultimo: String?

        func metadataOutput(_ o: AVCaptureMetadataOutput, didOutput objetos: [AVMetadataObject], from c: AVCaptureConnection) {
            guard let qr = objetos.first as? AVMetadataMachineReadableCodeObject, let texto = qr.stringValue,
                  texto != ultimo else { return }
            ultimo = texto
            alLeer?(texto)
        }
    }
}
