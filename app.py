import ipaddress                      # tells public and private IP addresses apart
import socket                         # looks up the IP behind a domain name
from urllib.parse import urljoin, urlparse   # tools for working with URLs

import requests                       # downloads pages
from flask import Flask, request, render_template_string

app = Flask(__name__)
MAX_BYTES = 5 * 1024 * 1024           # refuse pages bigger than 5 MB
# tell websites who is asking; some block the default "python-requests" name
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; ImageRiskChecker/0.1)"}

PAGE = """
<!doctype html>
<meta charset="utf-8">
<title>Image Risk Checker</title>
<h1>Image Risk Checker</h1>
<form method="post">
  <input name="url" type="url" placeholder="https://example.com" required>
  <button>Scan</button>
</form>
<p>{{ message }}</p>
"""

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
            return bytes(data)
    raise ValueError("Too many redirects")

@app.route("/", methods=["GET", "POST"])
def index():
    message = ""
    if request.method == "POST":      # the form was submitted
        try:
            html = fetch(request.form.get("url", ""))
            message = f"Downloaded {len(html)} bytes"
        except (ValueError, requests.RequestException) as error:
            message = f"Could not fetch: {error}"
    return render_template_string(PAGE, message=message)

if __name__ == "__main__":
    app.run(debug=True)               # local development only