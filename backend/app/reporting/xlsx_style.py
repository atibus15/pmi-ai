# --------------------------------------------------------------------------------------------
# FILE DEFINITION  (backend/app/reporting/xlsx_style.py)
#   Purpose   : Shared Excel presentation helpers: dashboard banner and KPI tiles, styled native
#               charts (bar/column, combo with secondary axis, line, doughnut), Excel tables with
#               number formats. All text goes through the formula-injection guard.
#   Data flow : DF-6 (render step)
#   Input     : openpyxl workbook / worksheets
#   Output    : styled sheets and charts
#   Used by   : reporting/session_render.py, reporting/renderers.py
#   See docs/data-flow.md for the diagrams of each flow.
# --------------------------------------------------------------------------------------------
"""Excel styling helpers (OpenPyXL native charts and tables)."""

from __future__ import annotations

import re
from typing import Any

from openpyxl.chart import BarChart, DoughnutChart, LineChart, Reference
from openpyxl.chart.axis import ChartLines
from openpyxl.chart.label import DataLabelList
from openpyxl.chart.layout import Layout, ManualLayout
from openpyxl.chart.series import DataPoint
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo

from app.security.spreadsheet import safe_cell

NAVY, TEAL, AMBER, INDIGO, RED, SLATE = "132B40", "0F766E", "F59E0B", "6366F1", "DC2626", "64748B"
PALETTE = [TEAL, NAVY, AMBER, INDIGO, "14B8A6", "A855F7", SLATE, RED, "0EA5E9", "84CC16"]
GRID = "E2E8F0"
FMT_INT, FMT_PCT, FMT_1 = "#,##0", "0.0", "0.0"

# Dashboard grid: 16 equal columns (B..Q); a chart spans 8 columns x 16 rows.
DASH_COLS, DASH_COL_WIDTH = 16, 11.5
CHART_W_CM, CHART_H_CM, CHART_ROWS = 15.6, 7.6, 17


def _axis_visible(chart: Any) -> None:
    # openpyxl >= 3.1 writes <c:delete val="1"/> unless told otherwise: Excel then hides the axes.
    for axis in (chart.x_axis, chart.y_axis):
        axis.delete = False


def _gridlines(axis: Any) -> None:
    axis.majorGridlines = ChartLines(spPr=GraphicalProperties(ln=LineProperties(solidFill=GRID)))


def _color(series: Any, color: str, *, line: bool = False) -> None:
    if line:
        series.graphicalProperties.line.solidFill = color
        series.graphicalProperties.line.width = 28575  # 2.25 pt
        series.smooth = False
    else:
        series.graphicalProperties.solidFill = color
        series.graphicalProperties.line.solidFill = color


def _labels(chart_or_series: Any, number_format: str | None = None) -> None:
    labels = DataLabelList()
    labels.showVal = True
    for attr in ("showSerName", "showCatName", "showLegendKey", "showPercent"):
        setattr(labels, attr, False)
    if number_format:
        labels.numFmt = number_format
    chart_or_series.dLbls = labels


def _frame(chart: Any, title: str) -> None:
    chart.title = title
    chart.width, chart.height = CHART_W_CM, CHART_H_CM
    chart.style = 2
    chart.roundedCorners = False


def bar_chart(data_ws: Any, *, title: str, cat_col: int, series: list[tuple[int, str]], first_row: int, last_row: int,
              horizontal: bool = False, labels: bool = False, y_title: str | None = None, x_title: str | None = None,
              number_format: str | None = None, top_down: bool = False, gap: int = 60) -> BarChart:
    """Column (or horizontal bar) chart; ``series`` = [(value column, colour)], header row = first_row - 1."""
    chart = BarChart()
    chart.type = "bar" if horizontal else "col"
    chart.grouping = "clustered"
    chart.gapWidth = gap
    _frame(chart, title)
    for col, color in series:
        chart.add_data(Reference(data_ws, min_col=col, min_row=first_row - 1, max_row=last_row), titles_from_data=True)
        _color(chart.series[-1], color)
    chart.set_categories(Reference(data_ws, min_col=cat_col, min_row=first_row, max_row=last_row))
    if labels:
        _labels(chart, number_format)
    if len(series) == 1:
        chart.legend = None
    else:
        chart.legend.position = "b"
    value_axis = chart.y_axis
    _gridlines(value_axis)
    if number_format:
        value_axis.number_format = number_format
    if y_title:
        value_axis.title = y_title
    if x_title:
        chart.x_axis.title = x_title
    if top_down:  # first category at the top for horizontal bars (rankings, funnels)
        chart.x_axis.scaling.orientation = "maxMin"
    _axis_visible(chart)
    return chart


def combo_chart(data_ws: Any, *, title: str, cat_col: int, bars: list[tuple[int, str]], line: tuple[int, str],
                first_row: int, last_row: int, bar_title: str, line_title: str, line_format: str = FMT_PCT) -> BarChart:
    """Columns on the primary axis + a line on a secondary axis (e.g. sessions per day + fire rate %)."""
    from openpyxl.chart.legend import Legend

    chart = bar_chart(data_ws, title=title, cat_col=cat_col, series=bars, first_row=first_row, last_row=last_row,
                      y_title=bar_title, gap=40)
    chart.legend = chart.legend or Legend()
    chart.legend.position = "b"
    ln = LineChart()
    ln.add_data(Reference(data_ws, min_col=line[0], min_row=first_row - 1, max_row=last_row), titles_from_data=True)
    _color(ln.series[0], line[1], line=True)
    ln.y_axis.axId = 200
    ln.y_axis.title = line_title
    ln.y_axis.number_format = line_format
    ln.y_axis.crosses = "max"
    ln.y_axis.majorGridlines = None
    ln.y_axis.delete = False
    chart += ln
    return chart


def doughnut_chart(data_ws: Any, *, title: str, cat_col: int, val_col: int, first_row: int, last_row: int) -> DoughnutChart:
    chart = DoughnutChart(holeSize=55)
    _frame(chart, title)
    chart.add_data(Reference(data_ws, min_col=val_col, min_row=first_row - 1, max_row=last_row), titles_from_data=True)
    chart.set_categories(Reference(data_ws, min_col=cat_col, min_row=first_row, max_row=last_row))
    s = chart.series[0]
    for i in range(last_row - first_row + 1):
        pt = DataPoint(idx=i)
        pt.graphicalProperties.solidFill = PALETTE[i % len(PALETTE)]
        pt.graphicalProperties.line.solidFill = "FFFFFF"
        s.dPt.append(pt)
    labels = DataLabelList()
    labels.showPercent = True
    for attr in ("showVal", "showSerName", "showCatName", "showLegendKey"):
        setattr(labels, attr, False)
    s.dLbls = labels
    chart.legend.position = "r"
    chart.layout = Layout(manualLayout=ManualLayout(x=0.02, y=0.1, w=0.6, h=0.85))
    return chart


# Distinct slice colours for pies with many slices (same order as charts.PIE_COLORS).
PIE_PALETTE = [TEAL, NAVY, AMBER, RED, INDIGO, "14B8A6", "A855F7", "0EA5E9", "84CC16", "EC4899", "F97316", SLATE,
               "22C55E", "EAB308", "8B5CF6", "06B6D4", "BE123C", "4D7C0F", "1D4ED8", "C2410C", "0F172A", "DB2777",
               "65A30D", "7C3AED"]


# ---------------------------------------------------------------------------------- sheets & tables
_HEADER_FILL = PatternFill("solid", fgColor=NAVY)
_TITLE_FILL = PatternFill("solid", fgColor=NAVY)
_TILE_FILL = PatternFill("solid", fgColor="F1F5F9")
_THIN = Side(style="thin", color="CBD5E1")


def table_sheet(wb: Any, title: str, headers: list[str], rows: list[list[Any]], *, widths: list[int] | None = None,
                formats: dict[int, str] | None = None, style: str = "TableStyleMedium2") -> Any:
    """A data sheet as a real Excel table (banded rows, filter buttons, frozen header, number formats).

    ``formats`` maps 1-based column numbers to number formats.
    """
    ws = wb.create_sheet(title=title[:31])
    ws.append([safe_cell(h) for h in headers])
    for row in rows:
        ws.append([safe_cell(v) for v in row])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = _HEADER_FILL
        c.alignment = Alignment(vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 30
    ws.freeze_panes = "A2"
    for i, h in enumerate(headers, start=1):
        ws.column_dimensions[get_column_letter(i)].width = widths[i - 1] if widths else max(12, min(40, len(h) + 4))
    for col, fmt in (formats or {}).items():
        for r in range(2, len(rows) + 2):
            ws.cell(row=r, column=col).number_format = fmt
    if rows:
        name = "tbl" + re.sub(r"[^A-Za-z0-9]", "", title)[:40]
        table = Table(displayName=name, ref=f"A1:{get_column_letter(len(headers))}{len(rows) + 1}")
        table.tableStyleInfo = TableStyleInfo(name=style, showRowStripes=True, showColumnStripes=False)
        ws.add_table(table)
    return ws


def dashboard_sheet(wb: Any, title: str, subtitle: str, *, mock: bool = False) -> Any:
    """New first sheet: banner + KPI tile row; charts are anchored below with ``chart_anchor``."""
    ws = wb.create_sheet("Dashboard", 0)
    wb.active = 0
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2
    for i in range(2, DASH_COLS + 2):
        ws.column_dimensions[get_column_letter(i)].width = DASH_COL_WIDTH
    last = get_column_letter(DASH_COLS + 1)
    ws.merge_cells(f"B1:{last}1")
    ws["B1"] = safe_cell(title)
    ws["B1"].font = Font(bold=True, size=18, color="FFFFFF")
    ws["B1"].fill = _TITLE_FILL
    ws["B1"].alignment = Alignment(vertical="center", indent=1)
    ws.row_dimensions[1].height = 36
    ws.merge_cells(f"B2:{last}2")
    ws["B2"] = safe_cell(subtitle)
    ws["B2"].font = Font(size=10, color="99F6E4")
    ws["B2"].fill = _TITLE_FILL
    ws["B2"].alignment = Alignment(vertical="center", indent=1)
    ws.row_dimensions[2].height = 20
    if mock:
        ws["B3"] = "MOCK DATA - development environment"
        ws["B3"].font = Font(bold=True, color="92400E")
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.print_options.horizontalCentered = True
    return ws


def kpi_tiles(ws: Any, tiles: list[dict[str, Any]], *, row: int = 5) -> int:
    """Tiles of 2 columns each (label / value / change). Returns the next free row."""
    for i, tile in enumerate(tiles[: DASH_COLS // 2]):
        c1, c2 = 2 + i * 2, 3 + i * 2
        l1, l2 = get_column_letter(c1), get_column_letter(c2)
        for r in range(row, row + 3):
            ws.merge_cells(f"{l1}{r}:{l2}{r}")
            for c in (c1, c2):
                cell = ws.cell(row=r, column=c)
                cell.fill = _TILE_FILL
                cell.border = Border(left=Side(style="thick", color=TEAL) if c == c1 else None,
                                     top=_THIN if r == row else None, bottom=_THIN if r == row + 2 else None,
                                     right=_THIN if c == c2 else None)
        label = ws.cell(row=row, column=c1, value=safe_cell(str(tile["label"]).upper()))
        label.font = Font(size=8, bold=True, color=SLATE)
        label.alignment = Alignment(horizontal="left", vertical="bottom", indent=1)
        value = ws.cell(row=row + 1, column=c1, value=safe_cell(tile["value"]))
        value.font = Font(size=18, bold=True, color=NAVY)
        value.alignment = Alignment(horizontal="left", vertical="center", indent=1)
        if tile.get("number_format"):
            value.number_format = tile["number_format"]
        change = ws.cell(row=row + 2, column=c1, value=safe_cell(tile.get("change") or ""))
        trend = tile.get("trend")
        change.font = Font(size=9, color="047857" if trend == "up" else "B91C1C" if trend == "down" else SLATE)
        change.alignment = Alignment(horizontal="left", vertical="top", indent=1)
    ws.row_dimensions[row].height = 18
    ws.row_dimensions[row + 1].height = 30
    ws.row_dimensions[row + 2].height = 18
    return row + 4


def chart_anchor(index: int, first_row: int) -> str:
    """Two charts per row: B / J columns, CHART_ROWS rows apart."""
    col = "B" if index % 2 == 0 else get_column_letter(2 + DASH_COLS // 2)
    return f"{col}{first_row + (index // 2) * CHART_ROWS}"


def section_title(ws: Any, cell: str, text: str) -> None:
    ws[cell] = safe_cell(text)
    ws[cell].font = Font(bold=True, size=12, color=TEAL)
