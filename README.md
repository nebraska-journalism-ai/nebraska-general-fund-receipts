# Nebraska General Fund Receipts

Every month, the Nebraska Department of Revenue publishes a "General Fund
Receipts" news release PDF comparing actual tax receipts to what was
forecast. The state does not publish this as structured data anywhere --
each release is a standalone PDF, and there is no historical archive of the
figures in a form you could chart. This repo downloads every release it can
find and extracts the actual-vs-projected table into one long-format CSV.

**Source:** https://revenue.nebraska.gov/about/news-releases/general-fund-receipts-news-releases
**Update frequency:** Monthly, automatically (a new release typically appears around the 13th-15th, reporting the prior month)

## Usage

```bash
pip install -r requirements.txt
python download_pdfs.py   # crawls the archive, saves new PDFs to pdf/
python parse_gfr.py       # (re)parses every PDF in pdf/, writes the CSVs in data/
pytest test_parse_gfr.py  # checks the output
```

`download_pdfs.py` only downloads releases that aren't already in `pdf/`.
`parse_gfr.py` re-parses the entire `pdf/` folder and rewrites the CSV from
scratch every run, so it's always reproducible directly from the source
PDFs -- there's no incremental/append state to get out of sync. Dependency
versions are pinned in `requirements.txt` for the same reason: a different
PDF text-extraction library version could change historical rows.

## Automatic updates

A GitHub Actions workflow (`.github/workflows/update.yml`) runs daily from
the 13th through the 25th of each month. Each run downloads any new
release, re-parses everything, runs the tests, and commits the new PDF and
updated CSV if something changed. Runs that find nothing new commit nothing.
You can also start a run by hand from the repo's **Actions** tab
("Update General Fund Receipts" > "Run workflow").

The workflow is built to **fail rather than publish questionable data**. A
failed run commits nothing and GitHub sends a failure email. A run fails if:

- **The crawl finds fewer releases than `pdf/manifest.csv` already lists.**
  The archive only grows, so this means the state's website changed its
  listing page and `download_pdfs.py` needs updating. This has already
  happened once: a late-2026 redesign changed the pager markup.
- **A new release appears in `data/skipped_pdfs.csv`.** The parser couldn't
  read it, almost always because the release format changed. This has
  happened before too: in October 2026 the month labels gained an extra
  footnote marker (`July1,*`). Open the new PDF, compare it with the notes
  in `CLAUDE.md`, and adjust `parse_gfr.py`. If it can't be parsed and
  should be skipped permanently, add it to `KNOWN_SKIPS` in
  `test_parse_gfr.py` and document it under "Coverage and gaps" below.
- **A new release's future-month forecast rows didn't parse.** Every
  release since February 2024 prints the forecast for the rest of the
  fiscal year, and the tests require a complete, consistent set of those
  rows (see `data/forecast_snapshots.csv` below). If a release changes how
  it prints them, the run fails even though its actuals parsed fine,
  because without those rows the next re-baseline month can't be charted
  correctly. The failing test (`TestForecastSnapshots`) names the release.
- **Re-parsing changed or removed an existing row** in
  `data/nebraska_general_fund_receipts.csv` or
  `data/forecast_snapshots.csv`. Releases only ever add rows to those
  files, so this points at a code or dependency change, not new data.
  (`data/monthly_chart.csv` is derived from them and can change
  legitimately, so it isn't checked this way.)
- **The state's site is unreachable, or a "PDF" link returns something
  that isn't a PDF.** Usually transient; re-run the workflow later.

To fix a failure: reproduce it locally with the three commands under Usage,
fix it, commit, then re-run the workflow from the Actions tab to confirm.

Two GitHub behaviors to know about:

- Failure emails for scheduled runs go to **the person who last edited the
  `cron:` line** in the workflow file, not to everyone on the repo. After
  the repo changes hands, have the new maintainer make a trivial edit to
  that line (or its comment) so the alerts reach them.
- The workflow pushes with the built-in `GITHUB_TOKEN` and needs write
  access. Some organizations cap that token at read-only (Settings >
  Actions > General > Workflow permissions). After a transfer, check that
  setting. A manual run with no new release won't reveal the problem; the
  first month with a new release will.
- GitHub may automatically disable scheduled workflows in public repos
  with no activity for 60 days. The bot's monthly commits normally count
  as activity. If the state stops publishing, or the job fails for two
  months running, re-enable the workflow from the Actions tab.

## Output files

All dollar figures are full dollars (not thousands), regardless of how the
source PDF printed them. All three files are rebuilt from the PDFs on every
run.

| File | One row per | Use it for |
|---|---|---|
| `data/monthly_chart.csv` | Calendar month | **Charting actual vs. forecast.** Start here. |
| `data/nebraska_general_fund_receipts.csv` | Release x month reported in it | Every figure as printed, and how each month's figures were revised from release to release |
| `data/forecast_snapshots.csv` | Release x month *not yet* reported | The forecast for the rest of the fiscal year as of each release (February 2024 on) |

### `data/monthly_chart.csv`

One row per month from July 2016 on: the actual receipts, and the forecast
that month was held to before it was reported. This is the file to chart.
It handles the re-baseline problem described under
[Measuring the forecast gap](#measuring-the-forecast-gap-watch-for-re-baseline-releases)
so you don't have to.

| Field | Description |
|---|---|
| `month` | `YYYY-MM` |
| `fiscal_year`, `data_year`, `data_month`, `data_month_name` | As in the main CSV |
| `actual_net_receipts` | From the most recent release that reports the month. Actuals are very stable: as of October 2026 only 3 of 124 months ever changed between releases, by $2,000 or less. |
| `forecast_net_receipts` | The forecast for the month before it was reported. **Blank when unavailable** (see `forecast_source`). Draw a break in the line there rather than filling it in. |
| `difference`, `percent_difference` | `actual - forecast`, and that as a percent of forecast. Blank when the forecast is. |
| `forecast_source` | `reported`: the projected figure from the first release that reports the month (the normal case). `pre_revision`: the month was first reported in a re-baseline release, so its printed projection was reset to equal the actual; this is instead the forecast printed for it in the most recent earlier release of the same fiscal year. `unavailable`: first reported in a re-baseline release, and no earlier release printed a forecast for it. |
| `first_reported_in_rebaseline` | `true` if the first release reporting this month was a re-baseline. Useful for marking forecast revisions on a chart. |
| `first_release` | First release (`YYYY-MM`) that reports this month. Usually the month itself; later when that month's release is missing from the archive or was skipped. |
| `forecast_release` | Release the forecast came from (blank if unavailable) |
| `actual_release` | Release the actual came from |

As of the October 2026 release: 103 months `reported`, 6 `pre_revision`
(October 2024, February 2025, April 2025, October 2025, February 2026,
October 2026), and 15 `unavailable`. Ten of the unavailable months are the
re-baseline months before October 2024, when releases didn't print future
months. The other five (July-September 2017, September 2022, March 2023)
are months whose own release is missing from the archive or was skipped,
so their earliest available figures come from a re-baseline release.

**Describing the `pre_revision` figures:** they measure the miss against
the forecast in force *before* the forecasting board revised it. The
state's own releases show those months at 0%, which is accurate under the
state's method: the comparison is against the revised forecast. Neither
figure is wrong; they answer different questions.

### `data/nebraska_general_fund_receipts.csv`

One row per (release, fiscal-month) pair. Each release re-prints a running
fiscal-year-to-date table (July through the report month), so a given
calendar month shows up in *every* release from when it's first reported
through the end of that fiscal year -- which is what lets you track
revisions to a month's figures over time (the state does sometimes revise
its own forecast, and occasionally its reported actuals, without saying so
in the narrative text).

| Field | Description |
|---|---|
| `release_year`, `release_month` | Which PDF this row came from (the release date's subject month, e.g. the "June 2025" release) |
| `fiscal_year` | e.g. `2024-2025` (Nebraska's fiscal year runs July-June) |
| `data_year`, `data_month`, `data_month_name` | The calendar month this row's figures describe |
| `actual_net_receipts` | Actual net General Fund receipts for `data_month`, in dollars |
| `projected_net_receipts` | Forecast net receipts for `data_month`, in dollars |
| `difference` | `actual - projected` (computed by this script, not read from the PDF -- see Methodology) |
| `percent_difference` | `difference / projected * 100` |
| `cumulative_actual_net_receipts` | Actual net receipts, fiscal-year-to-date through `data_month` |
| `cumulative_projected_net_receipts` | Forecast net receipts, fiscal-year-to-date through `data_month` |
| `cumulative_difference`, `cumulative_percent_difference` | Same as above, computed on the cumulative columns |
| `units_scale_factor` | `1` or `1000` -- whether this PDF printed the table in full dollars or thousands (see Methodology). Already applied to all dollar columns above; kept for transparency. |
| `source_pdf` | Which file in `pdf/` this row was extracted from |

### `data/forecast_snapshots.csv`

From the February 2024 release on, each release's table also prints the
forecast for every remaining month of the fiscal year (projected figures,
no actual yet). This file keeps those rows: one per (release, future month).
Releases before February 2024 didn't print them, so the file starts there.
Comparing the same month across releases shows how its forecast moved, and
these rows are where `monthly_chart.csv` gets its `pre_revision` forecasts.

| Field | Description |
|---|---|
| `release_year`, `release_month` | Which PDF this row came from |
| `fiscal_year`, `data_year`, `data_month`, `data_month_name` | The future month this forecast is for |
| `projected_net_receipts` | Forecast for that month, as of this release |
| `cumulative_projected_net_receipts` | Forecast fiscal-year-to-date through that month, as of this release |
| `units_scale_factor`, `source_pdf` | As in the main CSV |

Each release's rows are checked before being kept: they must run without a
gap through June, and each cumulative figure must equal the previous one
plus that month's forecast. A release whose rows fail is written with no
forecast rows, and a test flags it.

### Measuring the forecast gap: watch for re-baseline releases

After the Nebraska Economic Forecasting Advisory Board revises its forecast,
the next release usually **resets every month reported so far that fiscal
year, including the month being newly reported, so that projected equals
actual.** In those releases the gap is exactly 0 for every elapsed month,
and so is the cumulative gap. That zero comes from the reset; it doesn't
mean the forecast was hit.

For example, the September 2026 release reported August 2026 at +1.18%. The
October 2026 release, issued after the board's Oct. 30 revision, shows
July, August, September, and October 2026 all at 0.

As of the October 2026 release, 16 releases are re-baselines (`source_pdf`):
2016-10, 2017-02, 2017-10, 2019-02, 2021-10, 2022-02, 2022-10, 2023-04,
2023-10, 2024-02, 2024-10, 2025-02, 2025-04, 2025-10, 2026-02, 2026-10.
You can spot them in the data as releases where every row's
`percent_difference` is 0.

**`monthly_chart.csv` already accounts for this.** If you work from the
main CSV instead:

- **Use each month's first-reported row** (where `data_year`/`data_month`
  equal `release_year`/`release_month`), **except for months first reported
  in a re-baseline release.** For the six re-baselines from October 2024
  on, the pre-revision forecast is in `forecast_snapshots.csv` (e.g.
  October 2026's comes from the September 2026 release). For the ten
  earlier re-baselines, releases didn't print future months, so the
  pre-revision forecast isn't in any release in this archive.
- **Don't use the latest release's figures for past months.** After a
  re-baseline they're all 0.
- **Cumulative columns restart at each re-baseline.** After one, the
  cumulative gap only measures months since the revision.
- **A forecast can also change without a full re-baseline.** For example,
  releases from February through May 2024 forecast June 2024 at $588.6
  million; the June 2024 release compared June against $735.0 million.
  `monthly_chart.csv` uses the figure the state compared against when it
  first reported the month.

## Methodology and known quirks

This was not a simple "grab the first table on page 2" extraction, because
the source PDFs are not that consistent. Worth knowing before you build on
this data:

- **Units are not consistent across the archive.** Recent PDFs (Feb 2024
  onward) print the table in thousands of dollars; PDFs from Aug 2016
  through Jan 2024 print full dollars, despite some of them carrying a
  footnote claiming otherwise. This script detects scale per PDF from
  magnitude (a printed value under $50M is assumed to be thousands) rather
  than trusting the footnote text, and records which applied in
  `units_scale_factor`.
- **The table's position on the page drifts.** It's a fiscal-year-to-date
  table that grows by one row a month, so depending on how much narrative
  text precedes it, it can start on page 1, spill from page 1 into page 2,
  or start cleanly at the top of page 2. This script finds it by row
  pattern (month name + numeric columns) across the concatenated text of
  pages 1-2, not by page position.
- **The table has appeared in at least two column layouts.** Most releases
  print 8 columns (Actual, Projected, Difference, % Difference, and the
  same four cumulative). Several releases in 2023-2026 print only 4
  (Actual, Projected, Cumulative Actual, Cumulative Projected), typically
  when the forecast board had just revised the estimate mid-cycle. Since
  Difference and % Difference are always exactly derivable from
  Actual - Projected, this script **never uses the source's printed
  difference columns** -- it always computes them itself, from whichever
  layout is present. This also means a real transcription error found in
  one PDF (a dropped digit in a printed cumulative-projected figure) has no
  way to corrupt the output, since that column isn't trusted in the first
  place.
- **Months after the report month appear as forecast-only rows** (2 bare
  numbers: Projected and Cumulative Projected, no Actual yet, since they
  haven't happened), from the February 2024 release on. They're kept out
  of the main CSV and written to `data/forecast_snapshots.csv`.
- **Validation:** a release reporting on fiscal month N must produce
  exactly N rows (July=1 ... June=12) -- fewer means the row scanner
  stopped early, which is treated as truncation, not a shorter table.
  Separately, `cumulative_actual[month]` must equal the running sum of
  `actual` through that month (and the same for projected), within a small
  tolerance for the state's own rounding noise (the PDFs say "totals may
  not add up due to rounding"). Any PDF that fails either check is skipped
  rather than risk publishing a silently wrong or partial table -- see
  `data/skipped_pdfs.csv`.

## Coverage and gaps

- Archive goes back to August 2016 (July 2016 data). As of the October
  2026 release, 122 releases had been found and downloaded, and 114 were
  parsed into 763 rows. The automatic updates add to these counts each
  month.
- The archive listing shows June and July 2022 twice, under two different
  URLs (the second ending in `_0`). Both pairs were checked: the files are
  byte-for-byte identical, so the crawler keeps the first.
- **Pre-2021 July releases are skipped (2016-07, 2017-07, 2018-07,
  2019-07, 2020-07).** A single month has nothing to accumulate, so those
  releases only show a by-tax-type breakdown instead of the month-row
  table this script targets. No data is actually lost: each July figure
  reappears (and is captured) in that year's August release, which always
  includes a July row. From 2021 onward, July releases do carry the table
  (one real row for July) and parse normally. Releases from February 2024
  on also print the rest of the fiscal year as forecast-only placeholder
  rows; earlier releases stop at the report month.
- **Two releases -- `2017-08.pdf` and `2017-09.pdf` (August and September
  2017 data) -- are skipped**: pdfplumber extracts a cumulative-projected
  figure from these two PDFs about $200,000,000 short of what it should be
  (caught by the consistency check above). The same underlying July figure
  extracts correctly from every later release (October 2017 onward), so
  this looks like an extraction artifact specific to these two files
  rather than the state having published a wrong number -- and either way,
  FY2017-18's July/August/September actuals are still in the dataset via
  the October 2017 release; only these two releases' own snapshots are
  missing from the revision history.
- **One release, `2023-03.pdf` (March 2023 data), is skipped**: one number
  in its January row is fragmented across 5+ tokens by pdfplumber (e.g.
  `'3', ',', '6', '7', '5,904,000'` for what should read as
  `3,675,904,000`) -- a one-off, more severe case of the stray-space issue
  described above. Repairing arbitrary N-way fragmentation generically
  risks wrongly merging separate, legitimate numbers elsewhere in the
  archive, so this single file is skipped rather than special-cased.
  March 2023's own figures still appear in the dataset via the April, May,
  and June 2023 releases.
- **September and November 2022** releases were not found in the archive
  listing at all -- they appear to be genuinely missing from the state's
  site, not a scraping gap. September 2022's figures are still captured
  via the October 2022 release, and November 2022's via the December 2022
  release.
- See `data/skipped_pdfs.csv` for the full list with reasons, and
  `pdf/manifest.csv` for every release the crawler found (title, source
  URL, local filename).

## Testing

```bash
pytest test_parse_gfr.py -v
```

## Repo layout

- `download_pdfs.py` -- crawls the paginated archive listing (by link text,
  since the site has used at least two different URL path conventions for
  the same kind of release over the years) and downloads every PDF into
  `pdf/`, named `YYYY-MM.pdf` by the calendar month it reports on.
- `parse_gfr.py` -- parses every PDF in `pdf/` and writes the three CSVs
  described under Output files.
- `pdf/manifest.csv` -- crawler output: every release found, its title,
  source URL, and local filename.
- `data/skipped_pdfs.csv` -- every PDF the parser couldn't extract, with a
  reason.

## License

The code in this repo (the download/parse scripts and tests) is MIT
licensed -- see `LICENSE`. The data itself is a matter of public record,
published by a state government agency; facts and figures aren't subject
to copyright, so the CSV and the archived source PDFs carry no additional
restriction beyond that.
