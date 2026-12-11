// Oído rápido de Jarvis: el reconocimiento de voz de Apple (el de Siri y el Dictado), en el propio Mac y en
// streaming. Jarvis le pasa el audio del micro mientras hablas y el texto ya está listo cuando te callas.
//
// Va aparte de Jarvis.app para tener su propio permiso de «Reconocimiento de voz» (añadírselo a Jarvis.app
// obligaría a reconstruirla y macOS volvería a pedir todos sus permisos). Jarvis lo abre con `open`.
//
// Protocolo, por dos FIFOs que crea Jarvis (--out y --in, que se abren en ese orden):
//   entrada: mensajes [1 byte tipo][4 bytes longitud, little endian][datos]
//     B  empieza una frase: JSON {"id": n, "context": ["WhatsApp", …], "hint": "search"}
//        (context: palabras que debe reconocer bien; hint opcional: search | dictation | confirmation)
//     A  audio: float32 mono a 16 kHz
//     E  fin de la frase: llega el texto final
//   salida: una línea JSON por evento: {"t": "ready" | "partial" | "final" | "error", "id": n, "text" | "msg": …}
//     el final trae además "conf" (seguridad de la palabra más dudosa, 0–1), "words" (la de cada palabra) y
//     "alts" (otras transcripciones posibles)
import AVFoundation
import Foundation
import Speech

func arg(_ name: String) -> String? {
    let a = CommandLine.arguments
    guard let i = a.firstIndex(of: name), i + 1 < a.count else { return nil }
    return a[i + 1]
}

signal(SIGPIPE, SIG_IGN)
// Las dos FIFOs se abren lo primero: si luego falta el permiso, Jarvis lee el error en vez de quedarse esperando
guard let outPath = arg("--out"), let inPath = arg("--in"),
      let output = FileHandle(forWritingAtPath: outPath),
      let input = FileHandle(forReadingAtPath: inPath) else { exit(2) }
let writeLock = NSLock()

func emit(_ obj: [String: Any]) {
    guard let data = try? JSONSerialization.data(withJSONObject: obj) else { return }
    writeLock.lock()
    defer { writeLock.unlock() }
    do { try output.write(contentsOf: data + Data([0x0A])) } catch { exit(0) }  // Jarvis se ha cerrado
}

var status = SFSpeechRecognizer.authorizationStatus()
if status == .notDetermined {  // la primera vez macOS pregunta
    let asked = DispatchSemaphore(value: 0)
    SFSpeechRecognizer.requestAuthorization { s in status = s; asked.signal() }
    asked.wait()
}
guard status == .authorized else {
    emit(["t": "error", "msg": "sin permiso de reconocimiento de voz (estado \(status.rawValue))"])
    exit(3)
}
guard let recognizer = SFSpeechRecognizer(locale: Locale(identifier: arg("--locale") ?? "es-ES")),
      recognizer.supportsOnDeviceRecognition else {
    emit(["t": "error", "msg": "este Mac no reconoce ese idioma sin internet"])
    exit(4)
}
recognizer.queue = OperationQueue()  // los resultados llegan aquí, no al hilo principal (que lee la entrada)
let format = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: 16000, channels: 1, interleaved: false)!
emit(["t": "ready"])

func readExactly(_ n: Int) -> [UInt8]? {
    var data = [UInt8]()
    while data.count < n {
        guard let chunk = try? input.read(upToCount: n - data.count), !chunk.isEmpty else { return nil }
        data.append(contentsOf: chunk)
    }
    return data
}

var request: SFSpeechAudioBufferRecognitionRequest?
var task: SFSpeechRecognitionTask?
while let header = readExactly(5) {
    let length = Int(header[1]) | Int(header[2]) << 8 | Int(header[3]) << 16 | Int(header[4]) << 24
    guard let body = length > 0 ? readExactly(length) : [] else { break }
    switch header[0] {
    case UInt8(ascii: "B"):
        task?.cancel()
        let info = (try? JSONSerialization.jsonObject(with: Data(body))) as? [String: Any] ?? [:]
        let id = info["id"] as? Int ?? 0
        let r = SFSpeechAudioBufferRecognitionRequest()
        r.requiresOnDeviceRecognition = true  // el audio no sale del Mac
        r.shouldReportPartialResults = true
        r.contextualStrings = info["context"] as? [String] ?? []
        switch info["hint"] as? String {  // qué tipo de frase espera: cambia cómo se decide entre parecidas
        case "search": r.taskHint = .search
        case "dictation": r.taskHint = .dictation
        case "confirmation": r.taskHint = .confirmation
        default: break
        }
        request = r
        task = recognizer.recognitionTask(with: r) { result, error in
            if let result {
                var ev: [String: Any] = ["t": result.isFinal ? "final" : "partial", "id": id,
                                         "text": result.bestTranscription.formattedString]
                if result.isFinal {  // la seguridad solo llega con el texto final
                    let conf = result.bestTranscription.segments.map { Double($0.confidence) }
                    ev["conf"] = conf.min() ?? 0  // la palabra más dudosa: 0 = nada seguro, 1 = seguro
                    ev["words"] = conf
                    ev["alts"] = result.transcriptions.dropFirst().prefix(3).map { $0.formattedString }
                }
                emit(ev)
            } else if let error {  // también «no se ha detectado voz»: para Jarvis es una frase vacía
                emit(["t": "error", "id": id, "msg": error.localizedDescription])
            }
        }
    case UInt8(ascii: "A"):
        let frames = body.count / 4
        guard let r = request, frames > 0,
              let buffer = AVAudioPCMBuffer(pcmFormat: format, frameCapacity: AVAudioFrameCount(frames)) else { break }
        buffer.frameLength = AVAudioFrameCount(frames)
        body.withUnsafeBytes { raw in _ = memcpy(buffer.floatChannelData![0], raw.baseAddress!, frames * 4) }
        r.append(buffer)
    case UInt8(ascii: "E"):
        request?.endAudio()
        request = nil
    default:
        break
    }
}
exit(0)  // Jarvis ha cerrado la entrada
