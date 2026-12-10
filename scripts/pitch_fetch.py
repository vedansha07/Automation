"""Fetch finished matches from PitchAPI and store them in B2 under pitch/.
pitch/openapi.json            full API spec (so runs can see every endpoint)
pitch/index.json              list of stored matches (newest first)
pitch/<date>/day.json         all matches on that date
pitch/<date>/<id>/<part>.json match detail parts
pitch/_last.log               what happened on the last run
"""
import os, io, json, datetime, requests
from b2sdk.v2 import InMemoryAccountInfo, B2Api

BASE = "https://api.pitchapi.dev"
H = {"X-API-KEY": os.environ["PITCH_KEY"]}
BIG = ["champions league", "europa league", "conference league", "premier league",
       "laliga", "la liga", "serie a", "bundesliga", "ligue 1", "fa cup", "copa del rey",
       "carabao", "supercopa", "world cup", "nations league", "club world cup"]
PARTS = ["", "/shots", "/events", "/lineups", "/stats", "/advanced",
         "/advanced/network", "/network", "/passes", "/momentum", "/players", "/average-positions"]

api = B2Api(InMemoryAccountInfo())
api.authorize_account("production", os.environ["B2_KEY_ID"], os.environ["B2_APP_KEY"])
bucket = api.get_bucket_by_name("shorts-futbolox")
log = []

def put(key, obj):
    bucket.upload_bytes(json.dumps(obj, ensure_ascii=False, indent=1).encode(), key,
                        content_type="application/json")

def get(path):
    r = requests.get(BASE + path, headers=H, timeout=30)
    log.append(f"{r.status_code} {path}")
    if r.status_code != 200:
        return None
    return r.json()

def exists(key):
    try:
        bucket.get_file_info_by_name(key); return True
    except Exception:
        return False


photo_done = set()
def save_photos(obj):
    """Download every player photo (p_ ids) into pitch/players/<id>.webp once."""
    if isinstance(obj, list):
        for v in obj: save_photos(v)
        return
    if not isinstance(obj, dict):
        return
    pid, url = obj.get("id"), obj.get("image_url")
    if isinstance(pid, str) and pid.startswith("p_") and isinstance(url, str) and url and pid not in photo_done:
        photo_done.add(pid)
        key = f"pitch/players/{pid}.webp"
        if not exists(key):
            try:
                r = requests.get(url, timeout=30)
                if r.status_code == 200 and r.content:
                    bucket.upload_bytes(r.content, key, content_type=r.headers.get("content-type", "image/webp"))
                    log.append(f"photo {pid} {obj.get('name')}")
            except Exception as e:
                log.append(f"photo error {pid} {e}")
    for v in obj.values():
        if isinstance(v, (dict, list)): save_photos(v)

# spec once a day is enough, cheap anyway
try:
    spec = requests.get("https://pitchapi.dev/openapi.json", timeout=30)
    if spec.status_code == 200:
        bucket.upload_bytes(spec.content, "pitch/openapi.json", content_type="application/json")
except Exception as e:
    log.append(f"spec error {e}")

try:
    import io
    buf = io.BytesIO(); bucket.download_file_by_name("pitch/index.json").save(buf)
    idx = json.loads(buf.getvalue())
except Exception:
    idx = []
have = {m["id"] for m in idx}

today = datetime.datetime.utcnow().date()
for d in [today - datetime.timedelta(days=i) for i in range(3)]:
    ds = d.isoformat()
    day = get(f"/v1/date/{ds}")
    if not day:
        continue
    put(f"pitch/{ds}/day.json", day)
    data = day.get("data", day)
    matches = data.get("matches", data) if isinstance(data, dict) else data
    for m in matches or []:
        mid = m.get("id") or m.get("match_id")
        comp = json.dumps(m.get("league") or m.get("competition") or "").lower()
        if not mid or mid in have:
            continue
        if not any(b in comp for b in BIG):
            continue
        status = str(m.get("status", "")).lower()
        if status and not any(s in status for s in ("finish", "ft", "ended", "played", "complete")):
            continue
        got = []
        for p in PARTS:
            j = get(f"/v1/matches/{mid}{p}")
            if j is not None:
                save_photos(j)
                put(f"pitch/{ds}/{mid}/{(p.strip('/').replace('/', '_') or 'match')}.json", j)
                got.append(p or "match")
        if got:
            home = (m.get("home_team") or {}).get("name"); away = (m.get("away_team") or {}).get("name")
            idx.insert(0, {"id": mid, "date": ds, "home": home, "away": away,
                           "score": f"{m.get('score_home')}-{m.get('score_away')}",
                           "comp": comp.strip('"')[:60], "parts": got})
            have.add(mid)

for m in idx[:40]:
    for part in ("lineups", "shots"):
        try:
            buf = io.BytesIO(); bucket.download_file_by_name(f"pitch/{m['date']}/{m['id']}/{part}.json").save(buf)
            save_photos(json.loads(buf.getvalue()))
        except Exception:
            pass
put("pitch/index.json", idx[:400])
bucket.upload_bytes(("\n".join([datetime.datetime.utcnow().isoformat()] + log[-300:])).encode(),
                    "pitch/_last.log", content_type="text/plain")
print("\n".join(log[-60:]))
