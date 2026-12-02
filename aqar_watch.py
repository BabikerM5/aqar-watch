#!/usr/bin/env python3
"""Watch several Aqar searches and push a notification when a new listing appears.

Everything you need to edit lives in searches.txt (same folder as this file).
Run with --debug first to test without sending notifications.
"""
import json, os, random, re, sys, time
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

HERE = Path(__file__).resolve().parent
CONFIG_FILE = HERE / "searches.txt"
SEEN_FILE = HERE / "seen_listings.json"
DEBUG = "--debug" in sys.argv
ONCE = "--once" in sys.argv  # check one time and exit (used by the cloud scheduler)
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/124.0 Safari/537.36",
    "Accept-Language": "ar,en;q=0.8",
}


def read_config():
    """searches.txt format (lines starting with # are ignored):
        ntfy: your-secret-topic-name
        interval: 240
        East Riyadh 2 beds | https://sa.aqar.fm/...
        https://sa.aqar.fm/...            (name is optional)
    """
    if not CONFIG_FILE.exists():
        sys.exit(f"Missing {CONFIG_FILE.name}. Create it next to this script (see instructions).")
    cfg = {"ntfy": os.getenv("NTFY_TOPIC", ""), "interval": 240, "searches": []}
    for raw in CONFIG_FILE.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        low = line.lower()
        if low.startswith("ntfy:"):
            cfg["ntfy"] = line.split(":", 1)[1].strip()
        elif low.startswith("interval:"):
            cfg["interval"] = max(180, int(line.split(":", 1)[1].strip()))
        elif "http" in low:
            if "|" in line and not line.lower().startswith("http"):
                name, url = [p.strip() for p in line.split("|", 1)]
            else:
                name, url = "", line
            cfg["searches"].append((name or f"Search {len(cfg['searches']) + 1}", url))
    if not cfg["searches"]:
        sys.exit("No search links found in searches.txt")
    return cfg


try:
    from curl_cffi import requests as cffi  # makes requests look like real Chrome
except ImportError:
    cffi = None


class Blocked(Exception):
    def __init__(self, status):
        self.status = status


def fetch(client, url):
    if cffi is not None:
        r = cffi.get(url, impersonate="chrome", headers={"Accept-Language": "ar,en;q=0.8"},
                     timeout=30, allow_redirects=True)
        status, text = r.status_code, r.text
    else:
        r = client.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
        status, text = r.status_code, r.text
    if status >= 400:
        raise Blocked(status)
    return text


def extract_listings(html, base_url):
    """Return {listing_id: {"url", "title"}}. Listing links end in a long number."""
    soup = BeautifulSoup(html, "html.parser")
    found = {}
    for a in soup.find_all("a", href=True):
        url = urljoin(base_url, a["href"]).split("#")[0]
        m = re.search(r"(\d{6,})$", urlparse(url).path.rstrip("/"))
        if not m:
            continue
        title = " ".join(a.get_text(" ", strip=True).split())[:160]
        lid = m.group(1)
        if lid not in found or (title and not found[lid]["title"]):
            found[lid] = {"url": url, "title": title}
    return found


def notify(topic, search_name, listing):
    text = f"New listing ({search_name})\n{listing['title']}\n{listing['url']}".strip()
    if not topic:
        print("[no ntfy topic set]\n" + text)
        return
    httpx.post(
        f"https://ntfy.sh/{topic}",
        content=text.encode("utf-8"),
        headers={"Click": quote(unquote(listing["url"]), safe=":/?&=,"), "Priority": "high"},
        timeout=15,
    )


def load_state():
    if SEEN_FILE.exists():
        d = json.loads(SEEN_FILE.read_text())
        return set(d.get("ids", [])), set(d.get("seeded", []))
    return set(), set()


def save_state(ids, seeded):
    SEEN_FILE.write_text(json.dumps({"ids": sorted(ids), "seeded": sorted(seeded)}))


def run_round(client, cfg, ids, seeded):
    for name, url in cfg["searches"]:
        try:
            listings = extract_listings(fetch(client, url), url)
        except Blocked as e:
            print(f"[{name}] HTTP {e.status} - site is blocking this request; will retry later")
            continue
        except Exception as e:
            print(f"[{name}] error: {e}")
            continue
        if DEBUG:
            print(f"[{name}] found {len(listings)} listings")
            for lid, l in list(listings.items())[:8]:
                print("   ", lid, l["title"][:60])
        if not listings:
            print(f"[{name}] warning: 0 listings parsed")
            continue
        if url not in seeded:  # first time we see this search: remember, don't notify
            ids |= set(listings)
            seeded.add(url)
            print(f"[{name}] saved {len(listings)} existing listings (no alerts for these)")
        else:
            for lid in [i for i in listings if i not in ids]:
                print(f"[{name}] NEW {lid} {listings[lid]['url']}")
                if not DEBUG:
                    notify(cfg["ntfy"], name, listings[lid])
                ids.add(lid)
        if not DEBUG:
            save_state(ids, seeded)
        time.sleep(random.uniform(3, 8))  # pause between searches


def main():
    cfg = read_config()
    ids, seeded = load_state()
    print(f"Watching {len(cfg['searches'])} search(es) every ~{cfg['interval']}s. Close this window to stop.")
    with httpx.Client() as client:
        while True:
            run_round(client, cfg, ids, seeded)
            if DEBUG or ONCE:
                break
            time.sleep(cfg["interval"] + random.randint(0, 45))


if __name__ == "__main__":
    main()
