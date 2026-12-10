"""Most-viewed football Shorts of the last 36 hours -> B2 trend/shorts.json and trend/shorts.md.
About 400 YouTube API quota units per run (6 runs a day = about 2,400 of the free 10,000)."""
import os, json, datetime, re, requests
from b2sdk.v2 import InMemoryAccountInfo, B2Api

KEY = os.environ["YT_KEY"]
API = "https://www.googleapis.com/youtube/v3"
QUERIES = ["football #shorts", "champions league #shorts", "premier league #shorts", "football meme"]
since = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(hours=36)).strftime("%Y-%m-%dT%H:%M:%SZ")

ids, seen_q = [], {}
for q in QUERIES:
    r = requests.get(f"{API}/search", params={"key": KEY, "part": "snippet", "q": q, "type": "video",
        "videoDuration": "short", "order": "viewCount", "publishedAfter": since, "maxResults": 25,
        "relevanceLanguage": "en"}, timeout=30)
    if r.status_code != 200:
        print("search", q, r.status_code, r.text[:200]); continue
    for it in r.json().get("items", []):
        vid = it["id"]["videoId"]
        if vid not in seen_q:
            seen_q[vid] = q; ids.append(vid)

rows = []
for i in range(0, len(ids), 50):
    r = requests.get(f"{API}/videos", params={"key": KEY, "part": "snippet,statistics,contentDetails",
        "id": ",".join(ids[i:i+50])}, timeout=30)
    if r.status_code != 200:
        print("videos", r.status_code, r.text[:200]); continue
    for v in r.json().get("items", []):
        s, st = v["snippet"], v.get("statistics", {})
        dur = v["contentDetails"].get("duration", "")
        m = re.match(r"PT(?:(\d+)M)?(?:(\d+)S)?", dur); secs = (int(m.group(1) or 0) * 60 + int(m.group(2) or 0)) if m else 0
        pub = datetime.datetime.fromisoformat(s["publishedAt"].replace("Z", "+00:00"))
        hours = max(1.0, (datetime.datetime.now(datetime.timezone.utc) - pub).total_seconds() / 3600)
        views = int(st.get("viewCount", 0))
        rows.append({"id": v["id"], "title": s["title"], "channel": s["channelTitle"], "published": s["publishedAt"],
                     "secs": secs, "views": views, "likes": int(st.get("likeCount", 0)),
                     "comments": int(st.get("commentCount", 0)), "views_per_hour": round(views / hours),
                     "query": seen_q.get(v["id"]), "tags": s.get("tags", [])[:8]})

rows.sort(key=lambda x: -x["views_per_hour"])
now = datetime.datetime.now(datetime.timezone.utc).isoformat()[:16]
md = [f"# Trending football Shorts, last 36 h (scanned {now} UTC). Sorted by views per hour.",
      "Use for TOPICS and ANGLES only. Never copy a video, script or title."]
for x in rows[:40]:
    md.append(f"- {x['views_per_hour']:,}/h | {x['views']:,} views | {x['secs']}s | {x['title']} | {x['channel']} | https://youtube.com/shorts/{x['id']}")

api = B2Api(InMemoryAccountInfo())
api.authorize_account("production", os.environ["B2_KEY_ID"], os.environ["B2_APP_KEY"])
b = api.get_bucket_by_name("shorts-futbolox")
b.upload_bytes(json.dumps({"scanned": now, "videos": rows}, ensure_ascii=False, indent=1).encode(), "trend/shorts.json", content_type="application/json")
b.upload_bytes("\n".join(md).encode(), "trend/shorts.md", content_type="text/markdown")
print("\n".join(md[:25]))
