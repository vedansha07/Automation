# Reads img/jobs.json from the B2 bucket: {"jobs":[{"name":"a.png","prompt":"..."}]}
# Makes each missing image with Cloudflare FLUX.1 schnell and uploads it to img/<name>.
import os, io, json, base64, time, requests
from b2sdk.v2 import B2Api, InMemoryAccountInfo
BUCKET = 'shorts-futbolox'
api = B2Api(InMemoryAccountInfo()); api.authorize_account('production', os.environ['B2_KEY_ID'], os.environ['B2_APP_KEY'])
b = api.get_bucket_by_name(BUCKET)
def read(key):
    buf = io.BytesIO()
    try: b.download_file_by_name(key).save(buf); return buf.getvalue()
    except Exception: return None
raw = read('img/jobs.json')
if not raw: print('no jobs'); raise SystemExit
jobs = json.loads(raw).get('jobs', [])
have = {f.file_name for f, _ in b.ls('img/')}
url = f"https://api.cloudflare.com/client/v4/accounts/{os.environ['CF_ACCOUNT_ID']}/ai/run/@cf/black-forest-labs/flux-1-schnell"
H = {'Authorization': 'Bearer ' + os.environ['CF_API_TOKEN']}
log = []
for j in jobs:
    key = 'img/' + j['name']
    if key in have: continue
    r = requests.post(url, headers=H, json={'prompt': j['prompt'], 'steps': 6}, timeout=120)
    if r.status_code != 200:
        log.append(f"{j['name']} FAIL {r.status_code} {r.text[:200]}"); print(log[-1])
        if r.status_code in (401, 403, 429): break
        continue
    img = base64.b64decode(r.json()['result']['image'])
    b.upload_bytes(img, key); log.append(f"{j['name']} ok {len(img)}"); print(log[-1]); time.sleep(1)
b.upload_bytes(('\n'.join(log) or 'nothing new').encode(), 'img/_last.log')
