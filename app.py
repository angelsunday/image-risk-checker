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

app = Flask(__name__)
MAX_BYTES = 5 * 1024 * 1024           # refuse pages bigger than 5 MB
# tell websites who is asking; some block the default "python-requests" name
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ImageRiskChecker/0.1)"}

load_dotenv() # read .env
API_KEY = os.getenv("GOOGLE_API_KEY")
VISION_LIMIT = 24

WORKERS = 6    # images handled at the same time (higher is harder on the scanned site)

MIN_SIDE = 200    # smaller images are treated as logos/icons
STOCK_SITES = ("shutterstock.com", "gettyimages.com", "istockphoto.com", "alamy.com","dreamstime.com", "depositphotos.com", "stock.adobe.com", "123rf.com")
ORDER = {"HIGH": 0, "CHECK": 1, "NOT CHECKED": 2, "NO SIGNAL": 3, "SKIPPED": 4}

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

def fetch(url):
    """Download a page, checking the address at every redirect."""
    for _ in range(5):                # allow at most 5 requests in a redirect chain
        if not is_public_url(url):
            raise ValueError("That address is not allowed")
                # send our headers with every request
        with requests.get(url, headers=HEADERS, timeout=10,stream=True, allow_redirects=False) as response:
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
    # keep only pages that are not on the scanned site
    return [p["url"] for p in pages
            if (urlparse(p["url"]).hostname or "").removeprefix("www.") != own
            and p["url"].startswith(("http://", "https://"))]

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
    if use_vision and API_KEY:
        try:
            row["matches"] = find_online(data, page_url)
            searched_ok = True
            row["note"] = f"Found on {len(row['matches'])} pages on other sites"
        except (requests.RequestException, ValueError) as error:
            row["note"] = f"Web search failed: {error}"
    else:
        row["note"] = "Web search skipped"

    if any(is_stock(m) for m in row["matches"]):
        row["risk"] = "HIGH"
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

@app.route("/", methods=["GET", "POST"])
def index():
    message, images = "", [] #empty on the first visit
    if request.method == "POST":      # the form was submitted
        try:
            html, final_url = fetch(request.form.get("url", ""))
            images = find_images(html, final_url)
            message = f"Found {len(images)} images"
            images = scan_images(images[:30], final_url)   # first 30 images
        except (ValueError, requests.RequestException) as error:
            message = f"Could not fetch: {error}"
    return render_template("index.html", message=message, images=images)

if __name__ == "__main__":
    app.run(debug=True)               # local development only