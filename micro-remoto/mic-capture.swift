// mic-capture — captura un micrófono con CoreAudio (AudioQueue) sin perder muestras
// y escribe PCM float32 mono por la salida estándar.
//
//   mic-capture --list                          → JSON con las entradas de audio
//   mic-capture [--device "Nombre"] [--rate 48000]
//
// Lo compila server.js la primera vez (xcrun swiftc). Sustituye a la entrada
// avfoundation de ffmpeg, que en macOS descarta paquetes de audio y provoca cortes.
import AudioToolbox
import CoreAudio
import Foundation

struct InputDevice {
    let id: AudioDeviceID
    let name: String
    let uid: String
}

func address(_ selector: AudioObjectPropertySelector,
             _ scope: AudioObjectPropertyScope = kAudioObjectPropertyScopeGlobal) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector, mScope: scope, mElement: kAudioObjectPropertyElementMain)
}

func stringProperty(_ id: AudioObjectID, _ selector: AudioObjectPropertySelector) -> String? {
    var addr = address(selector)
    var value: Unmanaged<CFString>?
    var size = UInt32(MemoryLayout<Unmanaged<CFString>?>.size)
    let status = withUnsafeMutablePointer(to: &value) {
        AudioObjectGetPropertyData(id, &addr, 0, nil, &size, $0)
    }
    guard status == noErr, let v = value else { return nil }
    return v.takeRetainedValue() as String
}

func inputChannels(_ id: AudioObjectID) -> Int {
    var addr = address(kAudioDevicePropertyStreamConfiguration, kAudioDevicePropertyScopeInput)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(id, &addr, 0, nil, &size) == noErr, size > 0 else { return 0 }
    let raw = UnsafeMutableRawPointer.allocate(byteCount: Int(size), alignment: MemoryLayout<AudioBufferList>.alignment)
    defer { raw.deallocate() }
    guard AudioObjectGetPropertyData(id, &addr, 0, nil, &size, raw) == noErr else { return 0 }
    let list = UnsafeMutableAudioBufferListPointer(raw.assumingMemoryBound(to: AudioBufferList.self))
    return list.reduce(0) { $0 + Int($1.mNumberChannels) }
}

func inputDevices() -> [InputDevice] {
    var addr = address(kAudioHardwarePropertyDevices)
    let system = AudioObjectID(kAudioObjectSystemObject)
    var size: UInt32 = 0
    guard AudioObjectGetPropertyDataSize(system, &addr, 0, nil, &size) == noErr else { return [] }
    var ids = [AudioDeviceID](repeating: 0, count: Int(size) / MemoryLayout<AudioDeviceID>.size)
    guard AudioObjectGetPropertyData(system, &addr, 0, nil, &size, &ids) == noErr else { return [] }
    return ids.compactMap { id in
        guard inputChannels(id) > 0,
              let name = stringProperty(id, kAudioObjectPropertyName),
              let uid = stringProperty(id, kAudioDevicePropertyDeviceUID) else { return nil }
        return InputDevice(id: id, name: name, uid: uid)
    }
}

func defaultInputID() -> AudioDeviceID? {
    var addr = address(kAudioHardwarePropertyDefaultInputDevice)
    var id = AudioDeviceID(0)
    var size = UInt32(MemoryLayout<AudioDeviceID>.size)
    let status = AudioObjectGetPropertyData(AudioObjectID(kAudioObjectSystemObject), &addr, 0, nil, &size, &id)
    return status == noErr && id != 0 ? id : nil
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

// ---------------------------------------------------------------- argumentos
var deviceName: String?
var sampleRate = 48000.0
var args = CommandLine.arguments.dropFirst()
while let arg = args.popFirst() {
    switch arg {
    case "--list":
        let def = defaultInputID()
        let list = inputDevices().map { ["name": $0.name, "default": $0.id == def] as [String: Any] }
        let json = try! JSONSerialization.data(withJSONObject: list)
        FileHandle.standardOutput.write(json)
        FileHandle.standardOutput.write("\n".data(using: .utf8)!)
        exit(0)
    case "--device":
        deviceName = args.popFirst()
    case "--rate":
        guard let r = args.popFirst().flatMap(Double.init), r >= 8000, r <= 192000 else { fail("--rate no válido") }
        sampleRate = r
    default:
        fail("Opción desconocida: \(arg)")
    }
}

var deviceUID: String?
if let wanted = deviceName, wanted != "default" {
    guard let dev = inputDevices().first(where: { $0.name == wanted }) else {
        fail("No encuentro el micrófono «\(wanted)»")
    }
    deviceUID = dev.uid
}

// ---------------------------------------------------------------- captura
signal(SIGPIPE, SIG_IGN) // si el lector se cierra, fwrite falla y salimos limpios

var format = AudioStreamBasicDescription(
    mSampleRate: sampleRate,
    mFormatID: kAudioFormatLinearPCM,
    mFormatFlags: kLinearPCMFormatFlagIsFloat | kLinearPCMFormatFlagIsPacked,
    mBytesPerPacket: 4, mFramesPerPacket: 1, mBytesPerFrame: 4,
    mChannelsPerFrame: 1, mBitsPerChannel: 32, mReserved: 0)

let callback: AudioQueueInputCallback = { _, queue, buffer, _, _, _ in
    let bytes = Int(buffer.pointee.mAudioDataByteSize)
    if bytes > 0 {
        if fwrite(buffer.pointee.mAudioData, 1, bytes, stdout) < bytes { exit(0) }
        fflush(stdout)
    }
    AudioQueueEnqueueBuffer(queue, buffer, 0, nil)
}

var queue: AudioQueueRef?
var status = AudioQueueNewInput(&format, callback, nil, nil, nil, 0, &queue)
guard status == noErr, let q = queue else { fail("No puedo abrir la entrada de audio (error \(status))") }

if let uid = deviceUID {
    let cfUID = uid as CFString
    status = withUnsafePointer(to: cfUID) {
        AudioQueueSetProperty(q, kAudioQueueProperty_CurrentDevice, $0, UInt32(MemoryLayout<CFString>.size))
    }
    guard status == noErr else { fail("No puedo usar el micrófono «\(deviceName ?? "")» (error \(status))") }
}

let bufferBytes = UInt32(sampleRate * 0.02) * 4 // bloques de 20 ms
for _ in 0..<4 {
    var buffer: AudioQueueBufferRef?
    guard AudioQueueAllocateBuffer(q, bufferBytes, &buffer) == noErr, let b = buffer else { fail("Sin memoria para el audio") }
    AudioQueueEnqueueBuffer(q, b, 0, nil)
}

status = AudioQueueStart(q, nil)
guard status == noErr else { fail("No puedo empezar a grabar (error \(status)). ¿Tiene permiso de micrófono?") }

signal(SIGTERM) { _ in exit(0) }
signal(SIGINT) { _ in exit(0) }
dispatchMain()
