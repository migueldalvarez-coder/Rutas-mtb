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


# ------------------------------------------------------------------ cálculo
def elevation(segs):
    pts = [p for s in segs for p in s]
    if len(pts) < 2:
        return None
    cum = [0.0]
    for i in range(1, len(pts)):
        cum.append(cum[-1] + hav(pts[i - 1], pts[i]))
    tot = cum[-1]
    n = max(2, min(300, int(tot / 60)))
    smp, j = [], 0
    for k in range(n):
        c = tot * k / (n - 1)
        while j < len(pts) - 2 and cum[j + 1] < c:
            j += 1
        a, b = pts[j], pts[j + 1]
        t = (c - cum[j]) / (cum[j + 1] - cum[j]) if cum[j + 1] > cum[j] else 0
        smp.append((c, a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
    ele = []
    for k in range(0, len(smp), 100):
        ch = smp[k:k + 100]
        u = 'https://api.open-meteo.com/v1/elevation?latitude=' + ','.join(f'{s[1]:.5f}' for s in ch) + '&longitude=' + ','.join(f'{s[2]:.5f}' for s in ch)
        global BLOCKED
        if BLOCKED >= 3:
            raise RuntimeError('servicio de altitud limitado; la app la calculará')
        for attempt in range(2):
            try:
                req = urllib.request.Request(u, headers=UA)
                with urllib.request.urlopen(req, timeout=60) as f:
                    ele += json.loads(f.read())['elevation']
                BLOCKED = 0
                break
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 1:
                    BLOCKED += e.code == 429
                    raise
                time.sleep(20)
        time.sleep(1.5)
    # interpola en cada punto
    m, out = 0, []
    for c in cum:
        while m < len(smp) - 2 and smp[m + 1][0] < c:
            m += 1
        a, b = smp[m], smp[m + 1]
        t = min(1, max(0, (c - a[0]) / (b[0] - a[0]))) if b[0] > a[0] else 0
        out.append(round(ele[m] + (ele[m + 1] - ele[m]) * t, 1))
    up = dn = 0; ref = ele[0]
    for e in ele:
        if e - ref >= 4: up += e - ref; ref = e
        elif ref - e >= 4: dn += ref - e; ref = e
    return out, up, dn, max(ele), min(ele)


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
        start, end = segs[0][0], segs[-1][-1]
        pts = [p for s in segs for p in s]
        near = min(hav(CENTER, p) for p in pts[::max(1, len(pts) // 200)])
        loop = hav(start, end) <= LOOP_M
        if dist < MIN_KM * 1000 or not loop or near > RADIUS_KM * 1000:
            continue
        r['dist'] = round(dist)
        r['segs'] = [simplify(s) for s in segs]
        sel.append(r)
    print(f'Circulares de más de {MIN_KM} km en {RADIUS_KM} km: {len(sel)}')
    # quitar duplicados (misma salida y misma longitud aproximada)
    sel.sort(key=lambda r: 0 if r['source'].startswith('Gobierno') else 1)
    uniq = []
    for r in sel:
        s0 = r['segs'][0][0]
        if any(hav(s0, u['segs'][0][0]) < 800 and abs(u['dist'] - r['dist']) < 0.1 * r['dist'] for u in uniq):
            continue
        uniq.append(r)
    print(f'Sin duplicados: {len(uniq)}')
    prev = {}
    try:
        for o in json.load(open(OUT))['routes']:
            if o.get('up') is not None:
                prev[o['id']] = o
    except Exception:
        pass
    out = []
    for i, r in enumerate(uniq):
        old = prev.get(r['id'])
        if old and abs(old.get('dist', 0) - r['dist']) < 50 and sum(len(s) for s in old['segs']) == sum(len(s) for s in r['segs']):
            out.append({**r, 'segs': old['segs'], 'up': old['up'], 'dn': old.get('dn'), 'emax': old.get('emax'), 'emin': old.get('emin')})
            continue
        try:
            ev = elevation(r['segs'])
        except Exception as e:
            print('  sin altitud', r['name'], e); ev = None
        k = 0
        segs = []
        for s in r['segs']:
            seg = []
            for p in s:
                seg.append([round(p[0], 5), round(p[1], 5), ev[0][k] if ev else None]); k += 1
            segs.append(seg)
        r['segs'] = segs
        if ev:
            r['up'], r['dn'], r['emax'], r['emin'] = round(ev[1]), round(ev[2]), round(ev[3]), round(ev[4])
        out.append(r)
        if i % 20 == 0:
            print(f'  {i + 1}/{len(uniq)} procesadas')
    os.makedirs('data', exist_ok=True)
    meta = {'updated': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'center': CENTER, 'radius_km': RADIUS_KM, 'min_km': MIN_KM,
            'sources': {'Gobierno de Navarra (IDENA)': 'CC BY 4.0', 'OpenStreetMap': 'ODbL'}}
    with open(OUT, 'w') as f:
        json.dump({**meta, 'routes': out}, f, ensure_ascii=False, separators=(',', ':'))
    print(f'Guardadas {len(out)} rutas en {OUT} ({os.path.getsize(OUT) // 1024} KB)')


if __name__ == '__main__':
    main()
