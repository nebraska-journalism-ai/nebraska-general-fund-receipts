"""
Crawl the Nebraska DOR "General Fund Receipts" news release archive and
download every linked PDF into pdf/.

The archive is paginated (?page=0, 1, 2, ...) and lists releases newest-first,
mixed in with unrelated documents (gaming reports, tax incentive reports,
IRS publications, etc). We filter on the link TEXT ("General Fund Receipts"),
not the URL, because the site has published the same kind of release under at
least two different URL path conventions over the years (e.g. some 2022-2023
releases live at /sites/default/files/doc/... instead of the usual
/sites/default/files/doc/news-release/gen-fund/YYYY/...).

Files are saved using a normalized name derived from the release title
(e.g. "General Fund Receipts - January 2023" -> 2023-01.pdf) rather than the
source filename, because source filenames are inconsistent (nr0117.pdf,
General_Fund_Receipts_April_2020.pdf, General_Fund_Receipts_News_Release_
April_2023_final_0.pdf, ...) and don't reliably sort or identify the release.

A manifest (pdf/manifest.csv) records the mapping of year_month -> title,
source URL, and local filename, for traceability.
"""

import csv
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin

import requests

BASE = "https://revenue.nebraska.gov"
ARCHIVE_PATH = "/about/news-releases/general-fund-receipts-news-releases"
PDF_DIR = Path(__file__).parent / "pdf"
MANIFEST_PATH = PDF_DIR / "manifest.csv"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; nebraska-gfr-archiver/1.0)"}

MONTHS = {
    "january": 1, "february": 2, "march": 3, "april": 4, "may": 5, "june": 6,
    "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
    "december": 12,
}

LINK_RE = re.compile(
    r'<a href="([^"]+\.pdf)"[^>]*>([^<]*)</a>', re.IGNORECASE
)


def fetch_page(page_num: int) -> str:
    url = f"{BASE}{ARCHIVE_PATH}?page={page_num}"
    resp = requests.get(url, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    return resp.text


def find_next_page(html: str):
    """Return the page number the pager's "next" link points to, or None on
    the last page.

    This follows "next" rather than reading the "last page" link up front
    because the site's pager markup has already changed once (a late-2026
    redesign dropped rel="last" and reordered the attributes), which broke
    the original last-page lookup. Any <a> tag carrying rel="next" works,
    whatever order its attributes are in.
    """
    for tag in re.findall(r"<a\b[^>]*>", html):
        if re.search(r'\brel="next"', tag):
            m = re.search(r'href="\?page=(\d+)"', tag)
            if m:
                return int(m.group(1))
    return None


def parse_release_title(title: str):
    """
    Extract (year, month_num) from a release title like:
      "General Fund Receipts - January 2023"
      "General Fund Receipts — December 2023"
    Returns None if the title doesn't match a monthly release.
    """
    title = title.strip()
    if "general fund receipts" not in title.lower():
        return None
    m = re.search(r"([A-Za-z]+)\s+(\d{4})", title)
    if not m:
        return None
    month_name, year = m.group(1).lower(), int(m.group(2))
    if month_name not in MONTHS:
        return None
    return year, MONTHS[month_name]


def collect_releases(max_pages: int = 100):
    """Walk the archive by following the pager's "next" link and return
    {(year, month): (title, url)}. Stops when there is no "next" link, when
    a page has no General Fund Receipts links at all, or at max_pages (a
    safety cap against a pager that loops)."""
    releases = {}
    page_num = 0
    pages_read = 0
    while page_num is not None and pages_read < max_pages:
        html = fetch_page(page_num)
        pages_read += 1
        links = [(h, t) for h, t in LINK_RE.findall(html) if parse_release_title(t)]
        if not links:
            break
        for href, text in links:
            parsed = parse_release_title(text)
            if not parsed:
                continue
            year, month = parsed
            url = urljoin(BASE, href)
            if (year, month) in releases and releases[(year, month)][1] != url:
                print(f"  note: duplicate listing for {year}-{month:02d}, keeping first seen")
                continue
            releases[(year, month)] = (text.strip(), url)
        page_num = find_next_page(html)
        time.sleep(0.3)  # be polite to the state server

    print(f"Read {pages_read} archive pages")
    return releases


MONTH_NAMES = {n: name.capitalize() for name, n in MONTHS.items()}


def guess_next_release_url(year: int, month: int, url: str):
    """Guess where the release after (year, month) will be, from the newest
    listed release's URL, e.g. ..._October_2026_Final_Copy.pdf ->
    ..._November_2026_Final_Copy.pdf (and the /2026/ folder -> /2027/ in
    January). Returns None if the URL doesn't name its month and year, so
    the guess is only made when the site's usual naming is in use."""
    tag = f"{MONTH_NAMES[month]}_{year}"
    if url.count(tag) != 1:
        return None
    ny, nm = (year + 1, 1) if month == 12 else (year, month + 1)
    guess = url.replace(tag, f"{MONTH_NAMES[nm]}_{ny}")
    if ny != year:
        guess = guess.replace(f"/{year}/", f"/{ny}/")
    return ny, nm, guess


def add_unlisted_next_release(releases: dict):
    """The archive page sometimes lists a release a day or more after its PDF
    is posted (November 2026: the PDF was out Dec 15, the list still stopped
    at October on Dec 16). Try the next month's PDF at the address the site's
    naming pattern gives, and add it only if it really is a PDF."""
    (year, month), (_, url) = max(releases.items())
    guessed = guess_next_release_url(year, month, url)
    if not guessed:
        return
    ny, nm, guess = guessed
    try:
        resp = requests.get(guess, headers=HEADERS, timeout=30)
    except requests.RequestException as e:
        print(f"  unlisted check: {guess} failed ({e})")
        return
    if resp.status_code == 200 and resp.content.startswith(b"%PDF"):
        print(f"  found {ny}-{nm:02d} before the archive lists it: {guess}")
        releases[(ny, nm)] = (f"General Fund Receipts - {MONTH_NAMES[nm]} {ny}", guess)
    else:
        print(f"  {ny}-{nm:02d} is not posted at the usual address yet (HTTP {resp.status_code})")


def read_manifest():
    if not MANIFEST_PATH.exists():
        return []
    with open(MANIFEST_PATH, newline="") as f:
        return list(csv.DictReader(f))


def download_releases(releases: dict):
    PDF_DIR.mkdir(exist_ok=True)
    rows = []
    for (year, month), (title, url) in sorted(releases.items()):
        local_name = f"{year}-{month:02d}.pdf"
        local_path = PDF_DIR / local_name
        if local_path.exists():
            print(f"  skip (already have) {local_name}")
        else:
            print(f"  downloading {local_name}  <-  {url}")
            resp = requests.get(url, headers=HEADERS, timeout=30)
            resp.raise_for_status()
            if not resp.content.startswith(b"%PDF"):
                # e.g. an HTML error or maintenance page served with a 200
                raise RuntimeError(f"{url} did not return a PDF; not saving {local_name}")
            local_path.write_bytes(resp.content)
            time.sleep(0.5)
        rows.append({
            "year": year, "month": month, "local_file": local_name,
            "title": title, "source_url": url,
        })

    with open(MANIFEST_PATH, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["year", "month", "local_file", "title", "source_url"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"\nManifest written to {MANIFEST_PATH} ({len(rows)} releases)")


def main():
    print("Crawling archive listing...")
    releases = collect_releases()
    print(f"Found {len(releases)} monthly General Fund Receipts releases")
    if not releases:
        print("No releases found -- site structure may have changed.", file=sys.stderr)
        sys.exit(1)

    add_unlisted_next_release(releases)

    years = sorted({y for y, _ in releases})
    print(f"Coverage: {years[0]} - {years[-1]}")

    # The archive only ever grows. If this crawl found fewer releases than
    # the manifest already lists, the crawler (not the archive) is almost
    # certainly broken -- e.g. the site changed its listing markup again.
    # Fail loudly instead of writing a shrunken manifest.
    previous = read_manifest()
    if len(releases) < len(previous):
        print(
            f"Crawl found {len(releases)} releases but the manifest already lists "
            f"{len(previous)}. The archive listing has probably changed format; "
            "check download_pdfs.py before trusting this run.",
            file=sys.stderr,
        )
        sys.exit(1)

    download_releases(releases)


if __name__ == "__main__":
    main()
