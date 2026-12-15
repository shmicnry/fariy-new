"""Descriptive daily OHLCV statistics on owner-pasted data only."""
import re
from datetime import date
from decimal import Decimal

_HEADER = "日期,开盘,最高,最低,收盘,成交量"
_USAGE = ("格式应为「分析K线」后换行，粘贴 2 至 250 行按日期升序的日线数据。可带表头。\n"
          + _HEADER + "\n2026-01-05,10,12,9,11,500\n2026-01-06,11,13,10,12,600")
_NUMBER = re.compile(r"[0-9]{1,14}(?:\.[0-9]{1,8})?")


def answer(text):
    lines = text.strip().replace("，", ",").splitlines()
    if not lines or lines[0].strip().lower() not in ("分析k线", "分析日线"):
        return
    rows = lines[1:]
    if rows and rows[0].lower() in (_HEADER, "date,open,high,low,close,volume"):
        rows = rows[1:]
    if not 2 <= len(rows) <= 250:
        return _USAGE
    first = last = None
    peak = drawdown = volume = Decimal(0)
    for line in rows:
        stamp, *values = [item.strip() for item in line.split(",")]
        try:
            day = date.fromisoformat(stamp)
        except ValueError:
            return _USAGE
        if (day.isoformat() != stamp or (last and day <= last) or len(values) != 5
                or not all(_NUMBER.fullmatch(v) for v in values)):
            return _USAGE
        opening, high, low, close, size = map(Decimal, values)
        if not (0 < low <= min(opening, close) <= max(opening, close) <= high):
            return _USAGE
        if first is None:
            first, start = day, close
        last = day
        peak = max(peak, close)
        drawdown = max(drawdown, (peak - close) / peak)
        volume += size
    return (f"{first} 至 {last} · {len(rows)} 条日线\n"
            f"首末收盘涨跌幅 {close / start - 1:+.2%}，按收盘价计算的最大回撤 {drawdown:.2%}。\n"
            f"区间成交量合计 {volume:f}（原单位）。仅统计所给样本，未核验复权或缺失交易日，不做行情预测。")
