// Oír y hablar en el iPhone: el dictado va en el propio iPhone (reconocimiento de voz de Apple, en español) y lo que
// se manda al Mac es el texto; las respuestas las lee la voz del iPhone (si «Voz en el iPhone» está activo).
import AVFoundation
import Speech

@MainActor @Observable
final class Voz: NSObject, AVSpeechSynthesizerDelegate {
    var escuchando = false { didSet { alCambiar?() } }
    var hablando = false { didSet { alCambiar?() } }
    var texto = "" { didSet { alCambiar?() } }      // lo que estoy diciendo, en vivo
    var nivel = 0.0 { didSet { alCambiar?() } }     // 0…1, para la esfera
    /// Lo avisa todo a Jarvis para poner al día la isla. No basta con mirarlo desde las pantallas: con la app en
    /// segundo plano (o abierta solo por el doble toque) no hay pantallas y la isla se quedaba en «Escuchando».
    @ObservationIgnored var alCambiar: (() -> Void)?
    @ObservationIgnored var ultimoFallo: String?  // por qué no ha podido empezar a escuchar (para el diagnóstico)
    /// Entre pulsar y que el micro esté abierto pasan unas décimas (permisos, sesión de audio): si en ese rato se
    /// pulsa otra vez o se suelta, no se abre otro ni se queda escuchando sin querer.
    @ObservationIgnored private(set) var arrancando = false
    @ObservationIgnored private var pararAlArrancar: Bool?  // terminar() llegó mientras arrancaba: true = cancelar
    var volumen: Float = UserDefaults.standard.object(forKey: "volumen") as? Float ?? 0.8 {
        didSet { UserDefaults.standard.set(volumen, forKey: "volumen") }
    }

    private let motor = AVAudioEngine()
    private let reconocedor = SFSpeechRecognizer(locale: Locale(identifier: "es-ES"))
    private var peticion: SFSpeechAudioBufferRecognitionRequest?
    private var trabajo: SFSpeechRecognitionTask?
    private let sintetizador = AVSpeechSynthesizer()
    private var silencio: Task<Void, Never>?
    private var limite: Task<Void, Never>?
    private var alAcabar: ((String) -> Void)?
    private var alCallar: CheckedContinuation<Void, Never>?  // decirYEsperar: hasta que acaba la frase

    override init() {
        super.init()
        sintetizador.delegate = self
        // Una llamada, Siri u otra app que coge el micro: se manda lo que haya y se suelta (si no, se quedaba escuchando)
        NotificationCenter.default.addObserver(forName: AVAudioSession.interruptionNotification, object: nil, queue: .main) { [weak self] _ in
            Task { @MainActor in self?.terminar() }
        }
    }

    // MARK: - Escuchar

    /// `hastaCallarme`: un toque (para solo tras 1,6 s de silencio, o a los 6 s si no dices nada). Si no, hasta que
    /// se llame a terminar(). Siempre se suelta al minuto. Devuelve si ha empezado a escuchar.
    @discardableResult
    func escuchar(hastaCallarme: Bool, alAcabar: @escaping (String) -> Void) async -> Bool {
        guard !escuchando, !arrancando else { return escuchando }
        arrancando = true
        pararAlArrancar = nil
        defer { arrancando = false }
        callar()
        ultimoFallo = nil
        guard await permisos() else { ultimoFallo = "sin permisos"; return false }
        self.alAcabar = alAcabar
        texto = ""
        let sesion = AVAudioSession.sharedInstance()
        do {
            try sesion.setCategory(.playAndRecord, mode: .measurement, options: [.duckOthers, .defaultToSpeaker])
            try sesion.setActive(true, options: .notifyOthersOnDeactivation)
        } catch {
            ultimoFallo = "sesión de audio: \((error as NSError).code) \(error.localizedDescription)"
            return false
        }
        let p = SFSpeechAudioBufferRecognitionRequest()
        p.shouldReportPartialResults = true
        if reconocedor?.supportsOnDeviceRecognition == true { p.requiresOnDeviceRecognition = true }
        peticion = p
        let entrada = motor.inputNode
        let formato = entrada.outputFormat(forBus: 0)
        guard formato.sampleRate > 0 else { ultimoFallo = "sin micro"; return false }  // simulador sin micro
        entrada.removeTap(onBus: 0)
        entrada.installTap(onBus: 0, bufferSize: 1024, format: formato) { [weak self] buffer, _ in
            p.append(buffer)
            let n = Int(buffer.frameLength)
            guard let datos = buffer.floatChannelData?[0], n > 0 else { return }
            var suma: Float = 0
            for i in 0..<n { suma += datos[i] * datos[i] }
            let rms = Double(sqrt(suma / Float(n)))
            Task { @MainActor in self?.nivel = min(1, rms * 12) }
        }
        motor.prepare()
        do { try motor.start() } catch {
            entrada.removeTap(onBus: 0)
            ultimoFallo = "micro: \((error as NSError).code) \(error.localizedDescription)"
            return false
        }
        escuchando = true
        arrancando = false
        if let cancelar = pararAlArrancar {  // ya lo habían soltado o parado
            terminar(cancelar: cancelar)
            return true
        }
        if hastaCallarme { reiniciarSilencio(6) }
        limite = Task { [weak self] in
            try? await Task.sleep(for: .seconds(60))
            if !Task.isCancelled { self?.terminar() }
        }
        trabajo = reconocedor?.recognitionTask(with: p) { [weak self] resultado, error in
            Task { @MainActor in
                guard let self else { return }
                if let resultado {
                    self.texto = resultado.bestTranscription.formattedString
                    if hastaCallarme { self.reiniciarSilencio(1.6) }
                    if resultado.isFinal { self.terminar() }
                }
                if error != nil { self.terminar() }
            }
        }
        return true
    }

    private func reiniciarSilencio(_ segundos: Double) {
        silencio?.cancel()
        silencio = Task { [weak self] in
            try? await Task.sleep(for: .seconds(segundos))
            if !Task.isCancelled { self?.terminar() }
        }
    }

    /// Suelta el micro y manda lo dicho (si hay algo).
    func terminar(cancelar: Bool = false) {
        if arrancando { pararAlArrancar = cancelar; return }
        guard escuchando else { return }
        silencio?.cancel()
        limite?.cancel()
        motor.stop()
        motor.inputNode.removeTap(onBus: 0)
        peticion?.endAudio()
        trabajo?.cancel()
        let dicho = texto.trimmingCharacters(in: .whitespacesAndNewlines)
        let acabar = alAcabar
        alAcabar = nil
        // Primero lo dicho (Jarvis pasa a «Pensando») y luego se deja de escuchar: así la isla va de «Escuchando» a
        // «Pensando» sin cerrarse y abrirse otra vez entre medias
        if !cancelar, !dicho.isEmpty { acabar?(dicho) }
        escuchando = false
        texto = ""
        nivel = 0
        try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
    }

    private func permisos() async -> Bool {
        let voz = await withCheckedContinuation { c in SFSpeechRecognizer.requestAuthorization { c.resume(returning: $0) } }
        let micro = await AVAudioApplication.requestRecordPermission()
        return voz == .authorized && micro
    }

    // MARK: - Hablar

    func decir(_ texto: String) {
        try? AVAudioSession.sharedInstance().setCategory(.playback, mode: .spokenAudio, options: [.duckOthers])
        // Activa la sesión aquí: tras escuchar se queda inactiva y, con la app detrás de Waze, la frase no sonaba
        try? AVAudioSession.sharedInstance().setActive(true)
        let frase = AVSpeechUtterance(string: texto)
        frase.voice = AVSpeechSynthesisVoice(language: "es-ES")
        frase.volume = volumen
        sintetizador.speak(frase)
    }

    /// Dice la frase y vuelve cuando ha acabado (como mucho 30 s): para escuchar después sin oírse a sí mismo.
    func decirYEsperar(_ texto: String) async {
        acabado()
        await withCheckedContinuation { (c: CheckedContinuation<Void, Never>) in
            alCallar = c
            decir(texto)
            Task { [weak self] in
                try? await Task.sleep(for: .seconds(30))
                self?.acabado()
            }
        }
    }

    private func acabado() {
        alCallar?.resume()
        alCallar = nil
    }

    func callar() {
        if sintetizador.isSpeaking { sintetizador.stopSpeaking(at: .immediate) }
    }

    nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didStart u: AVSpeechUtterance) {
        Task { @MainActor in self.hablando = true }
    }

    nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didFinish u: AVSpeechUtterance) {
        Task { @MainActor in self.hablando = false; self.acabado() }
    }

    nonisolated func speechSynthesizer(_ s: AVSpeechSynthesizer, didCancel u: AVSpeechUtterance) {
        Task { @MainActor in self.hablando = false; self.acabado() }
    }
}
