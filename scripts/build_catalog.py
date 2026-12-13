"""Construye data/catalogo.json: rutas MTB circulares de más de 20 km
en un radio de 100 km de Pamplona, a partir de fuentes abiertas:

  * IDENA (Gobierno de Navarra) - capa "Rutas de BTT", licencia CC BY 4.0
  * OpenStreetMap (Overpass API) - relaciones route=mtb / route=bicycle, ODbL

Para cada ruta calcula distancia, desnivel (Open-Meteo), superficie (OSM)
y guarda la geometría simplificada.
"""
import io, json, math, os, sys, time, urllib.error, urllib.parse, urllib.request, zipfile

CENTER = (42.8125, -1.6458)          # Pamplona
RADIUS_KM = 100
MIN_KM = 20
LOOP_M = 1000                        # inicio y fin a menos de 1 km = circular
OUT = 'data/catalogo.json'
BLOCKED = 0
UA = {'User-Agent': 'rutas-mtb-catalogo/1.0 (github.com/migueldalvarez-coder/Rutas-mtb)'}


def hav(a, b):
    r = math.pi / 180
    x = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742000 * math.asin(math.sqrt(min(1, x)))


def http(url, data=None, timeout=300, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as f:
                return f.read()
        except Exception as e:
            print('  aviso:', url[:80], e)
            if i == tries - 1:
                raise
            time.sleep(10 * (i + 1))


def seglen(s):
    return sum(hav(s[i - 1], s[i]) for i in range(1, len(s)))


def stitch(ways):
    segs = [w for w in ways if len(w) > 1]
    if not segs:
        return []
    used = [False] * len(segs); used[0] = True
    out, chain = [], list(segs[0])
    for _ in range(1, len(segs)):
        end, start = chain[-1], chain[0]
        best, bd, mode = -1, 1e18, 0
        for i, s in enumerate(segs):
            if used[i]:
                continue
            for m, d in enumerate((hav(end, s[0]), hav(end, s[-1]), hav(start, s[-1]), hav(start, s[0]))):
                if d < bd:
                    best, bd, mode = i, d, m + 1
        used[best] = True
        s = segs[best]
        if bd > 60:
            out.append(chain); chain = list(reversed(s)) if mode in (2, 4) else list(s); continue
        if mode == 1: chain += s[1:]
        elif mode == 2: chain += list(reversed(s))[1:]
        elif mode == 3: chain = s[:-1] + chain
        else: chain = list(reversed(s))[:-1] + chain
    out.append(chain)
    if len(out) > 1:
        out.sort(key=len, reverse=True)
        rest, res = out[1:], [out[0]]
        while rest:
            e = res[-1][-1]
            bi, bd, rev = 0, 1e18, False
            for i, c in enumerate(rest):
                d1, d2 = hav(e, c[0]), hav(e, c[-1])
                if d1 < bd: bi, bd, rev = i, d1, False
                if d2 < bd: bi, bd, rev = i, d2, True
            c = rest.pop(bi)
            res.append(list(reversed(c)) if rev else c)
        out = res
    return out


def simplify(seg, step=30):
    o, last = [], None
    for p in seg:
        if last is None or hav(last, p) >= step:
            o.append(p); last = p
    if seg and o[-1] is not seg[-1]:
        o.append(seg[-1])
    return o


def surf_class(t):
    h = t.get('highway', ''); s = (t.get('surface') or '').lower()
    paved = s in ('asphalt', 'paved', 'concrete', 'paving_stones', 'sett', 'chipseal', 'metal') or s.startswith('concrete')
    if h in ('path', 'footway', 'bridleway', 'steps'): return 'road' if paved else 'path'
    if h == 'track': return 'road' if paved else 'track'
    if h == 'cycleway': return 'road' if paved or not s else 'track'
    if h.startswith(('primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'service', 'living_street', 'road', 'trunk')):
        return 'track' if s and not paved else 'road'
    return 'unk'


# ------------------------------------------------------------------ OSM
def from_osm():
    q = f'''[out:json][timeout:600];
(relation["type"="route"]["route"="mtb"](around:{RADIUS_KM * 1000},{CENTER[0]},{CENTER[1]});
 relation["type"="route"]["route"="bicycle"](around:{RADIUS_KM * 1000},{CENTER[0]},{CENTER[1]}););
out geom;'''
    data = None
    for ep in ('https://overpass-api.de/api/interpreter', 'https://overpass.kumi.systems/api/interpreter'):
        try:
            data = json.loads(http(ep, ('data=' + urllib.parse.quote(q)).encode(), timeout=700))
            break
        except Exception:
            continue
    if not data:
        print('OSM: sin respuesta'); return []
    rels = [e for e in data['elements'] if e['type'] == 'relation']
    print(f'OSM: {len(rels)} relaciones recibidas')
    # etiquetas de vías para superficie, por lotes
    wids = sorted({m['ref'] for r in rels for m in r.get('members', []) if m['type'] == 'way'})
    wt = {}
    for i in range(0, len(wids), 2000):
        chunk = wids[i:i + 2000]
        q2 = '[out:json][timeout:300];way(id:' + ','.join(map(str, chunk)) + ');out tags;'
        try:
            d2 = json.loads(http('https://overpass-api.de/api/interpreter', ('data=' + urllib.parse.quote(q2)).encode()))
            for e in d2['elements']:
                wt[e['id']] = e.get('tags', {})
        except Exception:
            pass
        time.sleep(2)
    out = []
    for r in rels:
        t = r.get('tags', {})
        mem = [(m['ref'], [(g['lat'], g['lon']) for g in m.get('geometry', []) if g]) for m in r.get('members', [])
               if m['type'] == 'way' and m.get('geometry') and 'platform' not in (m.get('role') or '') and 'stop' not in (m.get('role') or '')]
        mem = [(ref, g) for ref, g in mem if len(g) > 1]
        if not mem:
            continue
        sf = {'path': 0, 'track': 0, 'road': 0, 'unk': 0}; tot = 0
        for ref, g in mem:
            l = seglen(g); tot += l; sf[surf_class(wt.get(ref, {}))] += l
        surf = {k: round(v / tot, 3) for k, v in sf.items()} if tot and sf['unk'] < tot * 0.9 else None
        segs = stitch([g for _, g in mem])
        name = t.get('name') or t.get('name:es') or t.get('ref') or (f"{t['from']} – {t['to']}" if t.get('from') and t.get('to') else 'Ruta sin nombre')
        keep = {k: v for k, v in t.items() if k in ('network', 'operator', 'ref', 'description', 'website', 'mtb:scale', 'mtb:scale:imba', 'difficulty', 'from', 'to', 'distance', 'route')}
        out.append({'id': f'osm-{r["id"]}', 'osmId': r['id'], 'name': name, 'source': 'OpenStreetMap', 'kind': t.get('route'),
                    'licence': 'ODbL © colaboradores de OpenStreetMap', 'link': f'https://www.openstreetmap.org/relation/{r["id"]}',
                    'tags': keep, 'surf': surf, 'segs': segs})
    return out


# ------------------------------------------------------------------ IDENA
def from_idena():
    try:
        import shapefile
        from pyproj import CRS, Transformer
    except ImportError:
        print('IDENA: faltan pyshp/pyproj'); return []
    try:
        z = zipfile.ZipFile(io.BytesIO(http('https://idena.navarra.es/descargas/DOTACI_Lin_RutasBTT.zip')))
    except Exception as e:
        print('IDENA: no se pudo descargar', e); return []
    names = z.namelist()
    base = next((n[:-4] for n in names if n.lower().endswith('.shp')), None)
    if not base:
        print('IDENA: sin .shp', names); return []
    get = lambda ext: io.BytesIO(z.read(next(n for n in names if n.lower() == (base + ext).lower())))
    prj = next((z.read(n).decode('latin-1') for n in names if n.lower() == (base + '.prj').lower()), None)
    src = CRS.from_wkt(prj) if prj else CRS.from_epsg(25830)
    tr = Transformer.from_crs(src, 'EPSG:4326', always_xy=True)
    enc = 'cp1252'
    for n in names:
        if n.lower() == (base + '.cpg').lower():
            enc = z.read(n).decode().strip() or enc
    rd = shapefile.Reader(shp=get('.shp'), shx=get('.shx'), dbf=get('.dbf'), encoding=enc, encodingErrors='replace')
    fields = [f[0] for f in rd.fields[1:]]
    print(f'IDENA: {len(rd)} elementos; campos: {fields}')
    out = []
    for i, sr in enumerate(rd.iterShapeRecords()):
        rec = {k: (str(v).strip() if v is not None else '') for k, v in zip(fields, sr.record)}
        if i < 3:
            print('  ejemplo:', rec)
        shp = sr.shape
        parts = list(shp.parts) + [len(shp.points)]
        segs = []
        for a, b in zip(parts[:-1], parts[1:]):
            seg = []
            for x, y in shp.points[a:b]:
                lo, la = tr.transform(x, y)
                seg.append((la, lo))
            if len(seg) > 1:
                segs.append(seg)
        if not segs:
            continue
        segs = stitch(segs)
        low = {k.lower(): v for k, v in rec.items()}
        name = next((low[k] for k in ('nombre', 'denominaci', 'denominacion', 'nom_ruta', 'ruta', 'name', 'titulo') if low.get(k)), '') or f'Ruta BTT {i + 1}'
        g = lambda k: (low.get(k) or '').strip()
        img = g('imagen'); img = img[img.find('http'):] if 'http' in img else ''
        tags = {'difficulty': g('dificultad'), 'description': g('descripcio'), 'fuente': g('fuente'), 'longitud_oficial': g('longitud'), 'desnivel_oficial': g('desnivel'), 'duracion': g('duracion')}
        tags = {k: v for k, v in tags.items() if v}
        url = g('url') if g('url').startswith('http') else None
        out.append({'id': f"idena-{g('idruta') or i}", 'name': name, 'source': 'Gobierno de Navarra (IDENA)', 'kind': 'mtb',
                    'licence': 'CC BY 4.0 © Gobierno de Navarra', 'link': url or 'https://datosabiertos.navarra.es/dataset/spasitnadotaci_lin_rutasbtt-xml',
                    'image': img or None, 'gpx': g('descarga') if g('descarga').startswith('http') else None, 'origin': g('fuente') or None,
                    'tags': tags, 'surf': None, 'segs': segs})
    return out


# ------------------------------------------------------------------ geometría
def to_xy(p, lat0):
    return (p[1] * 111320 * math.cos(math.radians(lat0)), p[0] * 110540)


def dp(seg, tol=2.0):
    """Douglas-Peucker en metros: conserva la forma (curvas cerradas) quitando puntos redundantes."""
    if len(seg) < 3:
        return list(seg)
    lat0 = seg[0][0]
    xy = [to_xy(p, lat0) for p in seg]
    keep = [False] * len(seg); keep[0] = keep[-1] = True
    stack = [(0, len(seg) - 1)]
    while stack:
        a, b = stack.pop()
        ax, ay = xy[a]; bx, by = xy[b]; dx, dy = bx - ax, by - ay; L = dx * dx + dy * dy
        best, bi = -1, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            if L == 0:
                d = math.hypot(px - ax, py - ay)
            else:
                t = max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L))
                d = math.hypot(px - ax - t * dx, py - ay - t * dy)
            if d > best:
                best, bi = d, i
        if best > tol:
            keep[bi] = True
            stack += [(a, bi), (bi, b)]
    return [p for p, k in zip(seg, keep) if k]


def densify(seg, step=25, with_idx=False):
    """Puntos cada ~25 m (para muestrear altitud y superficie). Con with_idx devuelve la posición de cada punto original."""
    out = [seg[0]]; idx = [0]
    for i in range(1, len(seg)):
        a, b = seg[i - 1], seg[i]; d = hav(a, b)
        n = int(d // step)
        for k in range(1, n + 1):
            f = k * step / d
            if f < 1:
                out.append((a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f))
        out.append(b); idx.append(len(out) - 1)
    return (out, idx) if with_idx else out


# ------------------------------------------------------------------ reparación de huecos (BRouter)
def brouter(a, b):
    u = f'https://brouter.de/brouter?lonlats={a[1]:.6f},{a[0]:.6f}|{b[1]:.6f},{b[0]:.6f}&profile=trekking&alternativeidx=0&format=geojson'
    try:
        j = json.loads(http(u, timeout=60, tries=2))
        c = j['features'][0]['geometry']['coordinates']
        return [(x[1], x[0]) for x in c]
    except Exception as e:
        print('   BRouter sin ruta', e)
        return None


def repair(segs, max_gap=1500):
    """Une tramos separados: los huecos cortos se rellenan siguiendo caminos reales (BRouter)."""
    if len(segs) <= 1:
        return segs, 0
    fixed = 0
    out = [list(segs[0])]
    for s in segs[1:]:
        g = hav(out[-1][-1], s[0])
        if g <= 15:
            out[-1] += list(s[1:]); continue
        if g <= max_gap:
            path = brouter(out[-1][-1], s[0])
            time.sleep(1)
            if path and len(path) > 1 and seglen(path) < g * 3 + 200:
                out[-1] += path[1:] + list(s[1:]); fixed += 1; continue
        out.append(list(s))
    return out, fixed


def quality(segs, official_km):
    pts = [p for s in segs for p in s]
    gaps = [hav(segs[i - 1][-1], segs[i][0]) for i in range(1, len(segs))]
    jump = max((hav(pts[i - 1], pts[i]) for i in range(1, len(pts))), default=0)
    dist = sum(seglen(s) for s in segs)
    closure = hav(pts[0], pts[-1])
    diff = None
    if official_km:
        try:
            ok = float(str(official_km).replace(',', '.'))
            if ok > 0:
                diff = round((dist / 1000 - ok) / ok * 100, 1)
        except ValueError:
            pass
    checks = {
        'continuo': len(segs) == 1,
        'circular': closure <= 300,
        'longitud': diff is None or abs(diff) <= 12,
    }
    return {'ok': all(checks.values()), 'checks': checks, 'tramos': len(segs), 'hueco_max': round(max(gaps, default=0)),
            'salto_max': round(jump), 'cierre': round(closure), 'dif_oficial': diff}


# ------------------------------------------------------------------ altitud: MDT IGN 25 m (y Copernicus de reserva)
class Grid:
    def __init__(self, x0, y0, dx, dy, ncols, nrows, data, nodata):
        self.x0, self.y0, self.dx, self.dy, self.nc, self.nr, self.d, self.nd = x0, y0, dx, dy, ncols, nrows, data, nodata

    def at(self, lat, lon):
        # y0 = latitud del borde superior; filas hacia abajo
        fx = (lon - self.x0) / self.dx - 0.5
        fy = (self.y0 - lat) / self.dy - 0.5
        i, j = int(math.floor(fy)), int(math.floor(fx))
        if i < 0 or j < 0 or i + 1 >= self.nr or j + 1 >= self.nc:
            return None
        v = [self.d[i][j], self.d[i][j + 1], self.d[i + 1][j], self.d[i + 1][j + 1]]
        if any(x is None or x == self.nd or x < -500 for x in v):
            return None
        tx, ty = fx - j, fy - i
        return (v[0] * (1 - tx) + v[1] * tx) * (1 - ty) + (v[2] * (1 - tx) + v[3] * tx) * ty


DEM_SRC = {'ign': 0, 'cop': 0}


def ign_grid(s, w, n, e):
    res = 0.00025
    W, H = int((e - w) / res) + 1, int((n - s) / res) + 1
    u = ('https://servicios.idee.es/wcs-inspire/mdt?SERVICE=WCS&VERSION=1.0.0&REQUEST=GetCoverage&COVERAGE=Elevacion4258_25'
         f'&CRS=EPSG:4258&RESPONSE_CRS=EPSG:4258&BBOX={w:.5f},{s:.5f},{e:.5f},{n:.5f}&WIDTH={W}&HEIGHT={H}&FORMAT=application/asc')
    txt = http(u, timeout=180, tries=2).decode('latin-1')
    if not txt.lstrip().lower().startswith('ncols'):
        raise RuntimeError('respuesta IGN inesperada: ' + txt[:200].replace('\n', ' '))
    lines = txt.split('\n')
    hdr, k = {}, 0
    while k < len(lines) and lines[k].split() and lines[k].split()[0].replace('_', '').isalpha():
        a = lines[k].split(); hdr[a[0].lower()] = float(a[1]); k += 1
    nc, nr = int(hdr['ncols']), int(hdr['nrows'])
    dx = hdr.get('cellsize', hdr.get('dx')); dy = hdr.get('cellsize', hdr.get('dy'))
    x0 = hdr.get('xllcorner', hdr.get('xllcenter', 0) - dx / 2)
    yll = hdr.get('yllcorner', hdr.get('yllcenter', 0) - dy / 2)
    nd = hdr.get('nodata_value', -9999)
    vals = ' '.join(lines[k:]).split()
    data = [[float(vals[r * nc + c]) for c in range(nc)] for r in range(nr)]
    return Grid(x0, yll + nr * dy, dx, dy, nc, nr, data, nd)


_cop = {}


def cop_at(lat, lon):
    try:
        import rasterio
    except ImportError:
        return None
    la, lo = math.floor(lat), math.floor(lon)
    key = (la, lo)
    if key not in _cop:
        ns = f"N{la:02d}" if la >= 0 else f"S{-la:02d}"
        ew = f"E{lo:03d}" if lo >= 0 else f"W{-lo:03d}"
        name = f'Copernicus_DSM_COG_10_{ns}_00_{ew}_00_DEM'
        try:
            ds = rasterio.open(f'https://copernicus-dem-30m.s3.amazonaws.com/{name}/{name}.tif')
            arr = ds.read(1)
            _cop[key] = (ds.transform, arr)
        except Exception as e:
            print('   Copernicus no disponible', name, e); _cop[key] = None
    t = _cop[key]
    if not t:
        return None
    tr, arr = t
    col, row = ~tr * (lon, lat)
    i, j = int(row), int(col)
    if 0 <= i < arr.shape[0] and 0 <= j < arr.shape[1]:
        return float(arr[i, j])
    return None


def elevations(pts):
    lats = [p[0] for p in pts]; lons = [p[1] for p in pts]
    s, n, w, e = min(lats) - 0.003, max(lats) + 0.003, min(lons) - 0.003, max(lons) + 0.003
    g = None
    try:
        g = ign_grid(s, w, n, e)
    except Exception as ex:
        print('   IGN MDT no disponible:', ex)
    out = []
    for p in pts:
        v = g.at(p[0], p[1]) if g else None
        if v is not None and v <= 0:
            v = None  # fuera de España el MDT del IGN devuelve 0
        if v is not None:
            DEM_SRC['ign'] += 1
        else:
            v = cop_at(p[0], p[1])
            if v is not None:
                DEM_SRC['cop'] += 1
        out.append(None if v is None else round(v, 1))
    # rellena huecos sueltos por interpolación
    idx = [i for i, v in enumerate(out) if v is not None]
    if not idx:
        return None, None
    for i in range(len(out)):
        if out[i] is None:
            a = max([k for k in idx if k < i], default=None); b = min([k for k in idx if k > i], default=None)
            out[i] = out[a] if b is None else out[b] if a is None else round(out[a] + (out[b] - out[a]) * (i - a) / (b - a), 1)
    src = 'MDT IGN 25 m' if DEM_SRC['ign'] and g and any(g.at(p[0], p[1]) not in (None, 0) and (g.at(p[0], p[1]) or 0) > 0 for p in pts[:50]) else 'Copernicus DEM 30 m'
    return out, src


def elev_stats(pts, ele):
    up = dn = 0; ref = ele[0]
    for e in ele:
        if e - ref >= 3: up += e - ref; ref = e
        elif ref - e >= 3: dn += ref - e; ref = e
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + hav(pts[i - 1], pts[i]))
    mx, j = 0, 0
    for i in range(len(pts)):
        while j < len(pts) - 1 and cum[j] - cum[i] < 100:
            j += 1
        if cum[j] - cum[i] >= 100:
            g = (ele[j] - ele[i]) / (cum[j] - cum[i])
            mx = max(mx, g)
    return round(up), round(dn), round(max(ele)), round(min(ele)), round(mx * 100, 1)


# ------------------------------------------------------------------ superficie y dificultad técnica por los caminos de OSM
def surface_and_tech(pts):
    smp = []
    acc = 1e9
    for i, p in enumerate(pts):
        if i:
            acc += hav(pts[i - 1], p)
        if acc >= 80:
            smp.append(p); acc = 0
    if len(smp) > 400:
        smp = smp[::math.ceil(len(smp) / 400)]
    coords = ','.join(f'{p[0]:.5f},{p[1]:.5f}' for p in smp)
    q = f'[out:json][timeout:180];way[highway](around:15,{coords});out tags geom;'
    try:
        d = None
        for ep in ('https://overpass-api.de/api/interpreter', 'https://overpass.kumi.systems/api/interpreter', 'https://maps.mail.ru/osm/tools/overpass/api/interpreter'):
            try:
                d = json.loads(http(ep, ('data=' + urllib.parse.quote(q)).encode(), timeout=240, tries=2)); break
            except Exception:
                time.sleep(5)
        if d is None:
            raise RuntimeError('Overpass no responde')
    except Exception as e:
        print('   sin superficie', e); return None, None
    ways = [(w.get('tags', {}), [(g['lat'], g['lon']) for g in w.get('geometry', []) if g]) for w in d.get('elements', []) if w.get('geometry')]
    # índice simple por celdas
    cell = {}
    for wi, (t, g) in enumerate(ways):
        for k in range(1, len(g)):
            a, b = g[k - 1], g[k]
            for c in {(round(a[0], 3), round(a[1], 3)), (round(b[0], 3), round(b[1], 3))}:
                cell.setdefault(c, []).append((wi, a, b))
    def segdist(p, a, b):
        lat0 = p[0]; P = to_xy(p, lat0); A = to_xy(a, lat0); B = to_xy(b, lat0)
        dx, dy = B[0] - A[0], B[1] - A[1]; L = dx * dx + dy * dy
        t = 0 if L == 0 else max(0, min(1, ((P[0] - A[0]) * dx + (P[1] - A[1]) * dy) / L))
        return math.hypot(P[0] - A[0] - t * dx, P[1] - A[1] - t * dy)
    sf = {'path': 0, 'track': 0, 'road': 0, 'unk': 0}; sc = {}; tot = 0
    dense = densify(pts, 25)
    for i in range(1, len(dense)):
        p = dense[i]; l = hav(dense[i - 1], p); tot += l
        cands = []
        for di in (-0.001, 0, 0.001):
            for dj in (-0.001, 0, 0.001):
                cands += cell.get((round(p[0] + di, 3), round(p[1] + dj, 3)), [])
        best, bw = 16, None
        for wi, a, b in cands:
            dd = segdist(p, a, b)
            if dd < best:
                best, bw = dd, wi
        if bw is None:
            sf['unk'] += l; continue
        t = ways[bw][0]
        sf[surf_class(t)] += l
        v = t.get('mtb:scale')
        if v and v[:1].isdigit():
            sc[int(v[:1])] = sc.get(int(v[:1]), 0) + l
    surf = {k: round(v / tot, 3) for k, v in sf.items()} if tot else None
    tech = None; tt = sum(sc.values())
    if tt > 0:
        acc = 0
        for k in sorted(sc, reverse=True):
            acc += sc[k]
            if acc >= tt * 0.1:
                tech = k; break
    return surf, tech


def town(p):
    try:
        j = json.loads(http(f'https://nominatim.openstreetmap.org/reverse?format=jsonv2&zoom=14&accept-language=es&lat={p[0]:.5f}&lon={p[1]:.5f}', timeout=30, tries=2))
        a = j.get('address', {})
        time.sleep(1.1)
        return a.get('village') or a.get('town') or a.get('city') or a.get('municipality') or a.get('county')
    except Exception:
        return None


def main():
    routes = []
    for fn in (from_idena, from_osm):
        try:
            routes += fn()
        except Exception as e:
            print('Error en', fn.__name__, e)
    print(f'Total bruto: {len(routes)}')
    sel = []
    for r in routes:
        segs = r['segs']
        dist = sum(seglen(s) for s in segs)
        pts = [p for s in segs for p in s]
        near = min(hav(CENTER, p) for p in pts[::max(1, len(pts) // 200)])
        if dist < MIN_KM * 1000 or near > RADIUS_KM * 1000 or hav(segs[0][0], segs[-1][-1]) > LOOP_M:
            continue
        r['dist'] = dist
        sel.append(r)
    sel.sort(key=lambda r: 0 if r['source'].startswith('Gobierno') else 1)
    uniq = []
    for r in sel:
        s0 = r['segs'][0][0]
        if any(hav(s0, u['segs'][0][0]) < 800 and abs(u['dist'] - r['dist']) < 0.1 * r['dist'] for u in uniq):
            continue
        uniq.append(r)
    print(f'Circulares de más de {MIN_KM} km a menos de {RADIUS_KM} km, sin duplicados: {len(uniq)}')
    os.makedirs('data/rutas', exist_ok=True)
    index = []
    for i, r in enumerate(uniq):
        print(f'[{i + 1}/{len(uniq)}] {r["name"]}')
        segs, fixed = repair(r['segs'])
        big_gap = max((hav(segs[k - 1][-1], segs[k][0]) for k in range(1, len(segs))), default=0)
        if big_gap > 2000:
            print('   descartada: no es un circuito continuo (hueco de', round(big_gap), 'm)'); continue
        cl = hav(segs[-1][-1], segs[0][0])
        if 30 < cl <= 1500 and len(segs) == 1:
            path = brouter(segs[-1][-1], segs[0][0]); time.sleep(1)
            if path and seglen(path) < cl * 3 + 300:
                segs[-1] = list(segs[-1]) + path[1:]; fixed += 1
        segs = [dp(s, 2.0) for s in segs]
        official = r['tags'].get('longitud_oficial') or r['tags'].get('distance')
        q = quality(segs, official)
        q['reparados'] = fixed
        pts = [p for s in segs for p in s]
        dist = sum(seglen(s) for s in segs)
        dense, oidx = densify(pts, 25, with_idx=True)
        ele, src = elevations(dense)
        full = []
        if ele:
            k = 0
            for s in segs:
                fs = []
                for p in s:
                    fs.append([round(p[0], 6), round(p[1], 6), ele[oidx[k]]]); k += 1
                full.append(fs)
            up, dn, emax, emin, smax = elev_stats(dense, ele)
        else:
            full = [[[round(p[0], 6), round(p[1], 6), None] for p in s] for s in segs]
            up = dn = emax = emin = smax = None
        surf, tech = surface_and_tech(pts)
        time.sleep(3)
        if surf is None:
            surf = r.get('surf')
        tn = town(pts[0])
        rid = r['id']
        with open(f'data/rutas/{rid}.json', 'w') as f:
            json.dump({'id': rid, 'segs': full}, f, separators=(',', ':'))
        light = []
        for s in full:
            o, last = [], None
            for p in s:
                if last is None or hav(last, p) >= 40:
                    o.append(p); last = p
            if o[-1] is not s[-1]:
                o.append(s[-1])
            light.append(o)
        index.append({**{k: v for k, v in r.items() if k not in ('segs', 'dist')}, 'segs': light, 'full': f'data/rutas/{rid}.json',
                      'dist': round(dist), 'up': up, 'dn': dn, 'emax': emax, 'emin': emin, 'smax': smax, 'surf': surf, 'tech': tech,
                      'town': tn, 'dem': src, 'q': q, 'npts': sum(len(s) for s in full)})
        print(f'   {dist / 1000:.1f} km, +{up} m, {src}, tramos {q["tramos"]}, reparados {fixed}, fiable={q["ok"]}')
    meta = {'updated': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'center': CENTER, 'radius_km': RADIUS_KM, 'min_km': MIN_KM,
            'dem': DEM_SRC, 'sources': {'Gobierno de Navarra (IDENA)': 'CC BY 4.0', 'OpenStreetMap': 'ODbL', 'MDT IGN': 'CC BY 4.0 scne.es'}}
    with open(OUT, 'w') as f:
        json.dump({**meta, 'routes': index}, f, ensure_ascii=False, separators=(',', ':'))
    ok = sum(1 for r in index if r['q']['ok'])
    print(f'Guardadas {len(index)} rutas ({ok} con GPX verificado). Altitud: {DEM_SRC}. {os.path.getsize(OUT) // 1024} KB')


if __name__ == '__main__':
    main()
