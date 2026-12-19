"""Weekly job: build the FUTBOLOX face library from PitchAPI squads.
For the big clubs it reads lineups from this season and last season (free plan), finds every player who appeared,
downloads his profile photo once, and keeps a name -> id map so the video runs can find any player by name.

Writes to B2 (uploads are free):
  pitch/players/<id>.webp        player photo (same place the daily job uses)
  pitch/players/_have.json       ids with a stored photo (shared with the daily job)
  pitch/players/_names.json      {player_id: {"name", "team", "season"}}
  pitch/players/_squads_state.json   which matches were already read, so the next run continues where this one stopped
  pitch/players/_seasons.json    seasons each league offers (to see how far back the data goes)
  pitch/_squads_last.log         what happened

Older seasons (retired players): set the repo variable/secret PITCH_OLD_SEASONS, e.g. "2013/2014,2016/2017".
On the free plan PitchAPI answers 403 PLAN_UPGRADE_REQUIRED for those; on Pro or Data they are served.

BUCKET BUDGET: 4 Class B reads per run. Never add per-file exists() checks.
"""
import os, io, json, time, datetime, requests
from b2sdk.v2 import InMemoryAccountInfo, B2Api

BASE = "https://api.pitchapi.dev"
H = {"X-API-KEY": os.environ["PITCH_KEY"]}
LEAGUES = ["premier league", "laliga", "la liga", "serie a", "bundesliga", "ligue 1", "champions league"]
CLUBS = ["Real Madrid", "Barcelona", "Atlético", "Manchester City", "Manchester United", "Liverpool", "Arsenal",
         "Chelsea", "Tottenham", "Newcastle", "Aston Villa", "Bayern", "Dortmund", "Leverkusen", "Paris Saint-Germain",
         "Juventus", "Inter", "Milan", "Napoli", "Atalanta", "Marseille", "Benfica", "Porto", "Sporting"]
MATCHES_PER_CLUB = int(os.environ.get("MATCHES_PER_CLUB", "10"))  # lineups read per club per season
MAX_CALLS = int(os.environ.get("MAX_CALLS", "1500"))              # API calls per run, the rest waits for next week
OLD = [s.strip() for s in os.environ.get("PITCH_OLD_SEASONS", "").split(",") if s.strip()]

api = B2Api(InMemoryAccountInfo())
api.authorize_account("production", os.environ["B2_KEY_ID"], os.environ["B2_APP_KEY"])
bucket = api.get_bucket_by_name("shorts-futbolox")
log, calls = [], 0

def put(key, obj):
    bucket.upload_bytes(json.dumps(obj, ensure_ascii=False, indent=1).encode(), key, content_type="application/json")

def read_json(key, default):  # 1 Class B read
    try:
        buf = io.BytesIO(); bucket.download_file_by_name(key).save(buf); return json.loads(buf.getvalue())
    except Exception:
        return default

def get(path, params=None):
    global calls
    if calls >= MAX_CALLS: return None
    calls += 1
    for attempt in range(3):
        r = requests.get(BASE + path, headers=H, params=params, timeout=30)
        if r.status_code == 429: time.sleep(20 * (attempt + 1)); continue
        if r.status_code != 200: log.append(f"{r.status_code} {path} {params or ''} {r.text[:120]}"); return None
        time.sleep(0.25)
        return r.json()
    log.append(f"429 x3 {path}"); return None

def data(j): return j.get("data", j) if isinstance(j, dict) else j
def lst(j, *keys):
    d = data(j)
    if isinstance(d, dict):
        for k in keys:
            if isinstance(d.get(k), list): return d[k]
    return d if isinstance(d, list) else []

have = set(read_json("pitch/players/_have.json", []))
names = read_json("pitch/players/_names.json", {})
state = read_json("pitch/players/_squads_state.json", {"done": []})
done = set(state["done"])
seasons_seen, new_photos, new_names = {}, 0, 0

def club_of(team):
    return next((c for c in CLUBS if c.lower() in (team or "").lower()), None)

def add_player(pid, name, team, season):
    global new_photos, new_names
    if not pid: return
    if pid not in names: names[pid] = {"name": name, "team": team, "season": season}; new_names += 1
    if pid in have: return
    prof = get(f"/v1/players/{pid}")
    url = (data(prof) or {}).get("image_url") if prof else None
    if url:
        try:
            r = requests.get(url, timeout=30)
            if r.status_code == 200 and r.content:
                bucket.upload_bytes(r.content, f"pitch/players/{pid}.webp", content_type=r.headers.get("content-type", "image/webp"))
                have.add(pid); new_photos += 1
        except Exception as e:
            log.append(f"photo error {pid} {e}")

leagues = [l for l in lst(get("/v1/leagues"), "leagues", "items")
           if any(k in (l.get("name") or "").lower() for k in LEAGUES) and "women" not in (l.get("name") or "").lower()]
for lg in leagues:
    det = data(get(f"/v1/leagues/{lg['id']}")) or {}
    avail = det.get("seasons") or []
    seasons_seen[lg["name"]] = avail
    wanted = avail[:2] + [s for s in OLD if s in avail]  # newest two (free plan) + any old seasons asked for
    for season in wanted:
        ms = lst(get(f"/v1/leagues/{lg['id']}/matches", {"season": season, "status": "played"}), "matches", "items")
        per_club = {}
        for m in ms:
            nm = lambda t: t.get("name") if isinstance(t, dict) else t
            mid = m.get("id"); home = str(nm(m.get("home_team") or m.get("home"))); away = str(nm(m.get("away_team") or m.get("away")))
            clubs = [c for c in (club_of(home), club_of(away)) if c]
            if not clubs or mid in done: continue
            if all(per_club.get(c, 0) >= MATCHES_PER_CLUB for c in clubs): continue
            lu = get(f"/v1/matches/{mid}/lineups")
            if lu is None:
                if calls >= MAX_CALLS: break
                continue
            d = data(lu)
            for side in ("home", "away"):
                team = ((d.get(f"{side}_team") or {}).get("name")) or (home if side == "home" else away)
                if not club_of(team): continue
                for grp in ("starters", "substitutes"):
                    for p in (d.get(side) or {}).get(grp) or []:
                        add_player(p.get("player_id"), p.get("name"), team, season)
            for c in clubs: per_club[c] = per_club.get(c, 0) + 1
            done.add(mid)
            if calls >= MAX_CALLS: break
        log.append(f"{lg['name']} {season}: {len(per_club)} clubs, calls so far {calls}")
        if calls >= MAX_CALLS: break
    if calls >= MAX_CALLS: log.append("hit MAX_CALLS, next run continues"); break

put("pitch/players/_have.json", sorted(have))
put("pitch/players/_names.json", names)
put("pitch/players/_squads_state.json", {"done": sorted(done), "updated": datetime.datetime.utcnow().isoformat()})
put("pitch/players/_seasons.json", seasons_seen)
log.insert(0, f"{datetime.datetime.utcnow().isoformat()} calls={calls} new_photos={new_photos} new_names={new_names} total_photos={len(have)} total_names={len(names)}")
bucket.upload_bytes("\n".join(log).encode(), "pitch/_squads_last.log", content_type="text/plain")
print(log[0])
