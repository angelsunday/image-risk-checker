"""Scan a whole site, saving progress so it can be resumed.
Use:  python scan_site.py https://example.com --searches 100"""
import argparse
import csv
import json
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date

from flask import render_template

import app as checker                      # reuse the functions from app.py


def original_name(url):
    """WordPress makes copies such as photo-300x200.jpg: treat them as one image."""
    return re.sub(r"-\d+x\d+(?=\.\w+$)", "", url)


def collect(site):
    """Read every page in the sitemap and return {key: (image address, page)}."""
    pages = checker.sitemap_pages(site)
    if not pages:
        raise SystemExit("No readable sitemap found")
    images, failed = {}, 0
    for number, page in enumerate(pages, 1):
        print(f"Page {number}/{len(pages)}", end="\r")
        try:
            body, final_url = checker.fetch(page)
            for url in checker.find_images(body, final_url):
                images.setdefault(original_name(url), (url, page))
        except Exception:                  # one bad page must not stop the scan
            failed += 1
        time.sleep(0.5)                    # pause, to be gentle on the site
    print(f"\nRead {len(pages) - failed} pages ({failed} failed), {len(images)} images")
    return images


def check(site, item):
    """Check one image. Returns (key, result, finished)."""
    key, (url, page) = item
    row, data = checker.load_image(url)
    row = checker.judge(row, data, site, True)
    row["found_on"] = page
    # finished = nothing left to do; the others are tried again next run
    finished = row["risk"] == "SKIPPED" or row["note"].startswith("Found on")
    return key, row, finished


def write_reports(site, rows):
    """Save the results as CSV and as a printable HTML page."""
    rows.sort(key=lambda r: checker.ORDER[r["risk"]])
    name = "report-" + checker.host_of(site)
    with open(name + ".csv", "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow(["Risk", "Image", "Found on", "Note", "Ownership info", "Matches"])
        for row in rows:
            meta = "; ".join(f"{k}: {v}" for k, v in row["meta"].items())
            matches = " | ".join(m["url"] for m in row["matches"])
            writer.writerow([checker.safe_cell(v) for v in
                             (row["risk"], row["url"], row["found_on"], row["note"], meta, matches)])
    with checker.app.app_context():        # lets us use the Flask template here
        page = render_template("report.html",
                               report={"page": site, "date": date.today(), "rows": rows})
    with open(name + ".html", "w", encoding="utf-8") as file:
        file.write(page)
    print(f"Saved {name}.csv and {name}.html")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("--searches", type=int, default=100, help="Google searches this run")
    args = parser.parse_args()

    # raise the web app's limits for this run only
    checker.MAX_PAGES = 100000
    checker.MAX_SITEMAPS = 1000
    checker.DAILY_VISION_CAP = args.searches

    db = sqlite3.connect("scans.db")       # a database in a single file
    db.execute("CREATE TABLE IF NOT EXISTS images "
               "(site TEXT, key TEXT, result TEXT, finished INTEGER, PRIMARY KEY (site, key))")
    images = collect(args.site)
    saved = {key: (json.loads(result), finished) for key, result, finished in
             db.execute("SELECT key, result, finished FROM images WHERE site = ?", (args.site,))}
    todo = [item for item in images.items() if not saved.get(item[0], (None, 0))[1]]
    print(f"{len(images) - len(todo)} already finished, {len(todo)} to check")

    size = checker.WORKERS                 # small batches keep memory use low
    with ThreadPoolExecutor(size) as pool:
        for start in range(0, len(todo), size):
            batch = todo[start:start + size]
            for key, row, finished in pool.map(lambda item: check(args.site, item), batch):
                saved[key] = (row, finished)
                db.execute("INSERT OR REPLACE INTO images VALUES (?, ?, ?, ?)",
                        (args.site, key, json.dumps(row), finished))
            db.commit()                    # save after every batch
            print(f"Checked {min(start + size, len(todo))}/{len(todo)}", end="\r")

    rows = [saved[key][0] for key in images]
    write_reports(args.site, rows)
    waiting = sum(not saved[key][1] for key in images)
    print(f"\n{waiting} images not fully checked yet. Run again to continue."
        if waiting else "\nAll images fully checked.")


if __name__ == "__main__":
    main()