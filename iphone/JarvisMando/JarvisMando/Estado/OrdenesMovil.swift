// Órdenes que son para el iPhone y no para el Mac: «abre Spotify» abre Spotify en el móvil, al momento y sin pasar
// por el Mac ni por Claude. Si dices «en el ordenador» (o «en el Mac», «en el PC»), va al Mac como siempre.
//
// iOS no deja abrir una app por su nombre: cada una tiene su dirección (spotify://…). Las que no están en la lista
// van al Mac, que es lo que pasaba antes con todas.
import Foundation

enum OrdenesMovil {
    struct App {
        let nombre: String
        let url: URL
    }

    /// nombre que se enseña, dirección y cómo se le puede llamar (sin tildes ni espacios)
    private static let apps: [(String, String, [String])] = [
        // De otros
        ("Spotify", "spotify://", ["spotify"]),
        ("WhatsApp", "whatsapp://", ["whatsapp", "wasap", "whatsap"]),
        ("Instagram", "instagram://", ["instagram", "insta"]),
        ("YouTube", "youtube://", ["youtube"]),
        ("TikTok", "snssdk1233://", ["tiktok"]),
        ("Telegram", "tg://", ["telegram"]),
        ("Gmail", "googlegmail://", ["gmail"]),
        ("Google Maps", "comgooglemaps://", ["googlemaps", "mapsdegoogle", "mapasdegoogle"]),
        ("Chrome", "googlechrome://", ["chrome", "googlechrome"]),
        ("Google", "google://", ["google"]),
        ("Netflix", "nflx://", ["netflix"]),
        ("X", "twitter://", ["twitter", "x"]),
        ("Discord", "discord://", ["discord"]),
        ("Teams", "msteams://", ["teams", "microsoftteams"]),
        ("Outlook", "ms-outlook://", ["outlook"]),
        ("Drive", "googledrive://", ["drive", "googledrive"]),
        ("Amazon", "com.amazon.mobile.shopping://", ["amazon"]),
        ("Waze", "waze://", ["waze"]),
        ("Shazam", "shazam://", ["shazam"]),
        ("Twitch", "twitch://", ["twitch"]),
        ("LinkedIn", "linkedin://", ["linkedin"]),
        ("Pinterest", "pinterest://", ["pinterest"]),
        ("Snapchat", "snapchat://", ["snapchat", "snap"]),
        ("Facebook", "fb://", ["facebook"]),
        ("Messenger", "fb-messenger://", ["messenger"]),
        ("Zoom", "zoomus://", ["zoom"]),
        ("Notion", "notion://", ["notion"]),
        ("Duolingo", "duolingo://", ["duolingo"]),
        ("Uber", "uber://", ["uber"]),
        ("PayPal", "paypal://", ["paypal"]),
        ("Revolut", "revolut://", ["revolut"]),
        // De Apple
        ("Música", "music://", ["musica", "applemusic"]),
        ("Mapas", "maps://", ["mapas", "maps", "applemaps"]),
        ("Calendario", "calshow://", ["calendario"]),
        ("Notas", "mobilenotes://", ["notas"]),
        ("Recordatorios", "x-apple-reminderkit://", ["recordatorios"]),
        ("Fotos", "photos-redirect://", ["fotos", "galeria"]),
        ("Mensajes", "sms:", ["mensajes", "imessage"]),
        ("Teléfono", "mobilephone://", ["telefono", "llamadas"]),
        ("Mail", "message://", ["mail", "correo"]),
        ("Safari", "x-safari-https://www.google.com", ["safari"]),
        ("App Store", "itms-apps://", ["appstore", "latienda"]),
        ("Podcasts", "podcasts://", ["podcasts"]),
        ("Wallet", "shoebox://", ["wallet", "cartera"]),
        ("Atajos", "shortcuts://", ["atajos", "shortcuts"]),
        ("Archivos", "shareddocuments://", ["archivos", "files"]),
        ("Libros", "ibooks://", ["libros", "books"]),
        ("Casa", "com.apple.home://", ["casa", "home"]),
        ("Salud", "x-apple-health://", ["salud"]),
        ("El Tiempo", "weather://", ["tiempo", "eltiempo"]),
        ("Ajustes", "App-prefs:", ["ajustes", "configuracion"]),
        ("Tailscale", "tailscale://", ["tailscale"]),
    ]

    private static let enElOrdenador = ["en el ordenador", "en mi ordenador", "del ordenador", "en el mac", "en mi mac",
                                        "del mac", "en el pc", "en mi pc", "en el portatil", "en el escritorio"]

    private static let orden = try! NSRegularExpression(
        pattern: #"^(?:(?:me )?(?:puedes|podrias) )?(?:abre|abreme|abrir|abra|me abres|lanza|inicia|quiero abrir) (.+)$"#)

    /// La app del iPhone que pide la frase, o nil si no es «abre X» para el móvil (entonces va al Mac).
    static func app(para frase: String) -> App? {
        var t = frase.lowercased().folding(options: [.diacriticInsensitive], locale: Locale(identifier: "es"))
        t = t.replacingOccurrences(of: #"[¿?¡!.,;:"«»]"#, with: " ", options: .regularExpression)
        t = t.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        if enElOrdenador.contains(where: { t.contains($0) }) { return nil }
        for saludo in ["oye ", "jarvis ", "porfa ", "por favor "] where t.hasPrefix(saludo) { t.removeFirst(saludo.count) }
        guard let m = orden.firstMatch(in: t, range: NSRange(t.startIndex..., in: t)),
              let r = Range(m.range(at: 1), in: t) else { return nil }
        var nombre = String(t[r])
        for coletilla in [" por favor", " porfa", " ya", " en el movil", " en el iphone", " en el telefono", " ahora"]
        where nombre.hasSuffix(coletilla) {
            nombre.removeLast(coletilla.count)
        }
        if nombre.contains(" y ") { return nil }  // «abre Spotify y pon…»: eso ya es más que abrir, al Mac
        for articulo in ["la app de ", "la aplicacion de ", "la app ", "el ", "la ", "los ", "las ", "mi ", "mis "] where nombre.hasPrefix(articulo) {
            nombre.removeFirst(articulo.count)
        }
        let clave = nombre.replacingOccurrences(of: " ", with: "")
        guard let (visible, direccion, _) = apps.first(where: { $0.2.contains(clave) }),
              let url = URL(string: direccion) else { return nil }
        return App(nombre: visible, url: url)
    }
}
