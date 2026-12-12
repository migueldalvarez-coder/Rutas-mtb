"""Descarga las salidas en bici de Garmin Connect (API personal) y las guarda
cifradas en data/rides.enc para que la web Rutas MTB las pueda leer.

Necesita dos secretos del repositorio:
  GARMIN_API_KEY  -> la clave personal de Garmin Connect
  RIDES_PASSWORD  -> la contraseña con la que se cifran las salidas
"""
import base64, datetime, gzip, io, json, math, os, struct, sys, time, urllib.error, urllib.request, zipfile

API = 'https://personal.connectapi.garmin.com'
OUT = 'data/rides.enc'
KEY = (os.environ.get('GARMIN_API_KEY') or '').strip()
PW = os.environ.get('RIDES_PASSWORD') or ''
YEARS = int(os.environ.get('YEARS') or '5')
ITER = 200000

if not KEY or not PW:
    print('Faltan los secretos GARMIN_API_KEY y/o RIDES_PASSWORD en Settings > Secrets and variables > Actions. No se hace nada.')
    sys.exit(0)

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


def http(url, method='GET', headers=None, retries=3):
    h = {'User-Agent': 'rutas-mtb-sync/1.0', 'Accept': '*/*'}
    h.update(headers or {})
    for i in range(retries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method=method, headers=h, data=b'' if method == 'POST' else None), timeout=90) as f:
                return f.read()
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                raise
            if i == retries - 1:
                raise
        except urllib.error.URLError:
            if i == retries - 1:
                raise
        time.sleep(3 * (i + 1))


def derive(salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(PW.encode())


def decrypt_existing():
    if not os.path.exists(OUT):
        return []
    try:
        j = json.load(open(OUT))
        b = lambda s: base64.b64decode(s)
        pt = AESGCM(derive(b(j['salt']))).decrypt(b(j['iv']), b(j['ct']), None)
        return json.loads(gzip.decompress(pt))['rides']
    except Exception:
        print('No se pudo leer el archivo anterior (¿cambió la contraseña?). Se vuelve a crear.')
        return []


def encrypt(obj):
    salt, iv = os.urandom(16), os.urandom(12)
    ct = AESGCM(derive(salt)).encrypt(iv, gzip.compress(json.dumps(obj, separators=(',', ':')).encode()), None)
    e = lambda x: base64.b64encode(x).decode()
    return json.dumps({'v': 1, 'iter': ITER, 'salt': e(salt), 'iv': e(iv), 'ct': e(ct)})


def hav(a, b):
    r = math.pi / 180
    x = math.sin((b[0] - a[0]) * r / 2) ** 2 + math.cos(a[0] * r) * math.cos(b[0] * r) * math.sin((b[1] - a[1]) * r / 2) ** 2
    return 12742000 * math.asin(math.sqrt(min(1, x)))


def simplify(pts):
    out, last = [], None
    for p in pts:
        if last is None or hav(last, p) >= 25:
            out.append([round(p[0], 5), round(p[1], 5)])
            last = p
    if pts and last is not pts[-1]:
        out.append([round(pts[-1][0], 5), round(pts[-1][1], 5)])
    return out


INV = {1: 0xFF, 2: 0xFFFF, 4: 0xFFFFFFFF}


def parse_fit(b):
    """Devuelve la lista de registros (dict) con posición y métricas."""
    if len(b) < 14 or b[8:12] != b'.FIT':
        return []
    hs = b[0]
    end = min(len(b), hs + struct.unpack_from('<I', b, 4)[0])
    p, defs, recs, sc = hs, {}, [], 180 / 2 ** 31
    last_ts = [None]
    WANT = {253: 'ts', 0: 'la', 1: 'lo', 2: 'alt', 3: 'hr', 4: 'cad', 5: 'dist', 6: 'spd', 7: 'pw', 13: 'tmp', 73: 'espd', 78: 'ealt'}

    def read(d, p0, cts=None):
        if d['g'] == 20:
            r = {}
            for num, sz, off, bt in d['f']:
                k = WANT.get(num)
                if not k or p0 + off + sz > len(b) or sz not in (1, 2, 4):
                    continue
                signed = (bt & 0x1F) in (0x01, 0x03, 0x05) or num in (0, 1, 13)
                fmt = {1: 'b' if signed else 'B', 2: 'h' if signed else 'H', 4: 'i' if signed else 'I'}[sz]
                v = struct.unpack_from(d['e'] + fmt, b, p0 + off)[0]
                inv = {1: 0x7F, 2: 0x7FFF, 4: 0x7FFFFFFF}[sz] if signed else INV[sz]
                if v == inv:
                    continue
                r[k] = v
            if 'ts' in r:
                last_ts[0] = r['ts']
            elif cts is not None and last_ts[0] is not None:
                lt = last_ts[0]
                t = (lt & ~0x1F) + cts
                if cts < (lt & 0x1F):
                    t += 0x20
                r['ts'] = t
                last_ts[0] = t
            if 'la' in r and 'lo' in r and r['la'] != 0:
                r['la'] *= sc
                r['lo'] *= sc
                recs.append(r)
            elif 'ts' in r:
                recs.append(r)
        return p0 + d['s']

    try:
        while p < end:
            h = b[p]; p += 1
            if h & 0x80:
                d = defs.get((h >> 5) & 3)
                if not d:
                    break
                p = read(d, p, h & 0x1F)
                continue
            lt = h & 0x0F
            if h & 0x40:
                p += 1
                e = '<' if b[p] == 0 else '>'; p += 1
                g = struct.unpack_from(e + 'H', b, p)[0]; p += 2
                nf = b[p]; p += 1
                f, s = [], 0
                for _ in range(nf):
                    f.append((b[p], b[p + 1], s, b[p + 2])); s += b[p + 1]; p += 3
                if h & 0x20:
                    nd = b[p]; p += 1
                    for _ in range(nd):
                        s += b[p + 1]; p += 3
                defs[lt] = {'g': g, 'e': e, 'f': f, 's': s}
            else:
                d = defs.get(lt)
                if not d:
                    break
                p = read(d, p)
    except Exception:
        pass
    return recs


def build_ride(recs):
    """Simplifica a ~25 m y guarda las series alineadas con los puntos."""
    pos = [r for r in recs if 'la' in r]
    if len(pos) < 5:
        return None
    t0 = next((r['ts'] for r in recs if 'ts' in r), None)
    step = 25
    total = sum(hav((pos[i - 1]['la'], pos[i - 1]['lo']), (pos[i]['la'], pos[i]['lo'])) for i in range(1, len(pos)))
    if total / step > 2500:
        step = total / 2500
    pts, S = [], {k: [] for k in ('t', 'd', 'e', 'v', 'hr', 'c', 'p')}
    last = None
    cum = 0.0
    prev = None
    for r in pos:
        q = (r['la'], r['lo'])
        if prev is not None:
            cum += hav(prev, q)
        prev = q
        if last is None or hav(last, q) >= step or r is pos[-1]:
            last = q
            pts.append([round(q[0], 5), round(q[1], 5)])
            alt = r['ealt'] / 5 - 500 if 'ealt' in r else (r['alt'] / 5 - 500 if 'alt' in r else None)
            spd = r['espd'] / 1000 if 'espd' in r else (r['spd'] / 1000 if 'spd' in r else None)
            S['t'].append(int(r['ts'] - t0) if ('ts' in r and t0 is not None) else None)
            S['d'].append(round(r['dist'] / 100) if 'dist' in r else round(cum))
            S['e'].append(round(alt, 1) if alt is not None and -500 < alt < 9000 else None)
            S['v'].append(round(spd * 3.6, 1) if spd is not None and spd < 40 else None)
            S['hr'].append(r.get('hr'))
            S['c'].append(r.get('cad'))
            S['p'].append(r.get('pw'))
    for k in list(S):
        if all(v is None for v in S[k]):
            del S[k]
    return pts, S


SUMKEYS = ['distance', 'duration', 'movingDuration', 'elapsedDuration', 'elevationGain', 'elevationLoss', 'averageSpeed', 'maxSpeed', 'averageHR', 'maxHR',
           'calories', 'avgPower', 'maxPower', 'normPower', 'averageBikingCadenceInRevPerMinute', 'maxBikingCadenceInRevPerMinute', 'minElevation', 'maxElevation',
           'aerobicTrainingEffect', 'anaerobicTrainingEffect', 'activityTrainingLoad', 'minTemperature', 'maxTemperature', 'locationName', 'deviceName']


def fit_from_zip(data):
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return parse_fit(data)
    for n in z.namelist():
        if n.lower().endswith('.fit'):
            return parse_fit(z.read(n))
    return []


def is_ride(a):
    k = ((a.get('activityType') or {}).get('typeKey') or '').lower()
    return any(w in k for w in ('bik', 'cycl', 'mountain', 'gravel')) and not any(w in k for w in ('indoor', 'virtual', 'trainer', 'spin'))


def main():
    try:
        tok = http(API + '/personalapitoken-service/personal-api/personal-api-key/token', 'POST', {'Authorization': 'ApiKey ' + KEY}).decode().strip()
    except urllib.error.HTTPError as e:
        print(f'Garmin rechazó la clave (HTTP {e.code}). Puede estar mal copiada o caducada: crea otra y actualiza el secreto GARMIN_API_KEY.')
        sys.exit(1)
    try:
        j = json.loads(tok)
        tok = j if isinstance(j, str) else (j.get('access_token') or j.get('token') or j.get('accessToken') or tok)
    except Exception:
        pass
    tok = tok.strip('"')
    auth = {'Authorization': 'Bearer ' + tok}

    rides = [r for r in decrypt_existing() if r.get('v') == 2]
    have = {r['id'] for r in rides}
    start_date = (datetime.date.today() - datetime.timedelta(days=int(365.25 * YEARS))).isoformat() if YEARS else '2000-01-01'
    end_date = datetime.date.today().isoformat()

    acts = []
    for start in range(0, 10000, 100):
        page = json.loads(http(f'{API}/activitylist-service/activities/search/activities?start={start}&limit=100&startDate={start_date}&endDate={end_date}', headers=auth))
        arr = page if isinstance(page, list) else (page.get('activityList') or page.get('activities') or [])
        acts += arr
        if len(arr) < 100:
            break
    bikes = [a for a in acts if is_ride(a)]
    todo = [a for a in bikes if 'g-' + str(a.get('activityId')) not in have]
    print(f'{len(acts)} actividades en Garmin desde {start_date}; {len(bikes)} en bici; {len(todo)} nuevas por descargar.')

    added = failed = 0
    for a in todo:
        try:
            pts = fit_from_zip(http(f"{API}/download-service/files/activity/{a['activityId']}", headers=auth))
        except Exception as e:
            failed += 1
            continue
        built = build_ride(pts)
        if not built:
            continue
        sp, S = built
        dist = sum(hav(sp[i - 1], sp[i]) for i in range(1, len(sp)))
        if len(sp) < 5 or dist < 500:
            continue
        m = {k: a[k] for k in SUMKEYS if a.get(k) is not None}
        sport = ((a.get('activityType') or {}).get('typeKey') or '')
        rides.append({'v': 2, 'id': 'g-' + str(a['activityId']), 'name': a.get('activityName') or 'Salida', 'date': a.get('startTimeLocal') or a.get('startTimeGMT'), 'sport': sport, 'dist': round(dist), 'pts': sp, 'm': m, 's': S})
        added += 1
        time.sleep(0.3)

    print(f'Añadidas {added} salidas; {failed} no se pudieron descargar. Total guardado: {len(rides)}.')
    if added or not os.path.exists(OUT):
        rides.sort(key=lambda r: r.get('date') or '')
        os.makedirs('data', exist_ok=True)
        with open(OUT, 'w') as f:
            f.write(encrypt({'v': 1, 'updated': datetime.datetime.utcnow().strftime('%Y-%m-%dT%H:%MZ'), 'rides': rides}))


if __name__ == '__main__':
    main()
