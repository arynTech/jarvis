// Un sitio que llega como nombre y dirección, sin coordenadas («Cafetería La Esquina, Calle del Carmen, 3, 28013
// Madrid», que es lo que trae un enlace de compartir de Google Maps) → coordenadas, con los mapas de Apple, para
// que Waze vaya a ese punto y no a lo que encuentre buscando el texto.
//
// Se busca de dos formas: el sitio por su nombre (MKLocalSearch: la cafetería) y la dirección sola
// (MKGeocodingRequest: el portal). Lo que devuelve Apple se comprueba, porque falla de dos maneras (comprobado
// con casos reales): cambia de calle («Calle Mayor 3, Logroño» → «Calle Sancho el Mayor, 3») y, si no conoce la calle,
// da el centro del código postal (a cientos de metros del portal). Así que la dirección solo vale si su calle
// es la pedida, y el sitio, si su nombre es el pedido y está cerca de la dirección (500 m si la dirección es buena;
// 2 km si solo es el pueblo). Sin pueblo ni código postal («Calle Real 13», que hay en muchos pueblos) no se
// busca aquí. Si nada es fiable, nil, y Waze lo busca por el texto cerca de donde estás.
//
// Sin UIKit a propósito: se prueba en el Mac (pruebas/probar_buscar_sitio.sh, en la raíz del repositorio).
import CoreLocation
import MapKit

enum BuscarSitio {
    struct Hallado: Equatable {
        let lat: Double
        let lon: Double
        let como: String  // "sitio" (el nombre coincide con la dirección), "direccion" o "nombre"
    }

    static func coordenadas(de q: String) async -> Hallado? {
        let partes = q.split(separator: ",").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        let conCP = q.range(of: #"\b\d{5}\b"#, options: .regularExpression) != nil
        guard partes.count >= 2 || conCP else { return nil }  // sin pueblo: Waze, que busca cerca de ti
        // «Cafetería X, Calle Y, 3, 20500 Pueblo»: lo primero es el nombre si no lleva número y detrás hay más
        let conNombre = partes.count >= 3 && partes[0].rangeOfCharacter(from: .decimalDigits) == nil
            && partes.dropFirst().contains { $0.rangeOfCharacter(from: .decimalDigits) != nil }
        let nombre = conNombre ? partes[0] : ""
        let resto = conNombre ? Array(partes.dropFirst()) : partes
        let direccion = resto.joined(separator: ", ")
        let calle = nucleo(resto.first { $0.rangeOfCharacter(from: .letters) != nil } ?? "")

        async let portal = geocodificar(direccion)
        async let sitio = conNombre ? buscar(q, nombre: nombre) : nil
        let (d, s) = await (portal, sitio)
        let buena = d.map { !calle.isEmpty && mismaCalle(calle, nucleo($0.calle)) } ?? false
        func hallado(_ l: CLLocation, _ como: String) -> Hallado {
            Hallado(lat: l.coordinate.latitude, lon: l.coordinate.longitude, como: como)
        }
        if let d, let s {
            let lejos = d.lugar.distance(from: s)
            if buena { return lejos < 500 ? hallado(s, "sitio") : hallado(d.lugar, "direccion") }
            return lejos < 2000 ? hallado(s, "nombre") : nil
        }
        if let d, buena { return hallado(d.lugar, "direccion") }
        return nil
    }

    /// Lo que encuentra Apple para la dirección: dónde y qué calle es (o solo «28013 Madrid» si no la conoce).
    private static func geocodificar(_ direccion: String) async -> (lugar: CLLocation, calle: String)? {
        guard let peticion = MKGeocodingRequest(addressString: direccion),
              let item = (try? await peticion.mapItems)?.first else { return nil }
        let lugar = item.location
        let texto = item.address?.shortAddress ?? item.address?.fullAddress ?? item.name ?? ""
        return (lugar, String(texto.split(separator: ",").first ?? ""))
    }

    /// Las palabras que distinguen una calle: sin «calle», «kalea», «avenida», artículos ni números.
    static func nucleo(_ calle: String) -> Set<String> {
        let genericas: Set<String> = ["calle", "c", "kalea", "kale", "avenida", "av", "avda", "etorbidea", "etorb",
                                      "hiribidea", "bidea", "plaza", "pza", "enparantza", "plaza", "paseo", "pasealekua",
                                      "camino", "carretera", "ctra", "ronda", "travesia", "glorieta", "barrio", "auzoa",
                                      "de", "del", "la", "el", "los", "las", "y", "s", "n", "no", "z", "kalea"]
        return Set(limpio(calle, quitarTipos: false).split(separator: " ").map(String.init)
            .filter { !genericas.contains($0) && $0.rangeOfCharacter(from: .decimalDigits) == nil })
    }

    /// La misma calle: las mismas palabras (o una el principio de la otra: «Jenerala» / «Jeneral»).
    static func mismaCalle(_ a: Set<String>, _ b: Set<String>) -> Bool {
        guard !a.isEmpty, !b.isEmpty else { return false }
        func casa(_ x: String, _ en: Set<String>) -> Bool {
            en.contains { $0 == x || (min($0.count, x.count) >= 4 && ($0.hasPrefix(x) || x.hasPrefix($0))) }
        }
        return a.allSatisfy { casa($0, b) } && b.allSatisfy { casa($0, a) }
    }

    /// El sitio con ese nombre (no otro parecido de la misma zona).
    private static func buscar(_ q: String, nombre: String) async -> CLLocation? {
        let peticion = MKLocalSearch.Request()
        peticion.naturalLanguageQuery = q
        peticion.resultTypes = [.pointOfInterest]
        guard let r = try? await MKLocalSearch(request: peticion).start() else { return nil }
        let quiero = limpio(nombre)
        guard !quiero.isEmpty else { return nil }
        return r.mapItems.first { item in
            let suyo = limpio(item.name ?? "")
            return !suyo.isEmpty && (suyo.contains(quiero) || quiero.contains(suyo))
        }?.location
    }

    private static func limpio(_ s: String, quitarTipos: Bool = true) -> String {
        var t = s.lowercased().folding(options: [.diacriticInsensitive], locale: Locale(identifier: "es"))
            .replacingOccurrences(of: #"[^a-z0-9ñ ]"#, with: " ", options: .regularExpression)
        if quitarTipos {
            t = t.replacingOccurrences(of: #"\b(cafeteria|cafe|bar|restaurante|taberna|hotel|el|la|los|las)\b"#, with: "",
                                       options: .regularExpression)
        }
        return t.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression).trimmingCharacters(in: .whitespaces)
    }
}
