"""Latest videos from our two YouTube channels, for the website home page.

Runs on GitHub Actions (see .github/workflows/videos-data.yml) and writes videos.json.
Source: YouTube's public RSS feeds. Only the Python standard library is used.
Usage:  python youtube_data.py <out_folder>
"""
import json, os, sys, time, urllib.request
import xml.etree.ElementTree as ET

CHANNELS = [("hi", "UCmpX7piyauNNcqG2VwGPagw"), ("pa", "UCUeURMROElIJBfkDOqvfcpg")]
FEED = "https://www.youtube.com/feeds/videos.xml?channel_id={}"
NS = {"a": "http://www.w3.org/2005/Atom", "yt": "http://www.youtube.com/xml/schemas/2015"}
KEEP = 8


def get(url, tries=3):
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as r:
                return r.read()
        except Exception:
            time.sleep(3 + 3 * i)
    return None


def main(out):
    path = os.path.join(out, "videos.json")
    old = {}
    if os.path.exists(path):
        try:
            old = {c["ch"]: c for c in json.load(open(path, encoding="utf-8"))["channels"]}
        except Exception:
            old = {}
    chans = []
    for ch, cid in CHANNELS:
        raw = get(FEED.format(cid))
        vids = []
        if raw:
            root = ET.fromstring(raw)
            for e in root.findall("a:entry", NS)[:KEEP]:
                vid = e.findtext("yt:videoId", "", NS)
                link = e.find("a:link", NS)
                href = link.get("href", "") if link is not None else ""
                vids.append({"id": vid, "title": e.findtext("a:title", "", NS).strip(),
                             "date": e.findtext("a:published", "", NS)[:10], "short": "/shorts/" in href})
        if vids:
            chans.append({"ch": ch, "channel": cid, "videos": vids})
        elif ch in old:
            chans.append(old[ch])          # feed failed: keep yesterday's list
    os.makedirs(out, exist_ok=True)
    json.dump({"updated": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime()), "channels": chans},
              open(path, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    print("videos:", [(c["ch"], len(c["videos"])) for c in chans])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else ".")
