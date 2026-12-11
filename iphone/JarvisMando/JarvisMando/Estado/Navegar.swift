// «Llévame a X»: ruta con Waze en el propio iPhone, al momento y sin pasar por el Mac (ni por Claude). Sin peajes
// salvo que digas «con peajes». Vale desde la app y desde Siri («Oye Siri, Jarvis» → «llévame a Bilbao»).
//
// «Llévame a la ubicación que me ha mandado Ane»: las coordenadas las busca el Mac en su WhatsApp (GET /ubicacion,
// whatsapp.ultima_ubicacion) y Waze va a ese punto exacto (ll=lat,lon).
//
// Waze acepta la ruta entera en la dirección (developers.google.com/waze/deeplinks): q = qué buscar (o favorite =
// home/work para «a casa» y «al trabajo»), navigate=yes para que arranque ya y avoid_tolls para los peajes.
import UIKit

enum Navegar {
    struct Ruta: Equatable {
        let destino: String   // como lo has dicho (o «casa» / «el trabajo»)
        let peajes: Bool      // true = puede ir por peajes
        let url: URL          // waze://…
        let web: URL          // https://waze.com/ul?… (si Waze no está instalado: la web, que ofrece instalarlo)
        var whatsapp: String? = nil  // una ubicación de WhatsApp: de quién ("" = la última, de cualquiera); falta preparar()
        var nota = ""         // p. ej. «Te la mandó hace 4 días.»
        /// Sin coordenadas fiables: Waze busca este texto (nombre y dirección) cerca de ti y puede no dar con el sitio
        /// exacto. Entonces se pregunta si abrirlo en Maps (abrirEnMaps), que lo busca por el mismo texto pero mejor:
        /// si el enlace era de Google Maps, ese texto es de Google y su app encuentra justo ese sitio.
        var aproximada: String? = nil
        var dicho: String {
            let a = destino.lowercased().hasPrefix("el ") ? "al " + destino.dropFirst(3) : "a " + destino
            return "Te llevo \(a) con Waze, \(peajes ? "con" : "sin") peajes." + (nota.isEmpty ? "" : " " + nota)
        }
        /// Lo que se dice, con la pregunta al final si la ubicación no es exacta.
        var conPregunta: String { aproximada == nil ? dicho : dicho + " " + Navegar.preguntaMaps }
    }

    /// Cómo empieza una petición de ruta (sin distinguir mayúsculas ni tildes). Detrás va el destino.
    private static let inicio = try! NSRegularExpression(pattern:
        #"^(?:(?:oye|jarvis|porfa|por favor),?\s+)*(?:(?:me\s+)?(?:puedes|podr[ií]as)\s+)?"# +
        #"(?:(?:quiero|necesito)\s+que\s+me\s+(?:lleves|guíes|guies)|me\s+llevas|ll[eé]vame|ll[eé]vanos|lleva\s*me|llevarme|"# +
        #"llevar|gu[ií]ame|dir[ií]geme|v[aá]monos|vamos(?!\s+a\s+\p{L}+(?:ar|er|ir)\b)|c[oó]mo\s+(?:llego|voy|se\s+va|se\s+llega|puedo\s+ir)|"# +
        #"dime\s+c[oó]mo\s+(?:llegar|ir)|ind[ií]came(?:\s+c[oó]mo\s+llegar|\s+el\s+camino)?|"# +
        #"(?:pon|abre|activa)(?:\s+el)?\s+waze(?:\s+y\s+ll[eé]vame)?|(?:pon(?:me)?\s+)?(?:una\s+)?ruta|navega|"# +
        #"(?:quiero|tengo\s+que|necesito|voy)\s+(?:a\s+)?ir|quiero\s+llegar|navegar)"# +
        #"\s+(?:para\s+ir\s+a|para\s+llegar\s+a|a|al|hasta|hacia|para)\s+(.+)$"#,
        options: [.caseInsensitive])

    private static let sinPeajes = try! NSRegularExpression(pattern:
        #"[\s,]*(?:sin|evitando|evita|que\s+evite|que\s+no\s+(?:pase|vaya)\s+por|no\s+quiero)(?:\s+(?:los|el))?\s+peajes?\b"#,
        options: [.caseInsensitive])
    private static let conPeajes = try! NSRegularExpression(pattern:
        #"[\s,]*(?:(?:con|por|pasando\s+por)(?:\s+(?:los|el))?\s+peajes?|(?:aunque|si)\s+(?:haya|hay)\s+peajes?|por\s+(?:la\s+)?autopista(?:\s+de\s+peaje)?)\b"#,
        options: [.caseInsensitive])
    private static let coletillas = try! NSRegularExpression(pattern:
        #"[\s,]*(?:(?:con|en|por|usando)\s+(?:el\s+)?waze|(?:por|en|del|de)\s+(?:el\s+)?whatsapp|por\s+favor|porfa|ya|ahora|ahora\s+mismo)\s*$"#,
        options: [.caseInsensitive])

    /// «la ubicación que me ha mandado Ane», «la última ubi que me han mandado», «la ubicación de Ane»…
    private static let ubicacion = try! NSRegularExpression(pattern:
        #"^(?:la\s+)?(?:[uú]ltima\s+)?(?:ubicaci[oó]n|ubi|localizaci[oó]n)(?:\s+compartida)?"# +
        #"(?:\s+que\s+(?:me\s+|te\s+)?(?:ha[ns]?\s+|he\s+|has\s+)?(?:mandado|enviado|pasado|compartido|mand[oóeé]|envi[oóeé]|pas[oóeé]|comparti[oó]))?"# +
        #"(?:\s+(?:de|del|por|desde))?(?:\s+(.+?))?$"#, options: [.caseInsensitive])

    /// La ruta que pide la frase, o nil si no es «llévame a…».
    static func ruta(para frase: String) -> Ruta? {
        var t = frase.trimmingCharacters(in: .whitespacesAndNewlines)
        t = t.replacingOccurrences(of: #"[¿?¡!.;"«»]"#, with: " ", options: .regularExpression)
        t = t.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression).trimmingCharacters(in: .whitespaces)
        guard let m = inicio.firstMatch(in: t, range: NSRange(t.startIndex..., in: t)),
              let r = Range(m.range(at: 1), in: t) else { return nil }
        var destino = String(t[r])
        var peajes = false  // sin decir nada: sin peajes
        if quitar(conPeajes, de: &destino) { peajes = true }
        if quitar(sinPeajes, de: &destino) { peajes = false }
        while quitar(coletillas, de: &destino) {}
        destino = destino.trimmingCharacters(in: CharacterSet(charactersIn: " ,"))
        guard !destino.isEmpty else { return nil }

        if let m = ubicacion.firstMatch(in: destino, range: NSRange(destino.startIndex..., in: destino)) {
            var de = Range(m.range(at: 1), in: destino).map { String(destino[$0]) } ?? ""
            if ["alguien", "nadie", "me han", "han"].contains(de.lowercased()) { de = "" }
            // «…que me he mandado (a mí mismo)»: la que te mandaste tú (tu chat contigo en WhatsApp)
            if destino.range(of: #"\bme\s+(?:he|hab[ií]a)\s+(?:mandado|enviado|pasado|compartido)|\bme\s+(?:mand[eé]|envi[eé]|pas[eé])\b|\bm[ií]\s+mism[oa]\b"#,
                             options: [.regularExpression, .caseInsensitive]) != nil {
                de = "yo"
            }
            de = de.replacingOccurrences(of: #"^(?:a\s+)?m[ií]\s+mism[oa]$"#, with: "yo", options: [.regularExpression, .caseInsensitive])
            guard let url = URL(string: "waze://"), let web = URL(string: "https://waze.com/ul") else { return nil }
            return Ruta(destino: de.isEmpty ? "la última ubicación" : de == "yo" ? "la ubicación que te mandaste" : "la ubicación de \(de)", peajes: peajes,
                        url: url, web: web, whatsapp: de)
        }
        let clave = destino.lowercased().folding(options: [.diacriticInsensitive], locale: Locale(identifier: "es"))
        var params: [(String, String)]
        switch clave {
        case "casa", "mi casa", "la casa", "a casa":
            destino = "casa"
            params = [("favorite", "home")]
        case "trabajo", "el trabajo", "mi trabajo", "la oficina", "mi oficina", "curro", "el curro":
            destino = "el trabajo"
            params = [("favorite", "work")]
        default:
            params = [("q", destino)]
        }
        return hacia(params, destino: destino, peajes: peajes)
    }

    private static func hacia(_ params: [(String, String)], destino: String, peajes: Bool) -> Ruta? {
        let todos = params + [("navigate", "yes"), ("avoid_tolls", peajes ? "false" : "true")]
        let consulta = todos.map { "\($0.0)=\(codificar($0.1))" }.joined(separator: "&")
        guard let url = URL(string: "waze://?" + consulta), let web = URL(string: "https://waze.com/ul?" + consulta) else { return nil }
        return Ruta(destino: destino, peajes: peajes, url: url, web: web)
    }

    /// Una ubicación de WhatsApp: pide al Mac el sitio (mando.py /ubicacion: ubicación, enlace de Google/Apple/Waze o
    /// dirección). Con coordenadas exactas, Waze va a ese punto. Si solo hay nombre y dirección (los enlaces de
    /// compartir de Google Maps no llevan coordenadas), se buscan con los mapas de Apple y se comprueban
    /// (BuscarSitio); si no son fiables, Waze busca el texto entero. Las demás rutas vuelven tal cual. Si el Mac no la
    /// encuentra (o no contesta), lanza el error con el motivo para decirlo.
    static func preparar(_ ruta: Ruta) async throws -> Ruta {
        guard let de = ruta.whatsapp else { return ruta }
        struct U: Decodable { var lat: Double?; var lon: Double?; var q: String?; var nombre: String?; var de: String; var hace: Double }
        let consulta = de.addingPercentEncoding(withAllowedCharacters: .alphanumerics) ?? ""
        // Hasta 30 s: si WhatsApp estaba cerrado en el Mac, lo abre y espera a que se ponga al día
        let u: U = try await Cliente.compartido.pedir("GET", "/ubicacion?de=\(consulta)", tiempo: 30)
        var params: [(String, String)]
        var aproximado: String?
        var sitio = u.nombre ?? ""
        if let lat = u.lat, let lon = u.lon {
            params = [("ll", String(format: "%.6f,%.6f", lat, lon))]
        } else if let q = u.q, !q.isEmpty {
            let primero = q.split(separator: ",").first.map(String.init) ?? q
            if sitio.isEmpty, q.contains(","), primero.rangeOfCharacter(from: .decimalDigits) == nil { sitio = primero }
            if let h = await BuscarSitio.coordenadas(de: q) {
                params = [("ll", String(format: "%.6f,%.6f", h.lat, h.lon))]
            } else {
                params = [("q", q)]
                aproximado = q
                if sitio.isEmpty { sitio = q }
            }
        } else {
            throw FalloRed.rechazado(0, "El Mac no me ha dado ningún sitio.")
        }
        let quien = u.de == "ti" ? "te mandaste" : "te mandó \(u.de)"
        let dias = Int(u.hace / 86400)
        let cuando = dias >= 2 ? " hace \(dias) días" : dias == 1 ? " ayer" : ""
        guard var lista = hacia(params, destino: sitio.isEmpty ? (u.de == "ti" ? "la ubicación que te mandaste" : "la ubicación de \(u.de)") : sitio,
                                peajes: ruta.peajes) else { throw FalloRed.rechazado(0, "La ubicación no vale.") }
        lista.aproximada = aproximado
        lista.nota = sitio.isEmpty ? (cuando.isEmpty ? "" : "Es de\(cuando).") : "Es la que \(quien)\(cuando)."
        return lista
    }

    static let preguntaMaps = "No he conseguido la ubicación exacta en Waze, ¿quieres que la abra en Maps?"

    /// La respuesta a preguntaMaps: true = Maps, false = Waze, nil = no es una respuesta (es otra orden).
    static func quiereMaps(_ respuesta: String) -> Bool? {
        let t = respuesta.lowercased().folding(options: .diacriticInsensitive, locale: Locale(identifier: "es"))
            .replacingOccurrences(of: #"[^a-z ]"#, with: " ", options: .regularExpression)
            .replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression).trimmingCharacters(in: .whitespaces)
        if t.range(of: #"^(?:no|nada|dejalo|deja|mejor no)\b|\bwaze\b"#, options: .regularExpression) != nil { return false }
        if t.range(of: #"^(?:si|vale|venga|ok|okey|claro|dale|por favor|porfa|bueno|perfecto|hazlo|abrela|abrelo|sip)\b|\b(?:maps|mapas|google)\b"#,
                   options: .regularExpression) != nil { return true }
        return nil
    }

    /// Abre en Google Maps (si está) o en Mapas de Apple la ruta hasta el texto que Waze no ha ubicado bien. Los dos
    /// enseñan la ruta para darle a «Iniciar»; ninguno deja pedir «sin peajes» desde fuera. Devuelve cuál ha abierto.
    @MainActor
    static func abrirEnMaps(_ ruta: Ruta) async -> String? {
        guard let q = ruta.aproximada else { return nil }
        let t = codificar(q)
        if let g = URL(string: "comgooglemaps://?daddr=\(t)&directionsmode=driving"), await UIApplication.shared.open(g) {
            return "Google Maps"
        }
        if let a = URL(string: "maps://?daddr=\(t)&dirflg=d"), await UIApplication.shared.open(a) { return "Mapas" }
        return nil
    }

    /// Abre Waze con la ruta (o su web si no está). Devuelve si se ha abierto Waze.
    @MainActor @discardableResult
    static func abrir(_ ruta: Ruta) async -> Bool {
        if await UIApplication.shared.open(ruta.url) { return true }
        await UIApplication.shared.open(ruta.web)
        return false
    }

    private static func quitar(_ patron: NSRegularExpression, de texto: inout String) -> Bool {
        let rango = NSRange(texto.startIndex..., in: texto)
        guard patron.firstMatch(in: texto, range: rango) != nil else { return false }
        texto = patron.stringByReplacingMatches(in: texto, range: rango, withTemplate: "")
        return true
    }

    private static func codificar(_ s: String) -> String {
        var permitidos = CharacterSet.urlQueryAllowed
        permitidos.remove(charactersIn: "&=+?#/")
        return s.addingPercentEncoding(withAllowedCharacters: permitidos) ?? s
    }
}
