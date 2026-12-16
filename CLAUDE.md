# Nebraska General Fund Receipts

## Purpose
Turn Nebraska DOR's monthly "General Fund Receipts" news release PDFs
(actual vs. projected tax receipts) into a single structured CSV covering
as much history as the archive has, so the actual-vs-forecast gap can be
tracked over time. See README.md for full methodology, coverage notes, and
the output schema -- this file is implementation notes for future work on
the code itself.

## Running
```bash
python download_pdfs.py   # crawl archive, download new PDFs into pdf/
python parse_gfr.py       # re-parse everything in pdf/, rewrite the CSVs
```

`parse_gfr.py` always rewrites `data/nebraska_general_fund_receipts.csv`,
`data/forecast_snapshots.csv` and `data/monthly_chart.csv` from scratch by
re-parsing every PDF in `pdf/` -- it is not incremental.
This keeps the output reproducible directly from the source PDFs.

Dependencies are pinned in `requirements.txt`. Before bumping pdfplumber,
pdfminer.six or pypdfium2, re-run `parse_gfr.py` and confirm
`git diff --numstat data/` shows 0 deletions. A version change that alters
text extraction would rewrite historical rows.

## Testing
```bash
pytest test_parse_gfr.py -v
```

## Automation
`.github/workflows/update.yml` runs daily from the 13th through the 25th:
download, parse, test, then a gate that fails if any existing row in
the main CSV or `forecast_snapshots.csv` changed (`monthly_chart.csv` is
derived and may change), then it commits and pushes if `pdf/` or `data/` changed. It uses
the built-in `GITHUB_TOKEN` (`permissions: contents: write`), with no
secrets. Other loud-failure points:
- `download_pdfs.py` exits 1 if the crawl finds fewer releases than
  `pdf/manifest.csv` lists, and raises if a download isn't a `%PDF` file.
- `TestSkippedLog.KNOWN_SKIPS` is an exact set, so any newly skipped
  release fails the tests. When fixing a format change, add a regression
  test to `TestFormatChanges`.

## Source format changes since launch (July 2026)
- **Archive pager (late 2026):** the "Last »" link lost `rel="last"` and its
  attributes were reordered. `download_pdfs.py` now follows `rel="next"`
  links (`find_next_page()`) instead of reading the last page up front.
- **Listing lag (November 2026 release):** the PDF was posted Dec 15 but
  the archive page still stopped at October on Dec 16. After the crawl,
  `add_unlisted_next_release()` tries the next month at the address the
  newest listed release's URL pattern gives, and keeps it only if it is a
  `%PDF` file. No guess is made when that URL doesn't name its month.
- **Zero differences as a dash (November 2026 release):** months the
  October board revision re-baselined print their difference as `$ -`
  instead of `$ 0`, so no row tokenized and the release was skipped.
  `NUMERIC_TOKEN_RE` accepts a bare `$-`/`-`, which `parse_number()`
  reads as 0. Regression test: `test_zero_difference_printed_as_dash`.
- **Month labels (October 2026 release):** `July1` became `July1,*` (the
  `*` footnote reads "Actual net receipts"). `ROW_RE` allows `[\d,*]{0,4}`
  after the month name.
- **Re-baseline releases are real data, not parse errors.** After a
  forecast board revision, the next release sets projected = actual for
  every elapsed month of the fiscal year, the newly reported month
  included, so every row's gap is 0. There are 16 such releases through
  2026-10, mostly October and February (board meeting months).
  `find_rebaselines()` detects them (every row |gap| < 0.01%).
  `build_monthly_chart()` then takes the pre-revision forecast from the
  latest earlier same-fiscal-year release's forecast-only row
  (`forecast_source = pre_revision`), or leaves it blank (`unavailable`).
  Only the 6 re-baselines from 2024-10 on are recoverable; forecast-only
  rows start with the 2024-02 release. The README section "Measuring the
  forecast gap" explains this for users. Keep `monthly_chart.csv` as the
  file the web app reads, so methodology stays in this repo.

## Key implementation notes

- **The target table's page position is not reliable.** It's a
  fiscal-year-to-date table that grows one row/month; depending on
  narrative length it can end entirely on page 1, straddle the page 1/2
  boundary, or start cleanly on page 2. `extract_monthly_rows()` scans the
  concatenated text of pages 1-2 by row pattern (month name + numeric
  columns), not by page/table index.

- **Units (thousands vs. full dollars) are not consistent across the
  archive and the footnote claiming "thousands" is not reliable** (it's
  glued to page-break artifacts on some PDFs, e.g. "Fiscal Year
  2024-20251"). `detect_scale()` uses magnitude instead: values under
  `SCALE_THRESHOLD` ($50M) are assumed to be printed in thousands.
  Confirmed transition point: full dollars through the January 2024
  release, thousands from February 2024 on.

- **Two column layouts exist for real data rows:** 8 columns (with
  Difference/%Difference) and 4 columns (Actual/Projected/CumActual/
  CumProjected only, no difference columns -- seen in several 2023-2026
  releases). `tokenize_row()` detects which; `process_pdf()` always
  computes `difference`/`percent_difference` itself from Actual - Projected
  rather than trusting the source's printed difference columns (redundant
  data, and one confirmed source transcription error lived in exactly
  those columns).

- **A third "row shape" (2 tokens) is a forecast-only placeholder** for a
  future month within the same fiscal year (no actual yet). Hitting one
  means real data has ended for this release. `scan_table()` then
  collects the rest of the run as forecast rows for
  `data/forecast_snapshots.csv`, keeping them only if they run unbroken
  through June and their cumulative column chains from the last real row
  (a footnote date like "September 12, 2016" also tokenizes as 2 numbers;
  the chain check rejects it). `extract_monthly_rows()` returns just the
  real rows. `TestForecastSnapshots` requires a full set of forecast rows
  for every release from 2024-02 on, so a format change there fails CI.

- **pdfplumber occasionally splits a digit group with a stray space**
  (e.g. `"$ 8 32,993"` for $832,993, or `"$ 1 ,633,602,268"` where the
  space lands right before the comma). `tokenize_row()` repairs this by
  merging a lone `$`/`-$`/`-` token into the next token, then merging a
  bare comma-less 1-3 digit fragment into an immediately following token
  that continues its comma group -- whether the split landed before a full
  `ddd,ddd` group or right before the comma itself. This is deliberately
  NOT a blanket regex over the raw line, because that also merges two
  separate, complete numbers whenever the first happens to end in a bare
  1-3 digit group (e.g. two adjacent columns "...,016 408,951,000..."
  would wrongly become one number). See the long comment in
  `tokenize_row()` if touching this. One file (2023-03) has a single
  number fragmented across 5+ tokens rather than 2 -- deliberately not
  special-cased (see README's coverage/gaps section) and left as a skip.

- **Validation, two layers:**
  1. Row count: a release reporting fiscal month N (July=1...June=12, see
     `FISCAL_POSITION`) must produce exactly N rows. This catches
     truncation -- e.g. a tokenization gap the scanner silently treated as
     "table ended" -- that a bare range check on the final CSV can't see.
     This check exists *because* an earlier version silently wrote a
     2-row table for a release that should have had 4 (2023-10, root
     cause below) with no error anywhere.
  2. `check_consistency()` requires `cumulative_actual[i] ==
     sum(actual[0..i])` (and the same for projected) within
     `CONSISTENCY_TOLERANCE` ($25,000, chosen to clear the state's own
     rounding noise -- observed up to ~$8,000 -- while still catching a
     confirmed ~$200,000,000 digit-drop error found in the Sept/Oct 2017
     releases).
  Any PDF failing either check is skipped, not partially written.

- **Pre-2021 July releases never carry this table** -- a single month has
  nothing to accumulate, so those releases show a by-tax-type breakdown
  instead. This is expected and not a bug; those releases are correctly
  skipped (July's figures still enter the dataset via the following
  August release, which always includes a July row). From 2021 on, July
  releases do carry the table (1 real row) and parse normally -- don't
  assume all July releases are skipped when reasoning about coverage.
  Forecast-only placeholder rows for future months appear only from the
  February 2024 release on; earlier tables stop at the report month.

- `download_pdfs.py` filters archive links by **title text** ("General
  Fund Receipts"), not URL path -- the site has published the same kind of
  release under at least two different path conventions in the same year
  (e.g. some 2022-2023 releases live at `/sites/default/files/doc/...`
  instead of the usual `/sites/default/files/doc/news-release/gen-fund/
  YYYY/...`). Filtering by path alone silently drops real releases.

## Output
CSV written to: `data/nebraska_general_fund_receipts.csv`
Skip log: `data/skipped_pdfs.csv`
Download manifest: `pdf/manifest.csv`
