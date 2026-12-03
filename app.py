import ipaddress                      # tells public and private IP addresses apart
import socket                         # looks up the IP behind a domain name
from urllib.parse import urljoin, urlparse   # tools for working with URLs

import requests                       # downloads pages
from flask import Flask, request, render_template
from bs4 import BeautifulSoup        # searches through HTML
import io                              # treats downloaded bytes like a file
import re                              # text pattern search
from PIL import Image, IptcImagePlugin # opens images and reads IPTC

import base64                        # turns image bytes into text for sending
import os                            # reads environment variables
from dotenv import load_dotenv       # loads the .env file

from concurrent.futures import ThreadPoolExecutor   # runs several tasks at once

import threading                     # lets parallel tasks share a counter safely
from datetime import date            # today's date, for the daily cap
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address   # identifies visitors by IP

from requests.adapters import HTTPAdapter
from urllib3.connection import HTTPConnection, HTTPSConnection
from urllib3.connectionpool import HTTPConnectionPool, HTTPSConnectionPool

import csv                             # writes spreadsheet-friendly files
import uuid                            # makes random, hard-to-guess report IDs
from flask import Response, abort        # send a file, or a "not found" error
from html import unescape              # turns &amp; back into &

import json                            # saves results as text
import sqlite3                         # the small database file
import time                            # pauses between pages
from flask import jsonify              # sends progress to the browser
from flask import redirect, url_for     # send the browser to another page
from urllib.robotparser import RobotFileParser   # reads a site's robots.txt rules
app = Flask(__name__)
limiter = Limiter(get_remote_address, app=app)   # counts are kept in memory

MAX_BYTES = 5 * 1024 * 1024           # refuse pages bigger than 5 MB
# tell websites who is asking; some block the default "python-requests" name
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ImageRiskChecker/0.1)"}

load_dotenv() # read .env
API_KEY = os.getenv("GOOGLE_API_KEY")
VISION_LIMIT = 30

WORKERS = 6    # images handled at the same time (higher is harder on the scanned site)
MAX_PAGES = 20            # pages read from the sitemap (web page scan)
MAX_SITEMAPS = 10         # sitemap files opened
MAX_SITE_IMAGES = 100     # images checked (web page scan)

DAILY_VISION_CAP = 100                         # Google searches per day, all visitors
usage = {"day": date.today(), "count": 0}      # resets if the app restarts
usage_lock = threading.Lock()

def take_vision_unit():
    """Reserve one Google search. False once today's cap is reached."""
    with usage_lock:                           # one thread at a time
        if usage["day"] != date.today():       # new day: start again
            usage.update(day=date.today(), count=0)
        if usage["count"] >= DAILY_VISION_CAP:
            return False
        usage["count"] += 1
        return True

MIN_SIDE = 200    # smaller images are treated as logos/icons
STOCK_SITES = ("shutterstock.com", "gettyimages.com", "istockphoto.com", "alamy.com","dreamstime.com", "depositphotos.com", "stock.adobe.com", "123rf.com", "magnific.com", "freepik.com", "envato.com", "canstockphoto.com", "fotolia.com", "bigstockphoto.com", "photodune.net", "crestock.com", "clipart.com", "123rf.com", "vectorstock.com")
APPROVED = ("sh.ev.art",)   # photographers we have permission from (lowercase)
ORDER = {"HIGH": 0, "CHECK": 1, "NOT CHECKED": 2, "NO SIGNAL": 3, "CLEARED":4, "SKIPPED": 5}

def is_public_url(url):
    """Return True only for http(s) addresses on the public internet."""
    parts = urlparse(url)             # split into scheme, hostname etc.
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    try:
        results = socket.getaddrinfo(parts.hostname, None)   # all IPs of the domain
    except (socket.gaierror, UnicodeError):                  # domain not found or invalid
        return False
    # every IP must be public (item[4][0] is the IP; "%..." is an IPv6 suffix)
    return all(ipaddress.ip_address(item[4][0].split("%")[0]).is_global
            for item in results)

def check_peer(sock):
    """Close the connection if it reached a non-public IP."""
    ip = sock.getpeername()[0].split("%")[0]        # the IP we really connected to
    if not ipaddress.ip_address(ip).is_global:
        sock.close()
        raise ValueError("That address is not allowed")
    return sock

# versions of urllib3's connections that run the check right after connecting
class SafeHTTP(HTTPConnection):
    def _new_conn(self):
        return check_peer(super()._new_conn())

class SafeHTTPS(HTTPSConnection):
    def _new_conn(self):
        return check_peer(super()._new_conn())

class SafeHTTPPool(HTTPConnectionPool):
    ConnectionCls = SafeHTTP

class SafeHTTPSPool(HTTPSConnectionPool):
    ConnectionCls = SafeHTTPS

class SafeAdapter(HTTPAdapter):
    """Makes requests use the safe connections above."""
    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, **kwargs)
        self.poolmanager.pool_classes_by_scheme = {"http": SafeHTTPPool,
                                                "https": SafeHTTPSPool}

web = requests.Session()
web.trust_env = False                    # ignore system proxies, which would skip the check
web.mount("http://", SafeAdapter())
web.mount("https://", SafeAdapter())

def fetch(url):
    """Download a page, checking the address at every redirect."""
    for _ in range(5):                # allow at most 5 requests in a redirect chain
        if not is_public_url(url):
            raise ValueError("That address is not allowed")
                # send our headers with every request
        with web.get(url, headers=HEADERS, timeout=(10,30),stream=True, allow_redirects=False) as response:
            if response.is_redirect:  # check the new address on the next loop
                url = urljoin(url, response.headers["Location"])
                continue
            response.raise_for_status()               # error on 404, 500 etc.
            data = bytearray()
            for chunk in response.iter_content(65536):    # read in 64 KB pieces
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise ValueError("Page is too large")
            return bytes(data), url
    raise ValueError("Too many redirects")

def find_images(html, base_url):
    """Return the unique image addresses found in the page."""
    soup = BeautifulSoup(html, "html.parser")
    images = []
    for tag in soup.find_all("img"):
        # lazy-loaded images keep the real address in data-src
        src = tag.get("data-src") or tag.get("src")
        if not src:
            continue
        full = urljoin(base_url, src.strip())      # turn /img/a.jpg into a full URL
        # keep web addresses only, and skip duplicates
        if full.startswith(("http://", "https://")) and full not in images:
            images.append(full)
    return images

def host_of(url):
    """Domain name without "www."."""
    return (urlparse(url).hostname or "").removeprefix("www.")

def sitemap_pages(site_url):
    """Return page addresses listed in the site's sitemap."""
    queue = []
    try:                                  # robots.txt often names the sitemap
        robots = fetch(urljoin(site_url, "/robots.txt"))[0].decode("utf-8", "ignore")
        queue = re.findall(r"(?im)^sitemap:\s*(\S+)", robots)
    except (ValueError, requests.RequestException):
        pass
    # otherwise try the usual locations
    queue = queue or [urljoin(site_url, path) for path in
                    ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")]
    pages, seen = [], set()
    while queue and len(seen) < MAX_SITEMAPS and len(pages) < MAX_PAGES:
        url = queue.pop(0)
        if url in seen:
            continue
        seen.add(url)
        try:
            text = fetch(url)[0].decode("utf-8", "ignore")
        except (ValueError, requests.RequestException):
            continue
        links = [unescape(x.replace("<![CDATA[", "").replace("]]>", "").strip())
                for x in re.findall(r"<loc>(.*?)</loc>", text, re.S)]
        if "<sitemapindex" in text:       # a list of more sitemaps
            queue.extend(links)
        else:                             # a list of pages on the same site
            for link in links:
                if host_of(link) == host_of(site_url) and link not in pages:
                    pages.append(link)
    return pages[:MAX_PAGES]

def collect_site_images(site_url):
    """Return (pages read, {image address: first page it was found on})."""
    pages = sitemap_pages(site_url)
    if not pages:
        raise ValueError("No readable sitemap found")
    found, read = {}, 0
    for page in pages:
        try:
            body, final_url = fetch(page)
        except (ValueError, requests.RequestException):
            continue                      # skip pages that fail
        read += 1
        for image in find_images(body, final_url):
            found.setdefault(image, page) # each address only once
        if len(found) >= MAX_SITE_IMAGES:
            break
    return read, found

def read_metadata(data):
    """Return any author/copyright fields stored inside an image."""
    found = {}
    image = Image.open(io.BytesIO(data))

    # EXIF (mostly from cameras): 0x8298 is Copyright, 0x013B is Artist
    exif = image.getexif()
    for tag, label in ((0x8298, "Copyright"), (0x013B, "Author")):
        value = str(exif.get(tag, "")).strip()
        if value:
            found[label] = value

    # IPTC (used by photographers and agencies)
    iptc = IptcImagePlugin.getiptcinfo(image) or {}
    for key, label in (((2, 116), "Copyright"), ((2, 80), "Author"), ((2, 110), "Credit")):
        value = iptc.get(key)
        if isinstance(value, list):        # a field can appear more than once
            value = value[0]
        if value and value.strip():
            found.setdefault(label, value.decode("utf-8", "replace").strip())

    # XMP (a block of XML text inside the file)
    text = data.decode("utf-8", "ignore")
    for field, label in (("rights", "Copyright"), ("creator", "Author")):
        match = re.search(rf"<dc:{field}>.*?<rdf:li[^>]*>([^<]+)</rdf:li>", text, re.S)
        if match:
            found.setdefault(label, match.group(1).strip())
    return found

def find_online(data, own_url):
    """Ask Google Vision which pages on OTHER sites show this image."""
    body = {"requests": [{
        "image": {"content": base64.b64encode(data).decode()},
        "features": [{"type": "WEB_DETECTION", "maxResults": 10}],
    }]}
    response = requests.post("https://vision.googleapis.com/v1/images:annotate",
                            headers={"X-goog-api-key": API_KEY},   # keeps key out of URLs
                            json=body, timeout=20)
    response.raise_for_status()
    result = response.json()["responses"][0]
    if "error" in result:                      # Google can report errors per image
        raise ValueError(result["error"].get("message", "Vision error"))
    pages = result.get("webDetection", {}).get("pagesWithMatchingImages", [])
    own = urlparse(own_url).hostname.removeprefix("www.")
    matches = []
    for page in pages:
        host = (urlparse(page["url"]).hostname or "").removeprefix("www.")
        if host == own or not page["url"].startswith(("http://", "https://")):
            continue  
                # skip video and music platforms, where matches are hard to verify
        if host.endswith(("youtube.com", "dailymotion.com", "spotify.com")):
            continue                                # skip our own site and odd links
        full = page.get("fullMatchingImages", [])     # same whole image
        partial = page.get("partialMatchingImages", [])   # cropped or edited
        found = full or partial
        if not found:                                 # no image to prove the match
            continue
        matches.append({"url": page["url"], "image": found[0]["url"],
                        "kind": "Full" if full else "Partial"})
    return sorted(matches, key=lambda m: m["kind"])   # "Full" comes first

def is_stock(url):
    """True if the address belongs to a known stock photo site."""
    host = urlparse(url).hostname or ""
    return any(host == site or host.endswith("." + site) for site in STOCK_SITES)

def load_image(url):
    """Download one image and read its size and metadata. data is None if unusable."""
    row = {"url": url, "meta": {}, "matches": [], "risk": "NOT CHECKED", "note": ""}
    try:
        data, _ = fetch(url)
        width, height = Image.open(io.BytesIO(data)).size
        if min(width, height) < MIN_SIDE:          # icon or logo
            row.update(risk="SKIPPED", note=f"Small image ({width}x{height})")
            return row, None
        row["meta"] = read_metadata(data)
    except Exception:                              # broken image or SVG
        row["note"] = "Could not read"
        return row, None
    return row, data

def judge(row, data, page_url, use_vision):
    """Optionally search the web, then give the image a risk level."""
    if data is None:                               # already skipped or unreadable
        return row
    searched_ok = False
    if use_vision and API_KEY and take_vision_unit():
        try:
            row["matches"] = find_online(data, page_url)
            searched_ok = True
            row["note"] = f"Found on {len(row['matches'])} pages on other sites"
        except (requests.RequestException, ValueError) as error:
            row["note"] = f"Web search failed: {error}"
    elif not API_KEY:
        row["note"] = "Web search skipped: no API key"
    elif not use_vision:
        row["note"] = "Web search skipped: per-scan limit"
    else:
        row["note"] = "Web search skipped: daily cap reached"

    if any(is_stock(m["url"]) for m in row["matches"]):
        row["risk"] = "HIGH"
    elif any(name in value.lower() for value in row["meta"].values() for name in APPROVED):  # metadata names an approved photographer
        row["risk"] = "CLEARED"
    elif row["meta"] or row["matches"]:
        row["risk"] = "CHECK"
    elif searched_ok:
        row["risk"] = "NO SIGNAL"
    return row

def scan_images(urls, page_url):
    """Check images in parallel and sort them by risk."""
    with ThreadPoolExecutor(WORKERS) as pool:
        loaded = list(pool.map(load_image, urls))      # 1) download all
        flags, used = [], 0
        for _, data in loaded:                         # 2) pick the first real photos
            use = data is not None and used < VISION_LIMIT
            flags.append(use)
            used += use
        rows = list(pool.map(                          # 3) search and rate
            lambda item, use: judge(*item, page_url, use), loaded, flags))
    return sorted(rows, key=lambda r: ORDER[r["risk"]])

REPORTS = {}    # recent scan results, kept in memory (lost on restart)

def scan_with_history(urls, page_url):
    """Reuse saved results, and only check images not finished before."""
    parts = urlparse(page_url)
    site = f"{parts.scheme}://{parts.netloc}"        # same key as the site scan
    db = sqlite3.connect("scans.db")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS images "
                "(site TEXT, key TEXT, result TEXT, finished INTEGER, PRIMARY KEY (site, key))")
        saved = dict(db.execute(
            "SELECT key, result FROM images WHERE site = ? AND finished = 1", (site,)))
        old, new = [], {}
        for url in urls:
            key = original_name(url)                 # resized copies count once
            if key in saved:
                row = json.loads(saved.pop(key))     # pop: list each image only once
                row.update(url=url, found_on=page_url)
                row["note"] += " (saved result)"
                old.append(row)
                new.pop(key, None)
            elif not any(original_name(r["url"]) == key for r in old):
                new.setdefault(key, url)

        rows = scan_images(list(new.values()), page_url)   # check only the new ones
        for row in rows:
            row["found_on"] = page_url
            finished = row["risk"] == "SKIPPED" or row["note"].startswith("Found on")
            db.execute("INSERT OR REPLACE INTO images VALUES (?, ?, ?, ?)",
                    (site, original_name(row["url"]), json.dumps(row), finished))
        db.commit()
    finally:
        db.close()
    return sorted(old + rows, key=lambda r: ORDER[r["risk"]])

def save_report(page_url, rows):
    """Remember a scan so it can be downloaded, and return its ID."""
    report_id = uuid.uuid4().hex
    REPORTS[report_id] = {"page": page_url, "date": date.today(), "rows": rows}
    if len(REPORTS) > 20:                      # keep only the 20 newest
        REPORTS.pop(next(iter(REPORTS)))
    return report_id

def safe_cell(value):
    """Stop spreadsheet programs from running text from a website as a formula."""
    text = str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text

@app.route("/report/<report_id>.csv")
def csv_report(report_id):
    report = REPORTS.get(report_id)
    if not report:
        abort(404)                             # unknown or expired report
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Scanned page", "Date", "Risk", "Image", "Note", "Ownership info", "Matches"])
    for row in report["rows"]:
        meta = "; ".join(f"{k}: {v}" for k, v in row["meta"].items())
        matches = " | ".join(m["url"] for m in row["matches"])
        writer.writerow([safe_cell(v) for v in (report["page"], report["date"], row["risk"],
                        row["url"], row["note"], meta, matches)])
    # the first character (BOM) makes Excel show Greek text correctly
    return Response("\ufeff" + out.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=image-report.csv"})

@app.route("/report/<report_id>")
def print_report(report_id):
    """A clean page made for printing or saving as PDF."""
    report = REPORTS.get(report_id)
    if not report:
        abort(404)                      # unknown or expired report
    return render_template("report.html", report=report)

@app.route("/", methods=["GET", "POST"])
@limiter.limit("5 per minute; 30 per day", methods=["POST"])
def index():
    """Home page and single-page scan. Whole-site scans use /site-scan."""
    message, images, report_id = "", [], None
    if request.method == "POST":
        try:
            body, url = fetch(request.form.get("url", ""))      # download the page
            all_images = find_images(body, url)
            images = scan_with_history(all_images[:30], url)    # reuse saved results
            message = f"Found {len(all_images)} images, showing {len(images)}"
            report_id = save_report(url, images)                # for CSV and PDF
        except (ValueError, requests.RequestException) as error:
            message = f"Could not fetch: {error}"
    return render_template("index.html", message=message, images=images,
                        report_id=report_id)

@app.errorhandler(429)               # 429 means "too many requests"
def too_many(error):
    return render_template("index.html", images=[],
                        message="Too many scans. Please try again later."), 429
# ---------- whole-site scan running in the background ----------
JOB = {"id": None, "state": "idle", "text": "", "done": 0, "total": 0, "report_id": None}
job_lock = threading.Lock()

def original_name(url):
    """WordPress copies such as photo-300x200.jpg count as one image."""
    return re.sub(r"-\d+x\d+(?=\.\w+$)", "", url)

def crawl_pages(site, limit=300):
    """No sitemap: find pages by following links, starting at the home page."""
    rules = RobotFileParser()
    try:
        rules.parse(fetch(site + "/robots.txt")[0].decode("utf-8", "ignore").splitlines())
    except (ValueError, requests.RequestException):
        rules.parse([])                              # no robots.txt: no restrictions
    home = urlparse(site)
    queue, seen, pages = [site + "/"], {site + "/"}, []
    while queue and len(pages) < limit:
        url = queue.pop(0)
        try:
            body, final_url = fetch(url)
        except (ValueError, requests.RequestException):
            continue
        if host_of(final_url) != host_of(site):      # redirected to another site
            continue
        pages.append(url)
        JOB.update(text=f"No sitemap: following links, {len(pages)} pages found", total=0)
        for a in BeautifulSoup(body, "html.parser").find_all("a", href=True):
            parts = urlparse(urljoin(final_url, a["href"].strip()))
            if parts.scheme not in ("http", "https") or host_of(parts.geturl()) != host_of(site):
                continue                             # external, mailto:, tel: etc.
            # drop ?query and #section so a page is visited only once
            link = parts._replace(scheme=home.scheme, netloc=home.netloc,
                                query="", fragment="").geturl()
            if re.search(r"\.(jpe?g|png|gif|webp|svg|pdf|zip|docx?|mp4|mp3)$", link, re.I):
                continue                             # files, not pages
            if link not in seen and rules.can_fetch("ImageRiskChecker", link):
                seen.add(link)
                queue.append(link)
        time.sleep(0.5)                              # be gentle on the site
    return pages

def run_site_scan(site):
    """Read all pages, check all images, save progress in scans.db."""
    db = None
    try:
        pages = sitemap_pages(site) or crawl_pages(site) #fall back to crawling if no sitemap
        if not pages:
            raise ValueError("Could not read any pages")
        images = {}
        for number, page in enumerate(pages, 1):          # part 1: read pages
            JOB.update(text="Reading pages", done=number, total=len(pages))
            try:
                body, final_url = fetch(page)
                for url in find_images(body, final_url):
                    images.setdefault(original_name(url), (url, page))
            except Exception:                              # skip a bad page
                pass
            time.sleep(0.5)                                # be gentle on the site

        db = sqlite3.connect("scans.db")
        db.execute("CREATE TABLE IF NOT EXISTS images "
                   "(site TEXT, key TEXT, result TEXT, finished INTEGER, PRIMARY KEY (site, key))")
        saved = {key: (json.loads(result), finished) for key, result, finished in
                 db.execute("SELECT key, result, finished FROM images WHERE site = ?", (site,))}
        todo = [item for item in images.items() if not saved.get(item[0], (None, 0))[1]]
        JOB.update(text="Checking images", done=0, total=len(todo))

        def check(item):
            key, (url, page) = item
            row, data = load_image(url)
            row = judge(row, data, site, True)
            row["found_on"] = page
            finished = row["risk"] == "SKIPPED" or row["note"].startswith("Found on")
            return key, row, finished

        with ThreadPoolExecutor(WORKERS) as pool:          # part 2: check in batches
            for start in range(0, len(todo), WORKERS):
                for key, row, finished in pool.map(check, todo[start:start + WORKERS]):
                    saved[key] = (row, finished)
                    db.execute("INSERT OR REPLACE INTO images VALUES (?, ?, ?, ?)",
                               (site, key, json.dumps(row), finished))
                    JOB["done"] += 1
                db.commit()                                # save progress

        rows = sorted((saved[key][0] for key in images), key=lambda r: ORDER[r["risk"]])
        waiting = sum(not saved[key][1] for key in images)
        text = f"Read {len(pages)} pages, {len(rows)} images. {waiting} not fully checked."
        JOB.update(state="done", text=text, report_id=save_report(site, rows))
    except Exception as error:                             # show the problem on the page
        JOB.update(state="error", text=f"Scan failed: {error}")
    finally:
        if db:
            db.close()

@app.route("/site-scan", methods=["POST"])
@limiter.limit("5 per minute")
def start_site_scan():
    parts = urlparse(request.form.get("url", "").strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return jsonify(error="Enter a full address, such as https://example.com"), 400
    with job_lock:                                         # one site scan at a time
        if JOB["state"] == "running":
            return jsonify(error="A site scan is already running"), 409
        JOB.update(id=uuid.uuid4().hex, state="running", text="Reading sitemap",
                done=0, total=0, report_id=None)
    site = f"{parts.scheme}://{parts.netloc}"              # same key as scan_site.py
    threading.Thread(target=run_site_scan, args=(site,), daemon=True).start()
    return jsonify(JOB)

@app.route("/site-progress")
def site_progress():
    return jsonify(JOB)                                    # the browser asks every second

@app.route("/site-result/<report_id>")
def site_result(report_id):
    report = REPORTS.get(report_id)
    if not report:
        abort(404)
    return render_template("index.html", images=report["rows"], report_id=report_id,
                        message=request.args.get("summary", ""))

def read_history(query, values=()):
    """Run a read query on scans.db."""
    db = sqlite3.connect("scans.db")
    try:
        db.execute("CREATE TABLE IF NOT EXISTS images "
                "(site TEXT, key TEXT, result TEXT, finished INTEGER, PRIMARY KEY (site, key))")
        return db.execute(query, values).fetchall()
    finally:
        db.close()

@app.route("/history")
def history():
    # one line per site: name, number of images, number still unfinished
    sites = read_history("SELECT site, COUNT(*), SUM(finished = 0) FROM images "
                        "GROUP BY site ORDER BY site")
    return render_template("history.html", sites=sites)

@app.route("/history/open")
def open_history():
    site = request.args.get("site", "")
    found = read_history("SELECT result FROM images WHERE site = ?", (site,))
    if not found:
        abort(404)                          # nothing saved for this site
    rows = sorted((json.loads(r[0]) for r in found), key=lambda r: ORDER[r["risk"]])
    report_id = save_report(site, rows)     # makes the CSV and PDF links work
    return redirect(url_for("site_result", report_id=report_id,
                            summary=f"Saved results for {site}"))

if __name__ == "__main__":
        app.run(debug=os.getenv("FLASK_DEBUG") == "1")   # debug is off unless you ask for it