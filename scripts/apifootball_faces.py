"""Backup face source: API-Football (api-sports.io), free plan = 100 requests a day.
Each run reads the current squad of the big clubs (1 request per club) and saves every player's photo.
Optional: LOOKUP="Rodrygo,Ruben Dias" searches players by name (1 request per name).

Writes to B2:
  pitch/players/af_<id>.png      photo
  pitch/players/_af_names.json   {"af_<id>": {"name", "team", "photo"}}
  pitch/_af_last.log             what happened
BUCKET BUDGET: 1 Class B read per run.
"""
import os, io, json, time, datetime, requests
from b2sdk.v2 import InMemoryAccountInfo, B2Api

BASE = "https://v3.football.api-sports.io"
H = {"x-apisports-key": os.environ["APIFOOTBALL_KEY"]}
MAX_REQ = int(os.environ.get("AF_MAX_REQ", "60"))  # stay well under the 100/day free limit
CLUBS = {"Real Madrid": 541, "Barcelona": 529, "Atletico Madrid": 530, "Manchester City": 50, "Manchester United": 33,
         "Liverpool": 40, "Arsenal": 42, "Chelsea": 49, "Tottenham": 47, "Newcastle": 34, "Aston Villa": 66,
         "Bayern Munich": 157, "Borussia Dortmund": 165, "Bayer Leverkusen": 168, "Paris Saint Germain": 85,
         "Juventus": 496, "Inter": 505, "AC Milan": 489, "Napoli": 492, "Atalanta": 499, "Marseille": 81,
         "Benfica": 211, "FC Porto": 212, "Sporting CP": 228}
LOOKUP = [n.strip() for n in os.environ.get("LOOKUP", "").split(",") if n.strip()]

api = B2Api(InMemoryAccountInfo())
api.authorize_account("production", os.environ["B2_KEY_ID"], os.environ["B2_APP_KEY"])
bucket = api.get_bucket_by_name("shorts-futbolox")
log, used = [], 0

def put(key, obj):
    bucket.upload_bytes(json.dumps(obj, ensure_ascii=False, indent=1).encode(), key, content_type="application/json")

def read_json(key, default):
    try:
        buf = io.BytesIO(); bucket.download_file_by_name(key).save(buf); return json.loads(buf.getvalue())
    except Exception:
        return default

def get(path, params):
    global used
    if used >= MAX_REQ: return []
    used += 1
    r = requests.get(BASE + path, headers=H, params=params, timeout=30)
    time.sleep(7)  # free plan: 10 requests a minute
    if r.status_code != 200:
        log.append(f"{r.status_code} {path} {params}"); return []
    j = r.json()
    if j.get("errors"):
        log.append(f"error {path} {params} {j['errors']}"); return []
    return j.get("response") or []

names = read_json("pitch/players/_af_names.json", {})
new = 0

def save(pid, name, team, photo):
    global new
    key = f"af_{pid}"
    if key in names or not photo: return
    try:
        r = requests.get(photo, timeout=30)
        if r.status_code == 200 and r.content:
            bucket.upload_bytes(r.content, f"pitch/players/{key}.png", content_type="image/png")
            names[key] = {"name": name, "team": team, "photo": photo}; new += 1
    except Exception as e:
        log.append(f"photo error {key} {e}")

for name in LOOKUP:  # names asked for first
    for row in get("/players/profiles", {"search": name.split()[-1]}):
        p = row.get("player") or {}
        full = f"{p.get('firstname','')} {p.get('lastname','')} {p.get('name','')}".lower()
        if all(w.lower() in full for w in name.split()):
            save(p.get("id"), p.get("name"), "", p.get("photo"))
    log.append(f"lookup {name}: done")

for team, tid in CLUBS.items():
    for row in get("/players/squads", {"team": tid}):
        for p in row.get("players") or []:
            save(p.get("id"), p.get("name"), team, p.get("photo"))
    if used >= MAX_REQ: log.append("hit AF_MAX_REQ"); break

put("pitch/players/_af_names.json", names)
log.insert(0, f"{datetime.datetime.utcnow().isoformat()} requests={used} new_photos={new} total={len(names)}")
bucket.upload_bytes("\n".join(log).encode(), "pitch/_af_last.log", content_type="text/plain")
print("\n".join(log))
