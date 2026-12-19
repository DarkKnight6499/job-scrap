import re, job_scout
UA = {"User-Agent": job_scout.BROWSER_UA, "Accept": "text/html,application/json,*/*"}
def get(u):
    try:
        b = job_scout.http(u, raw=True, timeout=30, headers=UA).decode("utf-8", "ignore")
        print("OK", u, len(b)); return b
    except Exception as e:
        print("ERR", u, repr(e)[:200]); return ""
page = get("https://recruiting.adp.com/srccar/public/RTI.home?c=1145507")
print("SCRIPTS", re.findall(r'<script[^>]+src="([^"]+)"', page)[:20])
print("URLS", sorted(set(re.findall(r'["\'](/srccar/[^"\']+)["\']', page)))[:40])
print("HEAD", re.sub(r"\s+", " ", page)[:3000])
for js in re.findall(r'<script[^>]+src="([^"]+)"', page)[:8]:
    u = js if js.startswith("http") else "https://recruiting.adp.com" + (js if js.startswith("/") else "/srccar/public/" + js)
    t = get(u)
    for m in sorted(set(re.findall(r'["\']([^"\']*(?:rest|search|requisition|jobs?)[^"\']*)["\']', t, re.I)))[:40]:
        if len(m) < 160: print("  JSURL", m)
