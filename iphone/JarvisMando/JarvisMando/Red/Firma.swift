// La clave de este iPhone: P-256 dentro del chip seguro (Secure Enclave). La privada no sale nunca de él: el Mac solo
// guarda la pública (al enlazar) y comprueba con ella la firma de cada petición (jarvis/mando.py).
// Solo se puede usar con el iPhone desbloqueado; la app además pide Face ID al abrirse.
// En el simulador no hay chip seguro: allí la clave va en el llavero normal (solo para probar).
import CryptoKit
import Foundation
import Security

enum Firma {
    private static let etiqueta = "com.jarvis.mando.clave".data(using: .utf8)!

    enum Fallo: LocalizedError {
        case clave(String)
        var errorDescription: String? { if case .clave(let t) = self { t } else { nil } }
    }

    /// La clave privada (la crea la primera vez).
    static func clave() throws -> SecKey {
        let busca: [String: Any] = [kSecClass as String: kSecClassKey, kSecAttrApplicationTag as String: etiqueta,
                                    kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom, kSecReturnRef as String: true]
        var item: CFTypeRef?
        if SecItemCopyMatching(busca as CFDictionary, &item) == errSecSuccess, let item {
            return item as! SecKey  // swiftlint:disable:this force_cast
        }
        return try crear()
    }

    private static func crear() throws -> SecKey {
        var error: Unmanaged<CFError>?
        var privada: [String: Any] = [kSecAttrIsPermanent as String: true, kSecAttrApplicationTag as String: etiqueta]
        var atributos: [String: Any] = [kSecAttrKeyType as String: kSecAttrKeyTypeECSECPrimeRandom,
                                        kSecAttrKeySizeInBits as String: 256]
        #if !targetEnvironment(simulator)
        guard let control = SecAccessControlCreateWithFlags(nil, kSecAttrAccessibleWhenUnlockedThisDeviceOnly,
                                                            .privateKeyUsage, &error) else {
            throw Fallo.clave("No he podido proteger la clave.")
        }
        privada[kSecAttrAccessControl as String] = control
        atributos[kSecAttrTokenID as String] = kSecAttrTokenIDSecureEnclave
        #endif
        atributos[kSecPrivateKeyAttrs as String] = privada
        guard let clave = SecKeyCreateRandomKey(atributos as CFDictionary, &error) else {
            throw Fallo.clave("No he podido crear la clave en el chip seguro.")
        }
        return clave
    }

    /// La parte pública en X9.63 (04‖x‖y), en base64: lo que se manda al Mac al enlazar.
    static func publica() throws -> String {
        guard let pub = SecKeyCopyPublicKey(try clave()),
              let datos = SecKeyCopyExternalRepresentation(pub, nil) as Data? else {
            throw Fallo.clave("No he podido leer la clave pública.")
        }
        return datos.base64EncodedString()
    }

    /// Firma ECDSA-SHA256 (DER, base64) de lo que espera el Mac: método, ruta, hora, número de un solo uso y hash.
    static func firmar(metodo: String, ruta: String, hora: String, nonce: String, cuerpo: Data) throws -> String {
        let hash = SHA256.hash(data: cuerpo).map { String(format: "%02x", $0) }.joined()
        let mensaje = Data("\(metodo)\n\(ruta)\n\(hora)\n\(nonce)\n\(hash)".utf8)
        var error: Unmanaged<CFError>?
        guard let firma = SecKeyCreateSignature(try clave(), .ecdsaSignatureMessageX962SHA256,
                                                mensaje as CFData, &error) as Data? else {
            throw Fallo.clave("No he podido firmar la petición.")
        }
        return firma.base64EncodedString()
    }

    /// Al desenlazar o tras el botón de pánico: se borra la clave; para volver hay que enlazar con una nueva.
    static func borrar() {
        SecItemDelete([kSecClass as String: kSecClassKey, kSecAttrApplicationTag as String: etiqueta] as CFDictionary)
    }
}
