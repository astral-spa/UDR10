#!/usr/bin/env python3
"""Genera il sito della Rete UdR 10 dal GTFS.

Uso:
    python3 sito-mappe/build_data.py [percorso_gtfs.zip]

Senza argomento usa tutti gli zip GTFS nella radice del repo. Ogni GTFS vale dalla data
di inizio del suo calendario (start_date più bassa di calendar.txt) fino al giorno prima
dell'inizio del GTFS successivo: così un nuovo GTFS si può caricare subito e le sue
modifiche si vedono solo scegliendo un giorno dalla sua data di validità in poi.
A parità di data di inizio vale lo zip caricato per ultimo (secondo git, altrimenti per data file).

Riempie sito-mappe/template.html con i dati e scrive due copie identiche del sito,
un unico file HTML autonomo: sito-mappe/index.html (pubblicato online) e index.html
nella radice del repo (da aprire con un doppio clic).
"""
import base64
import csv
import datetime
import glob
import io
import json
import math
import os
import re
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
TITOLO = "Rete bus UdR 10"

# Contatore visite GoatCounter: il codice è il nome scelto all'iscrizione (https://CODICE.goatcounter.com).
# Vuoto = nessun contatore. Tutte le visite vanno su un unico percorso, senza distinguere linea
# (#linea-…) o giorno (?giorno=…). Aprendo il file in locale (doppio clic) le visite non si contano.
GOATCOUNTER = "andreaantonini"
GOATCOUNTER_PERCORSO = "/UDR10"

# proxy del tempo reale (Cloudflare Worker, codice in UDR11/proxy-realtime): ritardi delle corse di oggi,
# abbinate col trip_id del GTFS. Nel Worker AGENCY_ID deve comprendere UdR10AutolineeTroiani.
# Vuoto = sito con i soli orari programmati.
REALTIME = "https://udr-realtime.antonini1971.workers.dev"

# raggruppamento delle linee per comune (dal prefisso del codice linea)
COMUNI = {
    "AN": "Anzio", "AP": "Aprilia", "AR": "Ardea", "CI": "Cisterna di Latina", "CO": "Cori",
    "MA": "Maenza", "NE": "Nettuno", "PO": "Pomezia", "PR": "Priverno", "PRO": "Prossedi",
    "RO": "Roccagorga", "SE": "Sezze", "SR": "Sermoneta",
}
INTERCOMUNALI = {"AZNT", "BSZ", "CRCS", "CRMS", "PRFS", "RCFS", "SERC", "SERN"}

# località scritte in testa al nome fermata ("APRILIA/via Toscanini 37") con la grafia estesa
LOCALITA = {
    "CISTERNA": "Cisterna di Latina", "TOR S. LORENZO": "Tor San Lorenzo",
    "ROCCASECCA V.": "Roccasecca dei Volsci",
}
NOMI_COMUNI = set(COMUNI.values()) | {"Lanuvio", "Bassiano", "Norma", "Latina",
                                       "Roccasecca dei Volsci", "Rocca Massima"}
PRINC_OGNI_MIN = 5      # almeno una fermata principale ogni 5 minuti di viaggio
PRINC_NODO_LINEE = 4    # nodo di interscambio: fermata servita da almeno 4 altre linee

# etichette dei calendari, dal codice finale del service_id (udrN_10 -> "10"). Le date in cui vale ogni calendario
# vengono sempre dal GTFS (calendar.txt e calendar_dates.txt); un codice non elencato prende l'etichetta dai giorni.
CALENDARI = {
    "10": "Feriale scolastico",
    "11": "Feriale non scolastico",
    "12": "Feriale ridotto",
    "20": "Sabato scolastico",
    "21": "Sabato non scolastico",
    "30": "Festivo",
    "42": "24 e 31 dicembre",
}
# se per una linea nello stesso giorno valgono più service_id, le loro corse stanno in un solo quadro (calendari_linea).
# Etichette di questi gruppi, per codici finali dei service_id: es. ("10", "15"): "Feriale scolastico con mercato".
# Un gruppo non elencato prende le etichette unite con «+»; i giorni restanti di un calendario, «…, altri giorni»
ETICHETTE_GRUPPI = {}

GIORNI = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]


def find_gtfs():
    """Zip GTFS della radice del repo -> [(data_inizio, percorso)] ordinati per data, uno per data."""
    zips = glob.glob(os.path.join(ROOT, "*.zip"))
    if not zips:
        raise SystemExit("Nessun file .zip GTFS trovato nella radice del repo.")

    def committed(path):
        try:
            out = subprocess.run(["git", "log", "-1", "--format=%ct", "--", os.path.basename(path)],
                                 cwd=ROOT, capture_output=True, text=True).stdout.strip()
            return int(out) if out else float("inf")  # non ancora in git: è il più recente
        except OSError:
            return 0

    def calendar_range(path):
        try:
            zf = zipfile.ZipFile(path)
            cal = read(zf, "calendar.txt")
            starts = [c["start_date"] for c in cal] or [c["date"] for c in read(zf, "calendar_dates.txt")]
            ends = [c["end_date"] for c in cal] + [c["date"] for c in read(zf, "calendar_dates.txt")]
            return (min(starts), max(ends)) if starts else None
        except (zipfile.BadZipFile, KeyError):
            return None

    per_data = {}
    for z in zips:
        rng = calendar_range(z)
        if not rng:
            print(f"Ignorato (non è un GTFS con calendario): {os.path.basename(z)}")
            continue
        # a parità di data di inizio vince lo zip caricato per ultimo, poi quello che finisce più tardi
        key = (committed(z), rng[1], os.path.getmtime(z))
        if rng[0] not in per_data or key > per_data[rng[0]][0]:
            per_data[rng[0]] = (key, z)
    if not per_data:
        raise SystemExit("Nessun GTFS valido nella radice del repo.")
    return sorted((d, z) for d, (_, z) in per_data.items())


def read(zf, name):
    if name not in zf.namelist():
        return []
    with zf.open(name) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))


def area_of(short):
    if short in INTERCOMUNALI:
        return "Linee intercomunali"
    for k in sorted(COMUNI, key=len, reverse=True):
        if short.startswith(k):
            return COMUNI[k]
    return ""


def split_stop_name(name):
    """'APRILIA/via Toscanini 37' -> ('Via Toscanini 37', 'Aprilia'); 'Cimitero (Aprilia)' -> ('Cimitero', 'Aprilia')."""
    name = name.strip()
    if "/" in name:
        loc, rest = name.split("/", 1)
        loc = LOCALITA.get(loc.strip(), loc.strip().title())
        rest = rest.strip()
        return (rest[:1].upper() + rest[1:], loc)
    m = re.match(r"^(.*?)\s*\(([^()]*)\)\s*$", name)
    if m and m.group(2) in NOMI_COMUNI:
        return (m.group(1), m.group(2))
    return (name, "")


def minutes(t):
    # orari al minuto (hh:mm): i secondi si troncano, 06:54:30 -> 06:54
    h, m, _ = (int(x) for x in t.split(":"))
    return h * 60 + m


def encode_polyline(points):
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for v in (ilat - plat, ilon - plon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1f)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)


def simplify(points, tol_m=5.0):
    """Douglas-Peucker in metri."""
    if len(points) < 3:
        return points
    kx = 111320 * math.cos(math.radians(points[0][0]))
    xy = [(p[1] * kx, p[0] * 110540) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            t = 0 if L2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L2))
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
            if d > best:
                best, idx = d, i
        if best > tol_m:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(points, keep) if k]


def line_colors(n):
    # colori distinti, abbastanza scuri da reggere il testo bianco del riquadro linea
    def hsl(h, s, l):
        s, l = s / 100, l / 100
        c = (1 - abs(2 * l - 1)) * s
        x = c * (1 - abs((h / 60) % 2 - 1))
        m = l - c / 2
        r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][int(h // 60) % 6]
        return "#%02X%02X%02X" % tuple(round((v + m) * 255) for v in (r, g, b))
    return [hsl((i * 137.508) % 360, 70, 40) for i in range(n)]


def service_label(weekdays):
    """Insieme di giorni della settimana -> 'Lunedì–Venerdì', 'Sabato', 'Domenica e festivi', …"""
    ds = sorted(weekdays)
    if not ds:
        return "Nessun giorno"
    if ds == [6]:
        return "Domenica e festivi"
    runs, start = [], ds[0]
    for a, b in zip(ds, ds[1:] + [None]):
        if b != a + 1:
            runs.append((start, a))
            start = b
    parts = [GIORNI[a] if a == b else (f"{GIORNI[a]} e {GIORNI[b]}" if b == a + 1 else f"{GIORNI[a]}–{GIORNI[b]}")
             for a, b in runs]
    return ", ".join(parts)


def ymd(d):
    return d.strftime("%Y%m%d")


def deduci_direzioni(trips, st_by_trip):
    """Corse senza direction_id nel GTFS: la direzione è quella delle altre corse della stessa linea che
    percorrono le stesse fermate nello stesso ordine (coppie di fermate consecutive concordi o opposte).
    Senza riscontri restano nella direzione 0, come prima."""
    coppie = defaultdict(Counter)   # (linea, direzione) -> coppie di fermate consecutive
    for t in trips:
        d = (t.get("direction_id") or "").strip()
        if d:
            seq = [r["stop_id"] for r in st_by_trip[t["trip_id"]]]
            coppie[(t["route_id"], d)].update(zip(seq, seq[1:]))
    for t in trips:
        if (t.get("direction_id") or "").strip():
            continue
        seq = [r["stop_id"] for r in st_by_trip[t["trip_id"]]]
        punti = {d: sum(c[(a, b)] - c[(b, a)] for a, b in zip(seq, seq[1:]))
                 for (rid, d), c in coppie.items() if rid == t["route_id"]}
        if punti and max(punti.values()) > 0:
            t["direction_id"] = max(punti, key=punti.get)
            print(f"  direzione dedotta {t['direction_id']} per la corsa {t['trip_id']} (linea {t['route_id']})")


def calendari_linea(svcs, servizi):
    """Quadri di una linea: [(service_id del gruppo, codice del calendario)].

    Se in nessun giorno valgono più service_id insieme, ogni service_id è un quadro. Altrimenti ogni gruppo di giorni
    con gli stessi service_id attivi diventa un calendario (aggiunto a servizi) con tutte le corse di quei giorni."""
    per_giorno = defaultdict(list)
    for s in svcs:
        for g in servizi[s]["date"]:
            per_giorno[g].append(s)
    if all(len(ss) == 1 for ss in per_giorno.values()):
        return [((s,), s) for s in svcs]
    gruppi = defaultdict(list)
    for g in sorted(per_giorno):
        gruppi[tuple(per_giorno[g])].append(g)
    out = []
    for gruppo, ds in gruppi.items():
        if len(gruppo) == 1 and ds == servizi[gruppo[0]]["date"]:
            out.append((gruppo, gruppo[0]))
            continue
        label = ETICHETTE_GRUPPI.get(tuple(s.rsplit("_", 1)[-1] for s in gruppo)) or (
            " + ".join(servizi[s]["label"] for s in gruppo) + (", altri giorni" if len(gruppo) == 1 else ""))
        uguale = next((s for s, v in servizi.items() if v["label"] == label and v["date"] == ds), None)
        if uguale:
            out.append((gruppo, uguale))
            continue
        cid, n = "+".join(gruppo), 2
        while cid in servizi:
            cid, n = "+".join(gruppo) + f"#{n}", n + 1
        # date soppresse in tutti i calendari del gruppo: nel quadro orario "Non si effettua: …"
        esclusi = sorted(set.intersection(*(set(servizi[s]["esclusi"]) for s in gruppo)))
        servizi[cid] = {"label": label, "dal": ds[0], "al": ds[-1], "esclusi": [g for g in esclusi if ds[0] <= g <= ds[-1]],
                        "date": ds, "giorni": len(ds), "solo_date": True,
                        "scol": any(servizi[s]["scol"] for s in gruppo)}
        out.append((gruppo, cid))
    return out


def build(zpath, inizio="00000000", fine="99999999"):
    """Dati del sito per un GTFS, con i calendari limitati al periodo inizio–fine (inclusi)."""
    zf = zipfile.ZipFile(zpath)
    agency = (read(zf, "agency.txt") or [{}])[0]
    routes = read(zf, "routes.txt")
    stops = {s["stop_id"]: s for s in read(zf, "stops.txt")}
    trips = read(zf, "trips.txt")
    calendar = read(zf, "calendar.txt")
    cal_dates = read(zf, "calendar_dates.txt")

    st_by_trip = defaultdict(list)
    for r in read(zf, "stop_times.txt"):
        st_by_trip[r["trip_id"]].append(r)
    for v in st_by_trip.values():
        v.sort(key=lambda r: int(r["stop_sequence"]))
    trips = [t for t in trips if st_by_trip.get(t["trip_id"])]
    deduci_direzioni(trips, st_by_trip)

    # ---- calendari: date di servizio di ogni service_id dal GTFS. calendar.txt dà i giorni della settimana tra
    # start_date ed end_date; poi le eccezioni di calendar_dates.txt (1 = corse aggiunte in quella data, 2 = corse
    # soppresse). Un calendario con i giorni tutti a 0, o assente da calendar.txt, vale solo nelle date aggiunte da
    # calendar_dates.txt: è il caso dei GTFS in cui ogni giorno indica il calendario da usare. Una data che non ha
    # calendari con corse (es. un calendario indicato in calendar_dates.txt ma senza corse) resta senza corse.
    for t in trips:
        t["service_id"] = t["service_id"].strip()
    cal = {c["service_id"].strip(): c for c in read(zf, "calendar.txt")}
    eccezioni = defaultdict(dict)
    for c in read(zf, "calendar_dates.txt"):
        eccezioni[c["service_id"].strip()][c["date"].strip()] = c["exception_type"].strip()
    giorni_gtfs = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    servizi = {}
    for svc in sorted({t["service_id"] for t in trips}):
        c = cal.get(svc) or {}
        wd = {i for i, g in enumerate(giorni_gtfs) if c.get(g, "0").strip() == "1"}
        base = set()
        if wd:
            d = datetime.datetime.strptime(c["start_date"].strip(), "%Y%m%d").date()
            end = datetime.datetime.strptime(c["end_date"].strip(), "%Y%m%d").date()
            while d <= end:
                if d.weekday() in wd:
                    base.add(ymd(d))
                d += datetime.timedelta(days=1)
        ecc = eccezioni.get(svc, {})
        aggiunte = {d for d, e in ecc.items() if e == "1"}
        soppresse = {d for d, e in ecc.items() if e == "2"}
        ds = sorted(d for d in (base | aggiunte) - soppresse if inizio <= d <= fine)
        if not ds:
            continue
        # date soppresse che cadrebbero nel calendario: nel quadro orario "Non si effettua: …"
        esclusi = sorted(d for d in soppresse if d in base and ds[0] <= d <= ds[-1])
        label = CALENDARI.get(svc.rsplit("_", 1)[-1]) or service_label(
            wd or {datetime.datetime.strptime(d, "%Y%m%d").weekday() for d in ds})
        low = label.lower()
        servizi[svc] = {"label": label, "dal": ds[0], "al": ds[-1], "esclusi": esclusi,
                        "date": ds, "giorni": len(ds), "solo_date": not wd,
                        "scol": "scolastic" in low and "non scolastic" not in low}
    used_svc = list(servizi)
    trips = [t for t in trips if t["service_id"] in servizi]
    if not trips:
        return None

    # ---- fermate usate
    used_stops = sorted({r["stop_id"] for t in trips for r in st_by_trip[t["trip_id"]]},
                        key=lambda sid: (*split_stop_name(stops[sid]["stop_name"])[::-1], sid))
    stop_idx = {sid: i for i, sid in enumerate(used_stops)}
    fermate = []
    for sid in used_stops:
        s = stops[sid]
        nome, loc = split_stop_name(s["stop_name"])
        fermate.append([s.get("stop_code") or sid, nome, loc, round(float(s["stop_lat"]), 6), round(float(s["stop_lon"]), 6)])

    # ---- percorsi
    pts = defaultdict(list)
    for r in read(zf, "shapes.txt"):
        pts[r["shape_id"]].append((int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"]),
                                   float(r.get("shape_dist_traveled") or 0)))
    shapes, shape_km = {}, {}
    for sid in sorted({t["shape_id"] for t in trips}):
        seq = sorted(pts.get(sid, []))
        line = [(p[1], p[2]) for p in seq]
        km = seq[-1][3] / 1000 if seq and seq[-1][3] else 0
        if not km and len(line) > 1:  # senza shape_dist_traveled: lunghezza geometrica
            kx = 111.32 * math.cos(math.radians(line[0][0]))
            km = sum(math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 110.54) for a, b in zip(line, line[1:]))
        shapes[sid] = encode_polyline(simplify(line))
        shape_km[sid] = round(km, 1)

    # ---- linee
    route_lines = defaultdict(set)  # fermata -> linee che la servono (per le fermate di interscambio)
    for t in trips:
        for r in st_by_trip[t["trip_id"]]:
            route_lines[r["stop_id"]].add(t["route_id"])

    routes = sorted(routes, key=lambda r: (area_of(r["route_short_name"]) == "Linee intercomunali",
                                          area_of(r["route_short_name"]), r["route_short_name"]))
    colors = line_colors(len(routes))
    cal_linea = {}  # route_id -> [(service_id del gruppo, codice del calendario)]
    for r in routes:
        svcs = {t["service_id"] for t in trips if t["route_id"] == r["route_id"]}
        cal_linea[r["route_id"]] = calendari_linea([s for s in used_svc if s in svcs], servizi)
    usati = {cid for gg in cal_linea.values() for _, cid in gg}
    # i gruppi vicino al loro primo service_id
    used_svc = sorted((s for s in servizi if s in usati), key=lambda s: used_svc.index(re.split(r"[+#]", s)[0]))
    servizi = {s: servizi[s] for s in used_svc}
    labels = Counter(v["label"] for v in servizi.values())
    for s, v in servizi.items():  # due calendari con la stessa etichetta: si distinguono col codice
        if labels[v["label"]] > 1:
            v["label"] += f" ({s})"
    linee = []
    for ri, r in enumerate(routes):
        rtrips = [t for t in trips if t["route_id"] == r["route_id"]]
        if not rtrips:
            continue
        tabs = []
        groups = defaultdict(list)
        for t in rtrips:
            for gruppo, cid in cal_linea[r["route_id"]]:  # una corsa può stare in più calendari
                if t["service_id"] in gruppo:
                    groups[(cid, t["direction_id"] or "0")].append(t)
        for (svc, d), ts in sorted(groups.items(), key=lambda kv: (used_svc.index(kv[0][0]), kv[0][1])):
            tabs.append(make_tab(svc, d, ts, st_by_trip, stops, stop_idx, route_lines))
        color = (r.get("route_color") or "").strip()
        shp = sorted({t["shape_id"] for t in rtrips})
        linee.append({
            "id": r["route_short_name"], "n": r["route_short_name"], "nome": r["route_long_name"] or r["route_short_name"],
            "area": area_of(r["route_short_name"]), "col": "#" + color.upper() if color else colors[ri],
            "shapes": shp, "km": max(shape_km[s] for s in shp), "tab": tabs,
        })

    all_dates = [d for v in servizi.values() for d in v["date"]]
    return {
        "agenzia": {"nome": agency.get("agency_name", ""), "url": agency.get("agency_url", ""),
                    "tel": agency.get("agency_phone", "")},
        # nel sito pubblicato non compaiono il nome del file GTFS né dettagli tecnici
        "periodo": {"dal": min(all_dates), "al": max(all_dates)},
        "servizi": servizi, "fermate": fermate, "shapes": shapes, "shape_km": shape_km, "linee": linee,
    }


def make_tab(svc, d, ts, st_by_trip, stops, stop_idx, route_lines):
    """Quadro orario di una direzione: righe = unione ordinata delle fermate di tutte le corse."""
    # chiave (fermata, n-esima occorrenza): le circolari passano due volte dalla stessa fermata
    def keyed(t):
        seen = Counter()
        out = []
        for r in st_by_trip[t["trip_id"]]:
            out.append((r["stop_id"], seen[r["stop_id"]]))
            seen[r["stop_id"]] += 1
        return out
    ts = sorted(ts, key=lambda t: minutes(st_by_trip[t["trip_id"]][0]["departure_time"]))
    ks = [keyed(t) for t in ts]
    main = Counter(tuple(k) for k in ks).most_common()
    main = max(main, key=lambda kv: (kv[1], len(kv[0])))[0]
    rows = list(main)
    for k in ks:
        prev = -1
        for key in k:
            if key in rows:
                at = rows.index(key)
                if at > prev:
                    prev = at
            else:
                rows.insert(prev + 1, key)
                prev += 1
    pos = {key: i for i, key in enumerate(rows)}

    corse = []
    for t, k in zip(ts, ks):
        o = [None] * len(rows)
        for key, r in zip(k, st_by_trip[t["trip_id"]]):
            o[pos[key]] = minutes(r["departure_time"] or r["arrival_time"])
        # id = trip_id del GTFS, sempre unico (in alcuni GTFS il trip_short_name è il codice del percorso, ripetuto
        # su tante corse); il trip_short_name, se c'è, si mostra come nome della corsa
        corsa = {"id": t["trip_id"], "shape": t["shape_id"], "o": o}
        if t.get("trip_short_name") and t["trip_short_name"] != t["trip_id"]:
            corsa["sn"] = t["trip_short_name"]
        corse.append(corsa)

    # fermate principali (il GTFS non le indica: timepoint è sempre 1)
    princ = [0] * len(rows)
    for c in corse:  # capolinea di ogni corsa
        served = [i for i, v in enumerate(c["o"]) if v is not None]
        princ[served[0]] = princ[served[-1]] = 1
    route_id = ts[0]["route_id"]
    last_com = None
    for i, (sid, _) in enumerate(rows):
        com = split_stop_name(stops[sid]["stop_name"])[1]
        if com in NOMI_COMUNI:
            if last_com and com != last_com:  # ingresso in un altro comune
                princ[i] = 1
            last_com = com
        if len(route_lines[sid] - {route_id}) >= PRINC_NODO_LINEE:
            princ[i] = 1
    longest = max(corse, key=lambda c: sum(v is not None for v in c["o"]))
    last_t = None
    for i, v in enumerate(longest["o"]):
        if v is None:
            continue
        if princ[i] or last_t is None or v - last_t >= PRINC_OGNI_MIN:
            princ[i] = 1
            last_t = v

    heads = Counter(t["trip_headsign"].strip() for t in ts if t["trip_headsign"].strip())
    last = split_stop_name(stops[rows[-1][0]]["stop_name"])[0]
    titolo = heads.most_common(1)[0][0] if heads else last
    titolo = re.sub(r"\s*\((Andata|Ritorno)\)\s*$", "", titolo)
    # colonne in ordine di passaggio: ogni corsa (in ordine di partenza) si inserisce dove crea meno orari fuori
    # ordine con le corse già messe, su tutte le fermate in comune; così una corsa che parte a metà linea alle 14:10
    # va prima di una che vi transita alle 14:14, anche se questa è partita prima dal capolinea
    def dopo(x, y):  # fermate in comune in cui x passa dopo y
        return sum(1 for a, b in zip(x["o"], y["o"]) if a is not None and b is not None and a > b)
    ordinate = []
    for c in corse:
        costo = [0] * (len(ordinate) + 1)
        for k, a in enumerate(ordinate):
            da, dc = dopo(a, c), dopo(c, a)   # a prima di c costa da; a dopo c costa dc
            for p in range(len(costo)):
                costo[p] += da if k < p else dc
        minimo = min(costo)
        p = max(i for i, v in enumerate(costo) if v == minimo)  # a parità, l'ordine di partenza
        ordinate.insert(p, c)
    corse[:] = ordinate
    return {"svc": svc, "dir": d, "titolo": titolo, "fermate": [stop_idx[sid] for sid, _ in rows],
            "princ": princ, "corse": corse}


def main():
    if len(sys.argv) > 1:
        versioni = [("00000000", sys.argv[1])]
    else:
        versioni = find_gtfs()
    dati = []
    for i, (inizio, zpath) in enumerate(versioni):
        fine = "99999999"
        if i + 1 < len(versioni):
            fine = ymd(datetime.datetime.strptime(versioni[i + 1][0], "%Y%m%d").date() - datetime.timedelta(days=1))
        data = build(zpath, inizio, fine)
        if not data:
            print(f"GTFS: {os.path.basename(zpath)} — nessun giorno di servizio nel periodo, ignorato")
            continue
        data["file"] = os.path.basename(zpath)  # solo per il messaggio qui sotto, tolto prima di scrivere il sito
        dati.append(data)
    if not dati:
        raise SystemExit("Nessun GTFS con giorni di servizio.")
    # ogni versione copre i giorni fino all'inizio della successiva (domeniche comprese)
    for a, b in zip(dati, dati[1:]):
        a["periodo"]["al"] = ymd(datetime.datetime.strptime(b["periodo"]["dal"], "%Y%m%d").date() - datetime.timedelta(days=1))
    feed = {"dal": dati[0]["periodo"]["dal"], "al": dati[-1]["periodo"]["al"]}
    for d in dati:
        d["feed"] = feed
        n = sum(len({c["id"] for t in l["tab"] for c in t["corse"]}) for l in d["linee"])
        print(f"GTFS: {d.pop('file')} — in vigore dal {d['periodo']['dal']} al {d['periodo']['al']}: "
              f"{len(d['linee'])} linee, {len(d['fermate'])} fermate, {n} corse")

    with open(os.path.join(HERE, "template.html"), encoding="utf-8") as f:
        html = f.read()
    blob = json.dumps(dati, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(os.path.join(HERE, "logo.png"), "rb") as f:  # logo incluso nella pagina: online va solo index.html
        logo = "data:image/png;base64," + base64.b64encode(f.read()).decode()
    with open(os.path.join(HERE, "icona.png"), "rb") as f:  # icona della scheda e della schermata Home (180×180)
        icona = "data:image/png;base64," + base64.b64encode(f.read()).decode()
    html = html.replace("/*ICONA*/", icona)
    contatore = ""
    if GOATCOUNTER:
        contatore = ('<script>window.goatcounter = { path: () => %s, title: %s };</script>\n'
                     '<script data-goatcounter="https://%s.goatcounter.com/count" async src="https://gc.zgo.at/count.js"></script>'
                     % (json.dumps(GOATCOUNTER_PERCORSO), json.dumps(TITOLO), GOATCOUNTER))
    for old, new in (("/*DATI*/null", blob), ("/*TITOLO*/", TITOLO), ("/*LOGO*/", logo), ("<!--CONTATORE-->", contatore),
                     ('/*REALTIME*/""', json.dumps(REALTIME))):
        if old not in html:
            raise SystemExit(f"Segnaposto {old} non trovato in template.html")
        html = html.replace(old, new)
    for out in (os.path.join(HERE, "index.html"), os.path.join(ROOT, "index.html")):
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
    print(f"index.html: {len(html.encode()) / 1024:.0f} KB — {len(dati)} orari, dal {feed['dal']} al {feed['al']}")


if __name__ == "__main__":
    main()
