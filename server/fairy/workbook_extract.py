"""Read bounded worksheet evidence in the document parser subprocess."""
import io
import re
from collections import defaultdict
from decimal import Decimal
from zipfile import ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter


MAX_SHEETS = 8
MAX_ROWS = 500
MAX_COLS = 32


def display(value, length=60):
    return " ".join(str(value).split())[:length]


def sheet_summary(sheet, question):
    columns = set()
    first_row = {}
    numbers = defaultdict(list)
    samples, matching, examples = [], [], []
    rows = formulas = missing = subtotal_rows = 0
    # Some exporters write incorrect dimensions. Use explicit bounds on actual cells.
    for index, row in enumerate(sheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS), 1):
        cells = [(col, cell) for col, cell in enumerate(row, 1) if cell.value is not None]
        if not cells:
            continue
        rows += 1
        columns.update(col for col, _ in cells)
        shown = []
        row_label = display(cells[0][1].value, 30)
        subtotal = bool(re.fullmatch(r"(?:.*(?:小计|合计|总计)|总数|total|subtotal|grand total)", row_label, re.I))
        if subtotal:
            subtotal_rows += 1
        elif rows > 1:
            missing += len(first_row.keys() - {col for col, _ in cells})
            if len(examples) < 3:
                examples.append(row_label)
        for col, cell in cells:
            is_formula = cell.data_type == "f"
            formulas += int(is_formula)
            value = "公式" if is_formula else display(cell.value)
            if rows == 1:
                first_row[col] = value
            if rows > 1 and not subtotal and type(cell.value) in (float, int):
                n = Decimal(str(cell.value))
                if n.is_finite():
                    numbers[col].append((n, index, row_label))
            if len(shown) < 8:
                shown.append(f"{cell.column_letter}={value}")
        sample = f"第 {index} 行 " + "，".join(shown)
        if len(samples) < 4:
            samples.append(sample)
        if len(matching) < 3 and any(len(v := display(cell.value)) >= 2 and v in question
                                    for _, cell in cells if cell.data_type != "f"):
            matching.append(sample)

    evidence = [f"《{sheet.title}》在读取范围内有 {rows} 个非空行、{len(columns)} 个非空列。"]
    labels = "、".join(list(first_row.values())[:6])
    finding = [f"《{sheet.title}》的首行包含「{labels}」。"] if first_row else [f"《{sheet.title}》"]
    finding.append(f"读取范围内有 {rows} 个非空行、{len(columns)} 个非空列。")
    metrics = 0
    for col, values in numbers.items():
        header = first_row.get(col, "")
        # Add only known additive measures. Identifiers, dates, ratios and unit prices
        # should never be described as totals merely because Excel stores numbers.
        if not header or re.search(r"编号|编码|号码|证号|账号|年份|年度|日期|月份|\bid\b|code|year", header, re.I):
            continue
        additive = bool(re.search(r"销量|销售额|金额|数量|收入|支出|费用|成本|人次|件数|营收|revenue|units|quantity", header, re.I))
        if re.search(r"率|比|均|单价|人均|[%％]", header):
            additive = False
        if not additive and not re.search(r"单价|分数|得分|评分|成绩|温度|时长|price|score|duration", header, re.I):
            continue
        letter = get_column_letter(col)
        low = min(values, key=lambda entry: entry[0])
        high = max(values, key=lambda entry: entry[0])
        total = f"合计 {sum(item[0] for item in values)}，" if additive else ""
        measure = (f"{header}有 {len(values)} 个明细数值，{total}"
                   f"最高为 {high[0]}（{high[2]}，{letter}{high[1]}），最低为 {low[0]}（{low[2]}，{letter}{low[1]}）。")
        evidence.append(measure)
        if metrics < 2:
            finding.append(measure)
        metrics += 1
    if not metrics and examples:
        finding.append("首列可见的条目有" + "、".join(examples) + "。")
    if missing:
        finding.append(f"明细行中有 {missing} 个表头对应的单元格为空。")
    if subtotal_rows:
        finding.append(f"已从指标统计中排除 {subtotal_rows} 行标为合计或小计的数据。")
    if formulas:
        note = f"有 {formulas} 个公式单元格，未重算，指标统计仅包括原始数值。"
        finding.append(note)
        evidence.append(note)
    evidence.extend(dict.fromkeys([*matching, *samples]))
    return "\n".join(evidence), "".join(finding)


def extract_workbook(raw, question):
    with ZipFile(io.BytesIO(raw)) as archive:
        items = archive.infolist()
        names = {item.filename for item in items}
        if len(items) > 2000 or sum(item.file_size for item in items) > 32_000_000:
            raise ValueError("workbook_expansion_limit")
        if len(names) != len(items) or "[Content_Types].xml" not in names:
            raise ValueError("invalid_workbook")
        for item in items:
            name = item.filename.lower()
            if "vbaproject" in name:
                raise ValueError("macro_documents_not_supported")
            if name.endswith((".xml", ".rels")):
                if item.file_size > 8_000_000:
                    raise ValueError("workbook_expansion_limit")
                xml = archive.read(item).replace(b"\0", b"").upper()
                if b"<!DOCTYPE" in xml or b"<!ENTITY" in xml:
                    raise ValueError("xml_entities_not_allowed")
    book = load_workbook(io.BytesIO(raw), read_only=True, keep_links=False, data_only=False)
    try:
        sheets = [sheet for sheet in book.worksheets if sheet.sheet_state == "visible"]
        scope = (f"已读取 {len(sheets)} 张可见工作表中的前 {min(MAX_SHEETS, len(sheets))} 张，"
                 f"每张限前 {MAX_ROWS} 行、前 {MAX_COLS} 列。")
        lines = [scope]
        findings = []
        for sheet in sheets[:MAX_SHEETS]:
            evidence, finding = sheet_summary(sheet, question)
            lines.append(evidence)
            findings.append(finding)
        return {"text": "\n\n".join(lines), "overview": "\n\n".join([*findings, scope]),
                "method": "worksheet_summary", "segments": []}
    finally:
        book.close()
