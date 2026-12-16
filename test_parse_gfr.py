"""
Tests for parse_gfr.py
Run: pytest test_parse_gfr.py -v

This project doesn't fit the usual single-PDF-roster test shape: it parses
~100+ PDFs across three format eras into one long-format CSV. Tests are
organized as (1) unit tests for the tricky parsing primitives -- especially
the digit-spacing repair logic, which has a real failure mode of merging
two separate legitimate numbers -- and (2) integration tests against the
actual CSV the parser produces from everything in pdf/.
"""

import csv
import re
from pathlib import Path

import pytest

from parse_gfr import (
    CONSISTENCY_TOLERANCE,
    check_consistency,
    detect_scale,
    extract_monthly_rows,
    parse_number,
    scan_table,
    tokenize_row,
)

PDF_DIR = Path(__file__).parent / "pdf"
CSV_PATH = Path(__file__).parent / "data" / "nebraska_general_fund_receipts.csv"
SKIPPED_PATH = Path(__file__).parent / "data" / "skipped_pdfs.csv"
FORECASTS_PATH = Path(__file__).parent / "data" / "forecast_snapshots.csv"
CHART_PATH = Path(__file__).parent / "data" / "monthly_chart.csv"

EXPECTED_COLUMNS = [
    "release_year", "release_month", "fiscal_year", "data_year", "data_month",
    "data_month_name", "actual_net_receipts", "projected_net_receipts",
    "difference", "percent_difference", "cumulative_actual_net_receipts",
    "cumulative_projected_net_receipts", "cumulative_difference",
    "cumulative_percent_difference", "units_scale_factor", "source_pdf",
]


@pytest.fixture(scope="module")
def rows():
    assert CSV_PATH.exists(), "Run `python parse_gfr.py` before testing"
    with open(CSV_PATH, newline="") as f:
        return list(csv.DictReader(f))


# ---------------------------------------------------------------------------
# Unit tests: tokenize_row / parse_number
# ---------------------------------------------------------------------------

class TestTokenizeRow:
    """These strings are taken directly from real PDFs encountered during
    development (see CLAUDE.md). Each one previously broke a naive
    approach; they stay here as regression tests."""

    def test_clean_8column_row_no_repair_needed(self):
        rest = "410,484,016 408,951,000 1,533,016 0.4 645,069,230 662,717,000 -17,647,770 -2.7"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert tokens == [
            "410,484,016", "408,951,000", "1,533,016", "0.4",
            "645,069,230", "662,717,000", "-17,647,770", "-2.7",
        ]

    def test_does_not_merge_two_separate_complete_numbers(self):
        """The original bug: a blanket space-collapsing regex merged the
        tail of one column ('...,016') into the head of the next
        ('408,951,000'), destroying two good numbers. Confirms the fix."""
        rest = "410,484,016 408,951,000 1,533,016 0.4 645,069,230 662,717,000 -17,647,770 -2.7"
        tokens, _ = tokenize_row(rest)
        values = [parse_number(t) for t in tokens]
        assert values[0] == 410484016
        assert values[1] == 408951000

    def test_repairs_stray_space_after_dollar_sign(self):
        rest = "$ 306,436 $ 306,436 $0 0.0% $ 3 06,436 $ 306,436 $0 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert [parse_number(t) for t in tokens] == [
            306436, 306436, 0, 0.0, 306436, 306436, 0, 0.0,
        ]

    def test_repairs_stray_space_mid_digit_group(self):
        rest = "$ 526,557 $ 526,558 -$1 0.0% $ 8 32,993 $ 832,994 -$1 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        values = [parse_number(t) for t in tokens]
        assert values[4] == 832993

    def test_does_not_mangle_legitimate_short_field(self):
        """'$0 0.0%' must survive untouched -- '0' followed by '0.0%' has
        no comma-group continuation, so no merge should be attempted."""
        rest = "$0 0.0% $0 0.0% $0 0.0% $0 0.0%"
        tokens, layout = tokenize_row(rest)
        assert layout == "diff"
        assert [parse_number(t) for t in tokens] == [0, 0.0, 0, 0.0, 0, 0.0, 0, 0.0]

    def test_4column_layout_detected(self):
        rest = "$320,430,026 $320,435,000 $320,430,026 $320,435,000"
        tokens, layout = tokenize_row(rest)
        assert layout == "nodiff"
        assert len(tokens) == 4

    def test_2column_forecast_placeholder_detected(self):
        rest = "$ 498,011 $ 3,892,559"
        tokens, layout = tokenize_row(rest)
        assert layout == "forecast_only"

    def test_repairs_stray_space_before_comma(self):
        """Regression test: a real bug shipped where a split landing right
        before the comma (rather than mid-digit-group) fell through every
        merge rule, returned None, and silently truncated the table for
        the release this came from (2023-10, September row) -- the
        release wasn't even flagged as skipped until a row-count check
        was added. See TestCSVOutput for that check."""
        rest = "$ 673,137,658 $ 673,137,658 $ 1 ,633,602,268 $ 1,633,602,268"
        tokens, layout = tokenize_row(rest)
        assert layout == "nodiff"
        assert [parse_number(t) for t in tokens] == [
            673137658, 673137658, 1633602268, 1633602268,
        ]

    def test_unparseable_row_returns_none(self):
        rest = "Tax Refunds: Tax refunds for July were $59 million, which is 13.1% below forecast."
        tokens, layout = tokenize_row(rest)
        assert tokens is None
        assert layout is None


class TestParseNumber:
    @pytest.mark.parametrize("tok,expected", [
        ("$306,436", 306436),
        ("-$82,308", -82308),
        ("$0", 0),
        ("0.0%", 0.0),
        ("-14.4%", -14.4),
        ("(3,547,906)", -3547906),
        ("-2.7", -2.7),
    ])
    def test_values(self, tok, expected):
        assert parse_number(tok) == expected


# ---------------------------------------------------------------------------
# Unit tests: consistency check (the guard against digit-drop errors)
# ---------------------------------------------------------------------------

class TestCheckConsistency:
    def test_clean_table_has_no_problems(self):
        table = [
            ("July", 100, 100, 100, 100),
            ("August", 200, 190, 300, 290),
        ]
        assert check_consistency(table) == []

    def test_detects_dropped_digit(self):
        """Reproduces the confirmed real-world error: July's cumulative
        projected printed as 75,531,943 instead of 275,531,943."""
        table = [("July", 267909749, 275531943, 267909749, 75531943)]
        problems = check_consistency(table)
        assert any("cumulative_projected" in p for p in problems)

    def test_tolerates_small_rounding_noise(self):
        """The state's own footnote: 'totals may not add up due to
        rounding'. Observed noise in the archive runs up to ~$8,000 on
        multi-billion-dollar cumulative totals."""
        table = [("July", 4_000_000_000, 4_000_000_000, 4_000_000_000, 4_000_000_000 - (CONSISTENCY_TOLERANCE - 1))]
        assert check_consistency(table) == []


# ---------------------------------------------------------------------------
# Integration tests against the real archive in pdf/
# ---------------------------------------------------------------------------

class TestKnownPdf:
    """Spot-check a specific, stable release against values read directly
    from the PDF during development."""

    PDF = PDF_DIR / "2025-06.pdf"

    def test_pdf_present(self):
        assert self.PDF.exists(), "Expected pdf/2025-06.pdf -- run download_pdfs.py"

    def test_july_row_matches_known_values(self):
        import pdfplumber
        with pdfplumber.open(self.PDF) as pdf:
            text = "\n".join(p.extract_text() for p in pdf.pages[:2] if p.extract_text())
        table = extract_monthly_rows(text)
        assert table[0][0] == "July"
        scale = detect_scale(table)
        assert scale == 1000.0
        _, actual, projected, cum_actual, cum_projected = table[0]
        assert actual * scale == 306_436_000
        assert projected * scale == 306_436_000

    def test_full_table_is_12_months(self):
        import pdfplumber
        with pdfplumber.open(self.PDF) as pdf:
            text = "\n".join(p.extract_text() for p in pdf.pages[:2] if p.extract_text())
        table = extract_monthly_rows(text)
        assert len(table) == 12
        assert [m for m, *_ in table][0] == "July"
        assert [m for m, *_ in table][-1] == "June"


class TestRowCountValidation:
    """A mid-year release must produce exactly as many rows as its position
    in the fiscal year. This is the check that caught a real truncation bug
    (2023-10 was silently written with 2 rows instead of 4 before the
    tokenizer fix above) -- a bare range check on the final CSV can't see a
    single release short a row or two."""

    def test_2023_10_has_all_4_months(self):
        import pdfplumber
        from parse_gfr import process_pdf
        pdf_path = PDF_DIR / "2023-10.pdf"
        assert pdf_path.exists()
        rows, reason, _ = process_pdf(pdf_path, 2023, 10)
        assert reason is None, f"2023-10.pdf was skipped: {reason}"
        assert len(rows) == 4
        assert [r["data_month_name"] for r in rows] == ["July", "August", "September", "October"]

    def test_every_parsed_row_count_matches_fiscal_position(self, rows):
        from collections import Counter
        from parse_gfr import FISCAL_POSITION
        counts = Counter((r["source_pdf"], int(r["release_month"])) for r in rows)
        for (source_pdf, release_month), n in counts.items():
            assert n == FISCAL_POSITION[release_month], (
                f"{source_pdf}: got {n} rows, expected {FISCAL_POSITION[release_month]}"
            )


# ---------------------------------------------------------------------------
# CSV output tests
# ---------------------------------------------------------------------------

class TestCSVOutput:
    def test_csv_exists_and_nonempty(self):
        assert CSV_PATH.exists()
        assert CSV_PATH.stat().st_size > 0

    def test_expected_columns(self, rows):
        assert list(rows[0].keys()) == EXPECTED_COLUMNS

    def test_row_count_in_expected_range(self, rows):
        # 111 source PDFs successfully parsed as of last full run, averaging
        # ~6-7 fiscal months each (fewer early in a fiscal year, up to 12
        # near June) -- generous band to tolerate future archive growth.
        assert 500 <= len(rows) <= 2000

    def test_units_scale_factor_is_only_1_or_1000(self, rows):
        scales = {row["units_scale_factor"] for row in rows}
        assert scales <= {"1.0", "1000.0"}

    def test_no_exact_duplicate_rows(self, rows):
        seen = set()
        for row in rows:
            key = (row["source_pdf"], row["data_year"], row["data_month"])
            assert key not in seen, f"Duplicate row for {key}"
            seen.add(key)

    def test_dollar_fields_are_numeric(self, rows):
        numeric_fields = [
            "actual_net_receipts", "projected_net_receipts", "difference",
            "percent_difference", "cumulative_actual_net_receipts",
            "cumulative_projected_net_receipts", "cumulative_difference",
            "cumulative_percent_difference",
        ]
        for field in numeric_fields:
            bad = [row[field] for row in rows[:50] if not re.match(r"^-?\d+(\.\d+)?$", row[field])]
            assert not bad, f"Non-numeric values in {field}: {bad[:5]}"

    def test_actual_receipts_in_sane_dollar_range(self, rows):
        """Nebraska's monthly General Fund net receipts have historically
        run roughly $150M-$1.3B. A units-scaling bug would put these off
        by 1000x in one direction or the other."""
        for row in rows:
            val = float(row["actual_net_receipts"])
            assert 50_000_000 <= val <= 2_000_000_000, (
                f"{row['source_pdf']} {row['data_month_name']} {row['data_year']}: "
                f"actual_net_receipts={val} looks unscaled or corrupted"
            )

    def test_cumulative_never_exceeds_15_billion(self, rows):
        for row in rows:
            val = float(row["cumulative_actual_net_receipts"])
            assert val <= 15_000_000_000, (
                f"{row['source_pdf']}: cumulative_actual_net_receipts={val} implausibly large"
            )

    def test_fiscal_year_format(self, rows):
        pattern = re.compile(r"^\d{4}-\d{4}$")
        bad = [row["fiscal_year"] for row in rows if not pattern.match(row["fiscal_year"])]
        assert not bad, f"Malformed fiscal_year values: {bad[:5]}"

    def test_data_month_in_valid_range(self, rows):
        bad = [row["data_month"] for row in rows if not (1 <= int(row["data_month"]) <= 12)]
        assert not bad

    def test_revision_tracking_example(self, rows):
        """July 2024's projected figure is known (from manual inspection)
        to have been revised between the Sept 2024 and Oct 2024 releases,
        while the actual figure stayed fixed -- confirms revisions really
        do show up as distinct rows rather than being silently overwritten."""
        july_2024 = [r for r in rows if r["data_year"] == "2024" and r["data_month"] == "7"]
        assert len(july_2024) >= 2, "Expected July 2024 to appear in multiple releases"
        projected_values = {r["projected_net_receipts"] for r in july_2024}
        assert len(projected_values) >= 2, "Expected at least one revision to July 2024's projected figure"
        actual_values = {r["actual_net_receipts"] for r in july_2024}
        assert len(actual_values) == 1, "July 2024's actual figure should not have been revised"


# ---------------------------------------------------------------------------
# Skip log sanity
# ---------------------------------------------------------------------------

class TestSkippedLog:
    def test_skipped_log_exists(self):
        assert SKIPPED_PATH.exists()

    # Every skip is explained in README's "Coverage and gaps" section. This
    # is an exact set on purpose: when the scheduled workflow downloads a
    # new release the parser can't read (a format change), this test fails
    # the run and nothing gets committed, so a person looks at it instead of
    # a gap appearing quietly in the published data.
    KNOWN_SKIPS = {
        "2016-07.pdf", "2017-07.pdf", "2018-07.pdf", "2019-07.pdf",
        "2020-07.pdf",                  # pre-2021 July releases: no table
        "2017-08.pdf", "2017-09.pdf",   # cumulative-projected digit drop
        "2023-03.pdf",                  # number fragmented across 5+ tokens
    }

    def test_skips_are_exactly_the_known_set(self):
        with open(SKIPPED_PATH, newline="") as f:
            skipped = {row["file"] for row in csv.DictReader(f)}
        new = skipped - self.KNOWN_SKIPS
        assert not new, (
            f"New PDF(s) the parser couldn't read: {sorted(new)}. Probably a "
            "format change in the source release -- see data/skipped_pdfs.csv "
            "for the reason."
        )
        fixed = self.KNOWN_SKIPS - skipped
        assert not fixed, (
            f"Previously skipped PDF(s) now parse: {sorted(fixed)}. If that's "
            "intended, update KNOWN_SKIPS and README's coverage section."
        )


class TestFormatChanges:
    """Regression tests for source-format changes found after launch."""

    def test_month_label_with_footnote_markers(self):
        """From the October 2026 release on, month labels read 'July1,*'
        (two footnote markers), not just 'July1'."""
        from parse_gfr import ROW_RE
        m = ROW_RE.match("July1,* $ 373,255 $ 373,255 $ 373,255 $ 3 73,255")
        assert m and m.group("month") == "July"
        tokens, layout = tokenize_row(m.group("rest"))
        assert layout == "nodiff"
        assert [parse_number(t) for t in tokens] == [373255] * 4

    def test_zero_difference_printed_as_dash(self):
        """November 2026 release: months the October revision re-baselined
        print their zero difference as '$ -', not '$ 0'."""
        text = (
            "July1,* $ 373,255 $ 373,255 $ - 0.0% $ 373,255 $ 373,255 $ - 0.0%\n"
            "August1,* $ 652,994 $ 652,994 $ - 0.0% $ 1,026,249 $ 1,026,249 $ - 0.0%\n"
            "September1,* $ 683,155 $ 683,155 $ - 0.0% $ 1,709,404 $ 1,709,404 $ - 0.0%\n"
            "October1,* $ 328,512 $ 328,512 $ - 0.0% $ 2,037,916 $ 2,037,916 $ - 0.0%\n"
            "November1 $ 611,699 $ 602,736 $ 8,963 1.5% $ 2,649,616 $ 2,640,652 $ 8,964 0.3%\n"
            "December1 $ 862,415 $ 3,503,067\n"
        )
        rows = extract_monthly_rows(text)
        assert [r[0] for r in rows] == ["July", "August", "September", "October", "November"]
        assert rows[-1][1:] == (611699, 602736, 2649616, 2640652)

    def test_prose_starting_with_month_is_not_a_row(self):
        text = "July, the board met and revised the forecast upward by $23 million."
        assert extract_monthly_rows(text) == []

    def test_pager_next_link_current_markup(self):
        """Late-2026 site redesign: no rel="last", attributes reordered."""
        from download_pdfs import find_next_page
        html = '<a href="?page=3" title="Go to next page" rel="next" class="page-link">'
        assert find_next_page(html) == 3

    def test_pager_next_link_original_markup(self):
        from download_pdfs import find_next_page
        html = '<a href="?page=1" title="Go to next page" rel="next">'
        assert find_next_page(html) == 1

    def test_pager_last_page_has_no_next(self):
        from download_pdfs import find_next_page
        html = '<a href="?page=0" title="Go to first page">« First</a>'
        assert find_next_page(html) is None


# ---------------------------------------------------------------------------
# Forecast-only rows and the chart-ready monthly series
# ---------------------------------------------------------------------------

def _read(path):
    assert path.exists(), "Run `python parse_gfr.py` before testing"
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# Two real months then the rest of the fiscal year as forecast-only rows,
# in thousands, shaped like the February 2024+ releases.
SYNTHETIC_TABLE = """Fiscal Year 2026-20271
July1 $ 100 $ 90 $ 100 $ 90
August1 $ 200 $ 210 $ 300 $ 300
September1 $ 50 $ 350
October1 $ 50 $ 400
November1 $ 50 $ 450
December1 $ 50 $ 500
January1 $ 50 $ 550
February1 $ 50 $ 600
March1 $ 50 $ 650
April1 $ 50 $ 700
May1 $ 50 $ 750
June1 $ 50 $ 800
"""


class TestScanTable:
    def test_forecast_rows_follow_real_rows(self):
        rows, forecasts = scan_table(SYNTHETIC_TABLE)
        assert [r[0] for r in rows] == ["July", "August"]
        assert [f[0] for f in forecasts][0] == "September"
        assert len(forecasts) == 10
        assert forecasts[-1] == ("June", 50.0, 800.0)

    def test_broken_cumulative_chain_drops_all_forecasts(self):
        text = SYNTHETIC_TABLE.replace("$ 50 $ 650", "$ 50 $ 99,650")  # off by > tolerance
        rows, forecasts = scan_table(text)
        assert len(rows) == 2 and forecasts == []

    def test_incomplete_forecast_run_drops_all_forecasts(self):
        text = SYNTHETIC_TABLE.replace("June1 $ 50 $ 800\n", "")
        assert scan_table(text)[1] == []

    def test_footnote_date_is_not_a_forecast(self):
        """Pre-2024 releases have no forecast rows, but a footnote date like
        'September 12, 2016' tokenizes as two numbers."""
        text = ("July $234,585,213 $253,766,000 $234,585,213 $253,766,000\n"
                "August $410,484,016 $408,951,000 $645,069,229 $662,717,000\n"
                "September 12, 2016\n")
        rows, forecasts = scan_table(text)
        assert len(rows) == 2 and forecasts == []


class TestForecastSnapshots:
    def test_every_release_from_feb_2024_has_full_remaining_year(self, rows):
        from parse_gfr import FISCAL_POSITION
        forecasts = _read(FORECASTS_PATH)
        counts = {}
        for f in forecasts:
            k = (int(f["release_year"]), int(f["release_month"]))
            counts[k] = counts.get(k, 0) + 1
        releases = {(int(r["release_year"]), int(r["release_month"])) for r in rows}
        for k in releases:
            expected = 12 - FISCAL_POSITION[k[1]] if k >= (2024, 2) else 0
            assert counts.get(k, 0) == expected, (
                f"{k[0]}-{k[1]:02d}: {counts.get(k, 0)} forecast rows, expected "
                f"{expected}. The forecast-row format may have changed."
            )

    def test_forecast_months_are_after_the_release_month(self):
        for f in _read(FORECASTS_PATH):
            assert (int(f["data_year"]), int(f["data_month"])) > (
                int(f["release_year"]), int(f["release_month"]))

    def test_known_value(self):
        """October 2026's pre-revision forecast, from the September 2026
        PDF: 'October1 $ 349,236 ...' in thousands."""
        match = [f for f in _read(FORECASTS_PATH)
                 if f["source_pdf"] == "2026-09.pdf" and f["data_month"] == "10"]
        assert len(match) == 1
        assert int(match[0]["projected_net_receipts"]) == 349_236_000


@pytest.fixture(scope="module")
def chart():
    return _read(CHART_PATH)


class TestMonthlyChart:
    def test_one_row_per_month_with_no_gaps(self, chart):
        months = [(int(c["data_year"]), int(c["data_month"])) for c in chart]
        assert months[0] == (2016, 7)
        for (y1, m1), (y2, m2) in zip(months, months[1:]):
            assert (y2, m2) == ((y1, m1 + 1) if m1 < 12 else (y1 + 1, 1))

    def test_actual_comes_from_latest_release(self, chart, rows):
        latest = {}
        for r in rows:
            k = (r["data_year"], r["data_month"])
            rel = (int(r["release_year"]), int(r["release_month"]))
            if k not in latest or rel > latest[k][0]:
                latest[k] = (rel, int(r["actual_net_receipts"]))
        for c in chart:
            assert int(c["actual_net_receipts"]) == latest[(c["data_year"], c["data_month"])][1]

    def test_no_reset_forecast_is_used(self, chart):
        """The whole point: a month first reported in a re-baseline release
        must never carry that release's projected (= actual) figure."""
        for c in chart:
            if c["first_reported_in_rebaseline"] == "true":
                assert c["forecast_source"] in ("pre_revision", "unavailable")
            else:
                assert c["forecast_source"] == "reported"

    def test_unavailable_rows_are_blank(self, chart):
        for c in chart:
            blank = c["forecast_source"] == "unavailable"
            for col in ("forecast_net_receipts", "difference", "percent_difference"):
                assert (c[col] == "") == blank, (c["month"], col)

    def test_known_rebaselines(self, chart):
        """As of the October 2026 release: the 16 re-baseline releases, of
        which the 6 from October 2024 on printed future-month forecasts."""
        months = {c["month"]: c for c in chart}
        pre_revision = {m for m, c in months.items() if c["forecast_source"] == "pre_revision"}
        assert {"2024-10", "2025-02", "2025-04", "2025-10", "2026-02", "2026-10"} <= pre_revision
        for m in ["2016-10", "2017-02", "2017-10", "2019-02", "2021-10", "2022-02",
                  "2022-10", "2023-04", "2023-10", "2024-02"]:
            assert months[m]["forecast_source"] == "unavailable", m

    def test_april_2025_miss(self, chart):
        c = next(c for c in chart if c["month"] == "2025-04")
        assert c["forecast_source"] == "pre_revision"
        assert c["forecast_release"] == "2025-03"
        assert int(c["forecast_net_receipts"]) == 772_540_000
        assert int(c["actual_net_receipts"]) == 518_154_000
        assert float(c["percent_difference"]) == pytest.approx(-32.93, abs=0.01)


class TestGuessNextReleaseUrl:
    """download_pdfs.guess_next_release_url finds a release the archive page
    hasn't listed yet, from the newest listed release's address."""

    def test_next_month_same_year(self):
        from download_pdfs import guess_next_release_url
        url = ("https://revenue.nebraska.gov/sites/default/files/doc/news-release/"
               "gen-fund/2026/General_Fund_Receipts_News_Release_October_2026_Final_Copy.pdf")
        assert guess_next_release_url(2026, 10, url) == (
            2026, 11, url.replace("October_2026", "November_2026"))

    def test_december_rolls_the_year_folder(self):
        from download_pdfs import guess_next_release_url
        url = "https://x/gen-fund/2026/General_Fund_Receipts_News_Release_December_2026_Final_Copy.pdf"
        assert guess_next_release_url(2026, 12, url) == (
            2027, 1, "https://x/gen-fund/2027/General_Fund_Receipts_News_Release_January_2027_Final_Copy.pdf")

    def test_no_guess_when_the_url_does_not_name_the_month(self):
        from download_pdfs import guess_next_release_url
        assert guess_next_release_url(2017, 1, "https://x/nr0117.pdf") is None
