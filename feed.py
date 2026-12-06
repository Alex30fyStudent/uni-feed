"""University announcements feed.

Runs daily on GitHub Actions. Checks 8 university sites, remembers every
announcement it has seen (state/seen.json), and writes feed.json with the
announcements first seen in the last few days. Each announcement is added
exactly once, on the run where it first appears, so a briefing that reads
"first_seen since my last run" never repeats or misses an item.
"""

import hashlib
import html
import json
import re
import ssl
import sys
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import certifi
import feedparser
import requests
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

ATHENS = ZoneInfo("Europe/Athens")
ROOT = Path(__file__).parent
SEEN_FILE = ROOT / "state" / "seen.json"
FEED_FILE = ROOT / "feed.json"

LOOKBACK_DAYS = 14   # consider items the site dates within 14 days (or in the future)
FEED_DAYS = 3        # feed.json keeps items first seen in the last 3 days
SEEN_DAYS = 90       # remember announcements for 90 days
MAX_TEXT = 1200      # characters of text kept per item

S = requests.Session()
S.headers.update({
    "User-Agent": "Mozilla/5.0 (uni-feed; +https://github.com/Alex30fyStudent/uni-feed)",
    "Accept-Language": "el",
})


# ---------------------------------------------------------------- fetching

def _aia_bundle(host):
    """Build a CA bundle that also contains the intermediate certificates a
    server forgot to send, fetched from the certificate's own 'CA Issuers'
    address (what browsers do). Verification stays fully on."""
    pem = ssl.get_server_certificate((host, 443))  # read only, to find the issuer address
    cert = x509.load_pem_x509_certificate(pem.encode())
    extra = []
    for _ in range(3):
        try:
            aia = cert.extensions.get_extension_for_oid(ExtensionOID.AUTHORITY_INFORMATION_ACCESS).value
        except x509.ExtensionNotFound:
            break
        urls = [d.access_location.value for d in aia
                if d.access_method == AuthorityInformationAccessOID.CA_ISSUERS]
        if not urls:
            break
        data = requests.get(urls[0], timeout=30).content
        try:
            cert = x509.load_der_x509_certificate(data)
        except ValueError:
            cert = x509.load_pem_x509_certificate(data)
        extra.append(cert.public_bytes(Encoding.PEM).decode())
        if cert.issuer == cert.subject:
            break
    if not extra:
        return None
    f = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
    f.write(Path(certifi.where()).read_text() + "\n" + "\n".join(extra))
    f.close()
    return f.name


def get(url):
    try:
        r = S.get(url, timeout=45)
    except requests.exceptions.SSLError:
        bundle = _aia_bundle(urlparse(url).hostname)
        if not bundle:
            raise
        r = S.get(url, timeout=45, verify=bundle)
    r.raise_for_status()
    return r


# ---------------------------------------------------------------- parsing

def clean(s):
    s = re.sub(r"<br\s*/?>|</(p|li|h\d|div|tr)>", "\n", s or "", flags=re.I)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"[ \t\xa0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def rss(url, fallback_link=None):
    d = feedparser.parse(get(url).content)
    if d.bozo and not d.entries:
        raise ValueError(f"unreadable feed: {d.bozo_exception}")
    out = []
    for e in d.entries:
        link = e.get("link") or ""
        key = link or e.get("id") or e.get("title", "")
        t = e.get("published_parsed") or e.get("updated_parsed")
        date = datetime(*t[:6], tzinfo=timezone.utc) if t else None
        body = (e.get("content") or [{}])[0].get("value") or e.get("summary", "")
        cats = [c.get("term", "").strip() for c in e.get("tags", []) if c.get("term")]
        text = (f"[{', '.join(cats)}] " if cats else "") + clean(body)
        out.append(dict(key=key, date=date, title=clean(e.get("title", "")),
                        link=link or fallback_link or "", text=text))
    return out


def ece():
    base = "https://www.ece.ntua.gr"
    items = get(f"{base}/api/announcements?category=allAnnouncements&page=1&limit=40").json().get("items", [])
    out = []
    for it in items:
        if it.get("notPublished"):
            continue
        link = f"{base}/el/announcementDetails/{it['announcementId']}"
        out.append(dict(key=link, date=datetime.fromisoformat(it["createdAt"].replace("Z", "+00:00")),
                        title=it.get("title", "").strip(), link=link, text=None,
                        _detail=f"{base}/api/announcements/details/{it['announcementId']}"))
    return out


def ece_text(item):
    j = get(item["_detail"]).json()
    text = clean(j.get("text", ""))
    if j.get("files"):
        text += "\nΣυνημμένα: " + ", ".join(f.get("displayName", "") for f in j["files"])
    return text


def mech():
    page = get("https://www.mech.ntua.gr/el/anakoinoseis/").text
    out = []
    for chunk in page.split("<article ")[1:]:
        if "data-announcement-card" not in chunk:
            continue
        body = chunk.split("</article>")[0]
        t = re.search(r'<time datetime="([^"]+)"', body)
        a = re.search(r'<h2[^>]*>\s*<a href="([^"]+)"[^>]*>([\s\S]*?)</a>', body)
        if not t or not a:
            continue
        s = re.search(r'data-search="([^"]*)"', body)
        text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", html.unescape(s.group(1))) if s else ""
        link = "https://www.mech.ntua.gr" + a.group(1)
        out.append(dict(key=link, date=datetime.fromisoformat(t.group(1).replace("Z", "+00:00")),
                        title=clean(a.group(2)), link=link, text=clean(text)))
    return out


def naval():
    # The https certificate doesn't match the site's address; the plain http
    # feed works and needs no certificate check to be turned off.
    return rss("http://www.naval.ntua.gr/feed/")


SOURCES = [
    ("ΕΜΠ", lambda: rss("https://www.ntua.gr/el/news/announcements?format=feed&type=rss&limit=40")),
    ("Μεταλλειολόγων-Μεταλλουργών ΕΜΠ", lambda: rss("https://www.metal.ntua.gr/?feed=rss2")),
    ("Χημικών Μηχανικών ΕΜΠ", lambda: rss("https://www.chemeng.ntua.gr/feed/")),
    ("ΗΜΜΥ ΕΜΠ", ece),
    ("Μηχανολόγων ΕΜΠ", mech),
    ("Ναυπηγών ΕΜΠ", naval),
    ("ΕΚΠΑ", lambda: rss("https://www.uoa.gr/anakoinoseis_kai_ekdiloseis/anakoinoseis?type=9821",
                         fallback_link="https://www.uoa.gr/anakoinoseis_kai_ekdiloseis/anakoinoseis")),
    ("Πάντειο", lambda: rss("https://www.panteion.gr/feed/")),
]


# ---------------------------------------------------------------- main

def iso(dt):
    return dt.astimezone(ATHENS).isoformat(timespec="minutes") if dt else None


def main():
    now = datetime.now(timezone.utc)
    seen = json.loads(SEEN_FILE.read_text()) if SEEN_FILE.exists() else {}
    first_run = not seen
    old = json.loads(FEED_FILE.read_text()).get("items", []) if FEED_FILE.exists() else []
    lookback = now - timedelta(days=LOOKBACK_DAYS)
    baseline = now - timedelta(days=1)
    new_items, status = [], []

    for name, fetch in SOURCES:
        try:
            items = [i for i in fetch() if i["date"] is None or i["date"] >= lookback]
            added = 0
            for i in items:
                h = hashlib.sha1(f"{name}|{i['key']}".encode()).hexdigest()[:16]
                if h in seen:
                    continue
                seen[h] = iso(now)
                if first_run and not (i["date"] and i["date"] >= baseline):
                    continue  # first run: remember older items without reporting them
                if i.get("text") is None:
                    try:
                        i["text"] = ece_text(i)
                    except Exception:
                        i["text"] = ""
                new_items.append(dict(source=name, published=iso(i["date"]), title=i["title"],
                                      link=i["link"], text=i["text"][:MAX_TEXT], first_seen=iso(now)))
                added += 1
            status.append(dict(source=name, result="OK", checked=len(items), new=added))
        except Exception as e:
            traceback.print_exc()
            status.append(dict(source=name, result=f"ERROR: {type(e).__name__}: {str(e)[:200]}",
                               checked=0, new=0))

    keep_after = now - timedelta(days=FEED_DAYS)
    items = new_items + [i for i in old if datetime.fromisoformat(i["first_seen"]) >= keep_after]
    items.sort(key=lambda i: (i["first_seen"], i["source"]), reverse=True)

    forget_before = now - timedelta(days=SEEN_DAYS)
    seen = {k: v for k, v in seen.items() if datetime.fromisoformat(v) >= forget_before}

    SEEN_FILE.parent.mkdir(exist_ok=True)
    SEEN_FILE.write_text(json.dumps(seen, indent=0, sort_keys=True))
    FEED_FILE.write_text(json.dumps(dict(generated=iso(now), status=status, items=items),
                                    ensure_ascii=False, indent=1))
    for s in status:
        print(f"{s['source']}: {s['result']} (checked {s['checked']}, new {s['new']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
