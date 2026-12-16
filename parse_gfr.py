"""
Parse the monthly "Comparison of Actual and Projected General Fund Receipts"
table out of every Nebraska DOR General Fund Receipts PDF in pdf/, and write
one long-format CSV to data/.

WHY THIS IS NOT A SIMPLE "GRAB THE FIRST TABLE ON PAGE 2" SCRIPT:

1. Table position drifts. The table is a fiscal-year-to-date table (one row
   per month, July through the report month) that grows by one row each
   month. Early in the fiscal year it's short enough to fit at the bottom of
   page 1; by mid-year it starts on page 1 and spills onto page 2; late in
   the fiscal year it starts cleanly at the top of page 2. So this script
   finds the table by its row pattern (month name + numeric fields) across
   the concatenated text of pages 1-2, not by page/table index.

2. Units are NOT consistently "thousands of dollars" despite the PDF's own
   footnote claiming so on recent releases. Comparing releases directly:
   recent PDFs print "$ 306,436" for ~$306 million (thousands), but PDFs from
   roughly 2018-2023 print "$279,849,780" for the same kind of figure
   (already full dollars). Scale is detected per PDF from magnitude, not
   assumed from the footnote text (which is also glued to page-break digits
   in some PDFs, e.g. "Fiscal Year 2024-20251").

3. The table has appeared in at least two column layouts:
     - 8 columns: Actual, Projected, Difference, %Difference,
       Cumulative Actual, Cumulative Projected, Cumulative Difference,
       Cumulative %Difference (most releases)
     - 4 columns: Actual, Projected, Cumulative Actual, Cumulative
       Projected only -- seen in several 2023-2026 releases, typically
       when the forecast board revised the estimate mid-cycle and the
       release skipped printing a "vs. forecast" delta.
   Since Difference and %Difference are always exactly derivable from
   Actual - Projected, this script never trusts the source's printed
   difference columns (in the 8-column case they're discarded) -- it
   always computes them itself. This also sidesteps a real extraction
   error found in one 8-column PDF where a digit was dropped from a
   printed cumulative-projected figure (e.g. "$ 75,531,943" for what
   should have been "$275,531,943") -- an error a naive parse would have
   silently written into the dataset.

4. Before roughly 2021, a fiscal year's first release (July data alone)
   doesn't carry this table at all -- a single month has nothing to
   accumulate, so the release only shows a by-tax-type breakdown instead.
   Those releases are downloaded but skipped by this parser (July's own
   figures still end up in the dataset via the following August release's
   table, which always includes a July row). From 2021 on, July releases
   do carry the table. A handful of other PDFs are skipped for genuinely
   missing/malformed tables; see data/skipped_pdfs.csv for the specific
   reason per file.

5. pdfplumber's text extraction inserts a stray space in the middle of some
   digit groups (e.g. "$ 8 32,993" for $832,993, sometimes landing right
   before the comma instead: "$ 1 ,633,602,268") inconsistently across
   rows and PDFs. Fixing this with a blanket regex on the raw line is
   unsafe -- it can also merge two adjacent, complete, legitimate numbers
   whenever the first happens to end in a bare 1-3 digit group. Instead,
   tokens are split naively first, and only repaired (by merging a lone
   '$'/'-$'/'-' or a bare digit fragment into the following token) when
   that doesn't already yield a valid row.

6. From the February 2024 release on, months after the report month
   appear as 2-token forecast-only rows (Projected and Cumulative
   Projected, no Actual yet). They mark the end of real data, and they are
   also the only published record of the forecast a month was held to
   before a forecast board revision (see point 7). They're written
   separately to data/forecast_snapshots.csv.

7. Re-baseline releases. After the Nebraska Economic Forecasting Advisory
   Board revises its forecast, the next release sets projected = actual for
   every month of the fiscal year so far, the newly reported month
   included, so every gap in that release is 0. build_monthly_chart()
   detects these and, where possible, substitutes the pre-revision forecast
   from an earlier release's forecast-only row.

VALIDATION: for every row, cumulative_actual[i] must equal
cumulative_actual[i-1] + actual[i] (and the same for projected), within a
small tolerance. This catches digit-drop/extraction errors that a bare
range check would miss. Any PDF that fails this check is skipped rather
than risk publishing a silently wrong number.

Output: data/nebraska_general_fund_receipts.csv, one row per
(release, fiscal-month) pair. Because each release re-prints the full
fiscal-year-to-date table, the same calendar month appears in multiple
releases (once as the newest month, then again in every subsequent release
through the end of that fiscal year) -- letting you track revisions to a
given month's figures over time.
"""

import csv
import re
from pathlib import Path

import pdfplumber

PDF_DIR = Path(__file__).parent / "pdf"
DATA_DIR = Path(__file__).parent / "data"
OUTPUT_CSV = DATA_DIR / "nebraska_general_fund_receipts.csv"
FORECASTS_CSV = DATA_DIR / "forecast_snapshots.csv"
CHART_CSV = DATA_DIR / "monthly_chart.csv"
SKIPPED_CSV = DATA_DIR / "skipped_pdfs.csv"

FISCAL_MONTH_ORDER = [
    "July", "August", "September", "October", "November", "December",
    "January", "February", "March", "April", "May", "June",
]
MONTH_NUM = {
    "January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6,
    "July": 7, "August": 8, "September": 9, "October": 10, "November": 11,
    "December": 12,
}

# Month labels carry footnote markers glued to the name: "July1" in most
# releases, "July1,*" from October 2026 on (the "*" footnote reads "Actual
# net receipts"). Allow a short run of digits, commas and asterisks there.
# Prose lines that happen to start with a month name ("July, the board...")
# still match this, but are rejected when tokenize_row() can't read their
# rest as a numeric row.
ROW_RE = re.compile(
    r"^(?P<month>" + "|".join(FISCAL_MONTH_ORDER) + r")[\d,*]{0,4}\s+(?P<rest>.+)$"
)
FISCAL_YEAR_RE = re.compile(r"Fiscal Year (\d{4})-\d{2,5}")

# A difference of zero prints as a bare dash ("$ -", merged to "$-") in
# releases from November 2026 on; parse_number() reads it as 0.
NUMERIC_TOKEN_RE = re.compile(r"^(?:\(?-?\$?-?[\d,]+(?:\.\d+)?%?\)?|\$?-)$")
FRAGMENT_RE = re.compile(r"^[\$\-]*\d{1,3}$")       # bare 1-3 digit core, no comma yet
# A token that continues a split comma-grouped number, either because the
# split landed right before a full "ddd,ddd" group (e.g. "8" | "32,993") or
# right before the comma itself (e.g. "1" | ",633,602,268").
CONTINUATION_RE = re.compile(r"^\d{1,3},\d{3}")
CONTINUATION_COMMA_RE = re.compile(r"^,\d{3}")

FISCAL_POSITION = {7: 1, 8: 2, 9: 3, 10: 4, 11: 5, 12: 6, 1: 7, 2: 8, 3: 9, 4: 10, 5: 11, 6: 12}

SCALE_THRESHOLD = 50_000_000  # below this, the raw printed number is in thousands

# Tolerance for the cumulative-consistency check. The PDFs themselves note
# "totals may not add up due to rounding" -- observed rounding noise across
# the archive runs up to ~$8,000 on cumulative totals in the billions. A
# dropped/garbled digit (the one confirmed case found during development)
# produces an error of ~$200,000,000 -- five orders of magnitude larger --
# so a generous-looking but still tiny (relative to receipts) tolerance
# safely separates real rounding from real extraction errors.
CONSISTENCY_TOLERANCE = 25_000  # in the PDF's native (pre-scaling) units


def tokenize_row(rest: str):
    """Split a table row's text into 8, 4, or 2 numeric tokens. 8/4 are the
    two observed layouts for real data rows (see module docstring point 3).
    2 means this is a forecast-only placeholder for a future month within
    the same fiscal year (no actual figure yet -- just Projected and
    Cumulative Projected), which signals the natural end of real data.
    Returns (tokens, layout) or (None, None) if the row can't be parsed
    cleanly at all."""
    naive = rest.split()
    for n, layout in ((8, "diff"), (4, "nodiff"), (2, "forecast_only")):
        if len(naive) == n and all(NUMERIC_TOKEN_RE.match(t) for t in naive):
            return naive, layout

    # Repair pass: merge a lone '$'/'-$'/'-' with the following token, then
    # merge a bare comma-less 1-3 digit fragment into an immediately
    # following token that continues its comma group -- whether the split
    # landed before a full "ddd,ddd" group (e.g. "8" | "32,993") or right
    # before the comma itself (e.g. "$1" | ",633,602,268"). See
    # tokenize_row's callers for why this is safe against merging two
    # separate, complete numbers.
    tokens = []
    i = 0
    while i < len(naive):
        if naive[i] in ("$", "-$", "-") and i + 1 < len(naive):
            tokens.append(naive[i] + naive[i + 1])
            i += 2
        else:
            tokens.append(naive[i])
            i += 1

    merged = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens) and FRAGMENT_RE.match(tokens[i]) and (
            CONTINUATION_RE.match(tokens[i + 1]) or CONTINUATION_COMMA_RE.match(tokens[i + 1])
        ):
            merged.append(tokens[i] + tokens[i + 1])
            i += 2
        else:
            merged.append(tokens[i])
            i += 1
    tokens = merged

    for n, layout in ((8, "diff"), (4, "nodiff"), (2, "forecast_only")):
        if len(tokens) == n and all(NUMERIC_TOKEN_RE.match(t) for t in tokens):
            return tokens, layout
    return None, None


def parse_number(tok: str) -> float:
    tok = tok.strip()
    neg = tok.startswith("(") and tok.endswith(")")
    tok = tok.strip("()").replace("$", "").replace(",", "").replace("%", "")
    if tok.startswith("-"):
        neg = True
        tok = tok[1:]
    if tok in ("", "-"):
        return 0.0
    val = float(tok)
    return -val if neg else val


def extract_monthly_rows(text: str):
    """Real data rows only; see scan_table()."""
    return scan_table(text)[0]


def scan_table(text: str):
    """Returns (rows, forecast_rows).

    rows: see below. forecast_rows: the 2-token forecast-only rows that
    follow the real data, as (month_name, projected, cum_projected) tuples
    in the PDF's native units, in fiscal order. Forecast rows are only
    returned if they run without a gap from the month after the last real
    row through June and their cumulative column chains correctly from the
    last real row's cumulative projected figure; otherwise [] (a date like
    "September 12, 2016" in a footnote also tokenizes as 2 numbers, and
    the chain check is what rejects it).

    Scan every line of the (page 1 + page 2) text for month-comparison
    rows, in strict fiscal-year order starting at July. Returns a list of
    (month_name, actual, projected, cum_actual, cum_projected) tuples, using
    whichever column layout (8- or 4-token) the table's real data rows use.

    A line that names the next expected month but doesn't tokenize into a
    recognized layout is NOT treated as fatal: month names appear in prose
    ("July Tax Refunds: ...") and table headers too, so we just keep
    scanning for a later line that's the real data row. Hitting a 2-token
    "forecast_only" row (a future month with no actual yet -- just
    Projected/Cumulative Projected placeholders) means we've reached the
    end of real data for this release and stop cleanly, keeping whatever
    was already collected. Returns [] if no real data row is ever found
    (e.g. a fiscal year's first release, which has only one month and so
    doesn't carry this table at all).
    """
    rows = []
    forecasts = []
    layout = None
    expected_idx = 0
    in_forecasts = False
    for raw_line in text.splitlines():
        if expected_idx == len(FISCAL_MONTH_ORDER):
            break
        m = ROW_RE.match(raw_line.strip())
        if not m or m.group("month") != FISCAL_MONTH_ORDER[expected_idx]:
            continue  # not the next expected month -- prose, header, or an unrelated table
        tokens, row_layout = tokenize_row(m.group("rest").strip())
        if in_forecasts:
            if row_layout == "forecast_only":
                projected, cum_projected = (parse_number(t) for t in tokens)
                forecasts.append((m.group("month"), projected, cum_projected))
                expected_idx += 1
            continue
        if tokens is None or row_layout == "forecast_only" or (layout and row_layout != layout):
            if row_layout == "forecast_only":
                if not rows:
                    break  # a stray date before any table -- nothing here
                # Real data for this release ends here; the rest of the
                # table (if anything) is forecast-only rows.
                in_forecasts = True
                projected, cum_projected = (parse_number(t) for t in tokens)
                forecasts.append((m.group("month"), projected, cum_projected))
                expected_idx += 1
            continue  # doesn't match a data-row shape (or the table's established layout) -- keep looking
        layout = row_layout
        values = [parse_number(t) for t in tokens]
        if layout == "diff":
            actual, projected, _, _, cum_actual, cum_projected, _, _ = values
        else:
            actual, projected, cum_actual, cum_projected = values
        rows.append((m.group("month"), actual, projected, cum_actual, cum_projected))
        expected_idx += 1

    if forecasts:
        complete = rows and len(rows) + len(forecasts) == len(FISCAL_MONTH_ORDER)
        running = rows[-1][4] if rows else 0.0
        chained = True
        for _, projected, cum_projected in forecasts:
            running += projected
            if abs(cum_projected - running) > CONSISTENCY_TOLERANCE:
                chained = False
                break
        if not (complete and chained):
            forecasts = []
    return rows, forecasts


def detect_scale(rows) -> float:
    """Return 1000.0 if the table is printed in thousands, else 1.0."""
    max_val = max(abs(v) for row in rows for v in row[1:])
    return 1000.0 if max_val < SCALE_THRESHOLD else 1.0


def fiscal_year_start(text: str, fallback_year: int, fallback_month: int) -> int:
    m = FISCAL_YEAR_RE.search(text)
    if m:
        return int(m.group(1))
    return fallback_year if fallback_month >= 7 else fallback_year - 1


def check_consistency(rows):
    """Verify cumulative_actual/projected accumulate correctly month over
    month. Returns a list of problem descriptions (empty if all good)."""
    problems = []
    running_actual = 0.0
    running_projected = 0.0
    for month, actual, projected, cum_actual, cum_projected in rows:
        running_actual += actual
        running_projected += projected
        if abs(cum_actual - running_actual) > CONSISTENCY_TOLERANCE:
            problems.append(
                f"{month}: cumulative_actual {cum_actual:.0f} != running total {running_actual:.0f}"
            )
        if abs(cum_projected - running_projected) > CONSISTENCY_TOLERANCE:
            problems.append(
                f"{month}: cumulative_projected {cum_projected:.0f} != running total {running_projected:.0f}"
            )
    return problems


def process_pdf(path: Path, release_year: int, release_month: int):
    with pdfplumber.open(path) as pdf:
        pages_text = []
        for page in pdf.pages[:2]:
            t = page.extract_text()
            if t:
                pages_text.append(t)
        text = "\n".join(pages_text)

    rows, raw_forecasts = scan_table(text)
    if not rows:
        return None, "no monthly comparison table found in first two pages (pre-2021 July release, or unexpected layout)", []

    # A release reporting on fiscal month N must show exactly N rows
    # (July=1 ... June=12). Fewer than that means the row scanner stopped
    # early -- e.g. a tokenization gap it silently treated as "table ended"
    # -- and a partial table is worse than no table, so this is a hard skip.
    expected_row_count = FISCAL_POSITION[release_month]
    if len(rows) != expected_row_count:
        return None, f"table truncated: got {len(rows)} rows, expected {expected_row_count} for a {FISCAL_MONTH_ORDER[expected_row_count - 1]} release", []

    problems = check_consistency(rows)
    if problems:
        return None, "cumulative consistency check failed -- " + "; ".join(problems), []

    scale = detect_scale(rows)
    fy_start = fiscal_year_start(text, release_year, release_month)

    out_rows = []
    for month, actual, projected, cum_actual, cum_projected in rows:
        actual *= scale
        projected *= scale
        cum_actual *= scale
        cum_projected *= scale
        difference = actual - projected
        cum_difference = cum_actual - cum_projected
        data_year = fy_start if MONTH_NUM[month] >= 7 else fy_start + 1

        percent_difference = (difference / projected * 100) if projected else 0.0
        cum_percent_difference = (cum_difference / cum_projected * 100) if cum_projected else 0.0

        out_rows.append({
            "release_year": release_year,
            "release_month": release_month,
            "fiscal_year": f"{fy_start}-{fy_start + 1}",
            "data_year": data_year,
            "data_month": MONTH_NUM[month],
            "data_month_name": month,
            # Rounded to the nearest whole dollar: the source data itself
            # is only precise to the nearest $1,000 in the "thousands" era,
            # so cent-level precision would be false. Rounding also avoids
            # writing floating-point noise (e.g. "2.5577060364253913e-06"
            # from 0.0/projected*100) into a CSV meant to be read by hand.
            "actual_net_receipts": round(actual),
            "projected_net_receipts": round(projected),
            "difference": round(difference),
            "percent_difference": round(percent_difference, 4),
            "cumulative_actual_net_receipts": round(cum_actual),
            "cumulative_projected_net_receipts": round(cum_projected),
            "cumulative_difference": round(cum_difference),
            "cumulative_percent_difference": round(cum_percent_difference, 4),
            "units_scale_factor": scale,
            "source_pdf": path.name,
        })

    forecast_rows = []
    for month, projected, cum_projected in raw_forecasts:
        forecast_rows.append({
            "release_year": release_year,
            "release_month": release_month,
            "fiscal_year": f"{fy_start}-{fy_start + 1}",
            "data_year": fy_start if MONTH_NUM[month] >= 7 else fy_start + 1,
            "data_month": MONTH_NUM[month],
            "data_month_name": month,
            "projected_net_receipts": round(projected * scale),
            "cumulative_projected_net_receipts": round(cum_projected * scale),
            "units_scale_factor": scale,
            "source_pdf": path.name,
        })

    return out_rows, None, forecast_rows


# A release is a re-baseline when every month it reports shows projected =
# actual (see module docstring point 7). Observed re-baselines are 0.0000%
# to within rounding (largest |gap| seen: 0.0009%); real months that merely
# hit the forecast closely are not all exactly on it at once.
REBASELINE_MAX_PCT = 0.01


def find_rebaselines(rows):
    """Set of (release_year, release_month) whose every row has |gap| <
    REBASELINE_MAX_PCT."""
    by_release = {}
    for r in rows:
        key = (int(r["release_year"]), int(r["release_month"]))
        ok = abs(float(r["percent_difference"])) < REBASELINE_MAX_PCT
        by_release[key] = by_release.get(key, True) and ok
    return {k for k, all_zero in by_release.items() if all_zero}


def build_monthly_chart(rows, forecast_rows):
    """One row per calendar month: the actual, and the forecast that month
    was held to before it was reported. See README "monthly_chart.csv".

    - actual: from the most recent release that reports the month.
    - forecast: projected figure from the earliest parsed release that
      reports the month (forecast_source "reported") -- unless that release
      is a re-baseline, whose projected figures were reset to equal actual.
      Then use the most recent forecast-only row for that month printed in
      an earlier release of the same fiscal year ("pre_revision"), or leave
      it blank if no earlier release printed one ("unavailable").
    """
    rebaselines = find_rebaselines(rows)
    by_month = {}
    for r in rows:
        key = (int(r["data_year"]), int(r["data_month"]))
        by_month.setdefault(key, []).append(r)

    placeholders = {}  # data month -> list of forecast rows, any release
    for f in forecast_rows:
        key = (int(f["data_year"]), int(f["data_month"]))
        placeholders.setdefault(key, []).append(f)

    def release_key(r):
        return (int(r["release_year"]), int(r["release_month"]))

    def fmt(key):
        return f"{key[0]}-{key[1]:02d}"

    out = []
    for key in sorted(by_month):
        reports = sorted(by_month[key], key=release_key)
        earliest, latest = reports[0], reports[-1]
        first_release = release_key(earliest)
        actual = int(latest["actual_net_receipts"])
        is_rebaseline = first_release in rebaselines

        forecast, source, forecast_release = None, "unavailable", ""
        if not is_rebaseline:
            forecast = int(earliest["projected_net_receipts"])
            source, forecast_release = "reported", fmt(first_release)
        else:
            earlier = [f for f in placeholders.get(key, [])
                       if release_key(f) < first_release
                       and f["fiscal_year"] == earliest["fiscal_year"]]
            if earlier:
                f = max(earlier, key=release_key)
                forecast = int(f["projected_net_receipts"])
                source, forecast_release = "pre_revision", fmt(release_key(f))

        difference = actual - forecast if forecast is not None else None
        out.append({
            "month": fmt(key),
            "fiscal_year": earliest["fiscal_year"],
            "data_year": key[0],
            "data_month": key[1],
            "data_month_name": earliest["data_month_name"],
            "actual_net_receipts": actual,
            "forecast_net_receipts": forecast if forecast is not None else "",
            "difference": difference if difference is not None else "",
            "percent_difference": round(difference / forecast * 100, 4) if forecast else "",
            "forecast_source": source,
            "first_reported_in_rebaseline": "true" if is_rebaseline else "false",
            "first_release": fmt(first_release),
            "forecast_release": forecast_release,
            "actual_release": fmt(release_key(latest)),
        })
    return out


def main():
    DATA_DIR.mkdir(exist_ok=True)
    pdf_paths = sorted(PDF_DIR.glob("*.pdf"))

    all_rows = []
    all_forecasts = []
    skipped = []

    for path in pdf_paths:
        m = re.match(r"(\d{4})-(\d{2})\.pdf$", path.name)
        if not m:
            continue  # e.g. manifest.csv living alongside the PDFs
        release_year, release_month = int(m.group(1)), int(m.group(2))

        try:
            rows, reason, forecasts = process_pdf(path, release_year, release_month)
        except Exception as e:
            skipped.append({"file": path.name, "reason": f"parse error: {e}"})
            continue

        if rows is None:
            skipped.append({"file": path.name, "reason": reason})
            continue

        all_rows.extend(rows)
        all_forecasts.extend(forecasts)

    order = lambda r: (r["release_year"], r["release_month"], r["data_year"], r["data_month"])
    all_rows.sort(key=order)
    all_forecasts.sort(key=order)

    fieldnames = [
        "release_year", "release_month", "fiscal_year", "data_year", "data_month",
        "data_month_name", "actual_net_receipts", "projected_net_receipts",
        "difference", "percent_difference", "cumulative_actual_net_receipts",
        "cumulative_projected_net_receipts", "cumulative_difference",
        "cumulative_percent_difference", "units_scale_factor", "source_pdf",
    ]
    with open(OUTPUT_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(all_rows)

    forecast_fields = [
        "release_year", "release_month", "fiscal_year", "data_year", "data_month",
        "data_month_name", "projected_net_receipts",
        "cumulative_projected_net_receipts", "units_scale_factor", "source_pdf",
    ]
    with open(FORECASTS_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=forecast_fields)
        writer.writeheader()
        writer.writerows(all_forecasts)

    chart = build_monthly_chart(all_rows, all_forecasts)
    with open(CHART_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(chart[0].keys()))
        writer.writeheader()
        writer.writerows(chart)

    with open(SKIPPED_CSV, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["file", "reason"])
        writer.writeheader()
        writer.writerows(skipped)

    total_pdfs = len([p for p in pdf_paths if re.match(r"\d{4}-\d{2}\.pdf$", p.name)])
    print(f"Parsed {total_pdfs - len(skipped)} of {total_pdfs} PDFs")
    print(f"Wrote {len(all_rows)} rows to {OUTPUT_CSV}")
    print(f"Wrote {len(all_forecasts)} future-month forecasts to {FORECASTS_CSV}")
    sources = {}
    for c in chart:
        sources[c["forecast_source"]] = sources.get(c["forecast_source"], 0) + 1
    print(f"Wrote {len(chart)} months to {CHART_CSV} (forecast source: {sources})")
    print(f"Skipped {len(skipped)} PDFs -- see {SKIPPED_CSV}")


if __name__ == "__main__":
    main()
