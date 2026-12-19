"""Fetch finished matches + league tables from PitchAPI and store them in B2 under pitch/.
pitch/openapi.json              full API spec (once a day)
pitch/index.json                list of stored matches (newest first)
pitch/<date>/day.json           all matches on that date
pitch/<date>/<id>/<part>.json   match detail parts
pitch/standings/<slug>.json     league table computed from every played match (PL, LaLiga, Serie A, Bundesliga, Ligue 1, UCL)
pitch/players/<id>.webp         player photos; pitch/players/_have.json = list of photos already stored
pitch/_last.log                 what happened on the last run

BUCKET BUDGET (Backblaze free tier: 2,500 Class B reads + 2,500 Class C lists per day, uploads free):
this script makes 2 Class B reads per run (index.json + _have.json) = 24 a day. Never add per-file exists() checks.
"""
import os, io, json, datetime, requests
from b2sdk.v2 import InMemoryAccountInfo, B2Api

BASE = "https://api.pitchapi.dev"
H = {"X-API-KEY": os.environ["PITCH_KEY"]}
BIG = ["champions league", "europa league", "conference league", "premier league",
       "laliga", "la liga", "serie a", "bundesliga", "ligue 1", "fa cup", "copa del rey",
       "carabao", "supercopa", "world cup", "nations league", "club world cup"]
PARTS = ["", "/shots", "/events", "/lineups", "/stats", "/advanced", "/advanced/players",
         "/advanced/network", "/network", "/passes", "/momentum", "/players", "/average-positions", "/heatmaps"]
TABLES = {"premier-league": ["premier league"], "laliga": ["laliga", "la liga"], "serie-a": ["serie a"],
          "bundesliga": ["bundesliga"], "ligue-1": ["ligue 1"], "champions-league": ["champions league"]}

api = B2Api(InMemoryAccountInfo())
api.authorize_account("production", os.environ["B2_KEY_ID"], os.environ["B2_APP_KEY"])
bucket = api.get_bucket_by_name("shorts-futbolox")
log = []
now = datetime.datetime.utcnow()

def put(key, obj):  # upload = Class A = free
    bucket.upload_bytes(json.dumps(obj, ensure_ascii=False, indent=1).encode(), key, content_type="application/json")

def read_json(key, default):  # 1 Class B read
    try:
        buf = io.BytesIO(); bucket.download_file_by_name(key).save(buf); return json.loads(buf.getvalue())
    except Exception:
        return default

def get(path, params=None):
    r = requests.get(BASE + path, headers=H, params=params, timeout=30)
    log.append(f"{r.status_code} {path}")
    return r.json() if r.status_code == 200 else None

def items(j):
    d = j.get("data", j) if isinstance(j, dict) else j
    if isinstance(d, dict):
        for k in ("matches", "items", "results", "leagues"):
            if isinstance(d.get(k), list): return d[k]
    return d if isinstance(d, list) else []

# ---- player photos: one manifest read instead of one check per photo ----
have_photos = read_json("pitch/players/_have.json", None)
if have_photos is None:  # first run after this update: build it once from a listing (Class C, about 1 call per 1000 files)
    have_photos = [fv.file_name.split("/")[-1].split(".")[0] for fv, _ in bucket.ls("pitch/players", latest_only=True)]
have_photos = set(have_photos)
new_photos = 0

def save_photos(obj):
    global new_photos
    if isinstance(obj, list):
        for v in obj: save_photos(v)
        return
    if not isinstance(obj, dict):
        return
    pid, url = obj.get("id"), obj.get("image_url")
    if isinstance(pid, str) and pid.startswith("p_") and isinstance(url, str) and url and pid not in have_photos:
        have_photos.add(pid)
        try:
            r = requests.get(url, timeout=30)
            if r.status_code == 200 and r.content:
                bucket.upload_bytes(r.content, f"pitch/players/{pid}.webp", content_type=r.headers.get("content-type", "image/webp"))
                new_photos += 1
        except Exception as e:
            log.append(f"photo error {pid} {e}")
    for v in obj.values():
        if isinstance(v, (dict, list)): save_photos(v)

# ---- API spec once a day ----
if now.hour < 2:
    try:
        spec = requests.get("https://pitchapi.dev/openapi.json", timeout=30)
        if spec.status_code == 200:
            bucket.upload_bytes(spec.content, "pitch/openapi.json", content_type="application/json")
    except Exception as e:
        log.append(f"spec error {e}")

# ---- new finished matches (last 3 days) ----
idx = read_json("pitch/index.json", [])
have = {m["id"] for m in idx}
today = now.date()
for d in [today - datetime.timedelta(days=i) for i in range(3)]:
    ds = d.isoformat()
    day = get(f"/v1/date/{ds}")
    if not day:
        continue
    put(f"pitch/{ds}/day.json", day)
    for m in items(day):
        mid = m.get("id") or m.get("match_id")
        comp = json.dumps(m.get("league") or m.get("competition") or "").lower()
        if not mid or mid in have or not any(b in comp for b in BIG):
            continue
        status = str(m.get("status", "")).lower()
        if status and not any(s in status for s in ("finish", "ft", "ended", "played", "complete")):
            continue
        got = []
        for p in PARTS:
            j = get(f"/v1/matches/{mid}{p}")
            if j is not None:
                save_photos(j)  # photos come from the fresh API data, no bucket reads
                put(f"pitch/{ds}/{mid}/{(p.strip('/').replace('/', '_') or 'match')}.json", j)
                got.append(p or "match")
        if got:
            home = (m.get("home_team") or {}).get("name"); away = (m.get("away_team") or {}).get("name")
            idx.insert(0, {"id": mid, "date": ds, "home": home, "away": away,
                           "score": f"{m.get('score_home')}-{m.get('score_away')}",
                           "comp": comp.strip('"')[:60], "parts": got})
            have.add(mid)

# ---- league tables, every 6 hours, computed from all played matches of the current season ----
def name_of(t):
    return t.get("name") if isinstance(t, dict) else t

def build_table(matches):
    tab = {}
    for m in matches:
        h, a = name_of(m.get("home_team") or m.get("home")), name_of(m.get("away_team") or m.get("away"))
        sh, sa = m.get("score_home"), m.get("score_away")
        if h is None or a is None or sh is None or sa is None:
            continue
        for team in (h, a):
            tab.setdefault(team, {"team": team, "p": 0, "w": 0, "d": 0, "l": 0, "gf": 0, "ga": 0, "pts": 0, "form": []})
        for team, gf, ga in ((h, sh, sa), (a, sa, sh)):
            r = tab[team]; r["p"] += 1; r["gf"] += gf; r["ga"] += ga
            res = "W" if gf > ga else ("D" if gf == ga else "L")
            r[{"W": "w", "D": "d", "L": "l"}[res]] += 1
            r["pts"] += {"W": 3, "D": 1, "L": 0}[res]
            r["form"].append((str(m.get("date") or m.get("kickoff") or ""), res))
    rows = []
    for r in tab.values():
        r["gd"] = r["gf"] - r["ga"]; r["form"] = "".join(x[1] for x in sorted(r["form"])[-5:]); rows.append(r)
    rows.sort(key=lambda r: (-r["pts"], -r["gd"], -r["gf"], r["team"]))
    for i, r in enumerate(rows):
        r["pos"] = i + 1
    return rows

if now.hour % 6 < 2:
    leagues = items(get("/v1/leagues") or {})
    for slug, names in TABLES.items():
        lg = next((l for l in leagues if any(n in str(l.get("name", "")).lower() for n in names)
                   and "women" not in str(l.get("name", "")).lower()), None)
        if not lg:
            log.append(f"table: no league for {slug}")
            continue
        ms = items(get(f"/v1/leagues/{lg['id']}/matches", {"status": "played"}) or {})
        if slug == "champions-league":  # league phase only
            lp = [m for m in ms if "league" in json.dumps(m.get("round") or m.get("stage") or "league").lower()]
            ms = lp or ms
        rows = build_table(ms)
        if rows:
            put(f"pitch/standings/{slug}.json", {"league": lg.get("name"), "league_id": lg["id"], "updated": now.isoformat() + "Z",
                                                  "note": "computed from played matches; point deductions not included", "table": rows})
            log.append(f"table {slug}: {len(rows)} teams, leader {rows[0]['team']} {rows[0]['pts']}")

put("pitch/index.json", idx[:400])
put("pitch/players/_have.json", sorted(have_photos))
log.append(f"photos new {new_photos}, total {len(have_photos)}")
bucket.upload_bytes(("\n".join([now.isoformat()] + log[-300:])).encode(), "pitch/_last.log", content_type="text/plain")
print("\n".join(log[-60:]))
