// Casos para BuscarSitio.swift (lo compila pruebas/probar_buscar_sitio.sh). Los esperados son de OpenStreetMap;
// lo que importa es que nunca salga un sitio equivocado: mejor nil (Waze busca el texto) que otra calle.
import CoreLocation
import MapKit

func metros(_ a: (Double, Double), _ b: (Double, Double)) -> Double {
    CLLocation(latitude: a.0, longitude: a.1).distance(from: CLLocation(latitude: b.0, longitude: b.1))
}
@main struct Prueba { static func main() async {
let casos: [(String, (Double, Double)?)] = [
    ("Museo del Prado, Calle de Ruiz de Alarcón, 23, 28014 Madrid", (40.4138, -3.6921)),
    ("Calle de Ruiz de Alarcón, 23, 28014 Madrid", (40.4138, -3.6921)),
    ("Museo Guggenheim Bilbao, Abandoibarra Etorb., 2, 48009 Bilbao, Bizkaia", (43.2687, -2.9340)),
    ("Kursaal, Zurriola Hiribidea, 1, 20002 Donostia, Gipuzkoa", (43.3245, -1.9787)),
    ("Puerta del Sol, Madrid", (40.4169, -3.7035)),
    ("Calle Mayor 3, 26001 Logroño", nil),
    ("Gran Vía 10, 48001 Bilbao", nil),
    ("Nagusia kalea 6", nil),
    ("Calle Real 13", nil),
    ("Calle Real 13, Villanueva", nil),
    ("Bar Que No Existe Jamás, Calle Inventada 999, 99999 Ningunsitio", nil),
    ("Mercado de la Ribera, Erribera Kalea, 20, 48005 Bilbao", (43.2560, -2.9235)),
    ("Estadio de San Mamés, Raimundo Pérez Lezama, s/n, 48007 Bilbao", (43.2641, -2.9494)),
]
for (q, esperado) in casos {
    let h = await BuscarSitio.coordenadas(de: q)
    var linea = "\(q.prefix(60)) → "
    if let h {
        linea += String(format: "%.5f,%.5f (%@)", h.lat, h.lon, h.como)
        if let e = esperado { linea += String(format: "  a %.0f m de lo esperado", metros((h.lat, h.lon), e)) }
        if let r = MKReverseGeocodingRequest(location: CLLocation(latitude: h.lat, longitude: h.lon)),
           let item = try? await r.mapItems.first {
            linea += "  [\(item.address?.shortAddress ?? item.name ?? "?")]"
        }
    } else { linea += "nil (Waze lo buscaría por texto)" }
    print(linea)
}
}}
