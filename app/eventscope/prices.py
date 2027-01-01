"""Presentation-only USD daily closes. This module never contacts a data service."""
import csv
from datetime import date, datetime, time, timedelta
from math import isfinite
from pathlib import Path
from zoneinfo import ZoneInfo

from user.offline_sec import CachedTools

NY = ZoneInfo("America/New_York")



def _date(value):
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        raise ValueError("起止日期使用 YYYY-MM-DD")
    return date.fromisoformat(value)


def cutoff(value):
    """Calendar dates include that New York day. Intraday times require an offset."""
    if isinstance(value, datetime):
        stamp = value
    elif isinstance(value, str) and len(value) > 10:
        stamp = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    else:
        return datetime.combine(_date(value), time.max, tzinfo=NY)
    if stamp.utcoffset() is None:
        raise ValueError("资料时点必须含时区或使用美东日期")
    return stamp.astimezone(NY)


def _symbol(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("证券代码不能为空")
    return value.strip().upper()


class CSVPrices:
    """One bound symbol or an explicit symbol column. The file is selected by the host."""
    def __init__(self, path, symbol=None):
        self.path = Path(path)
        self.symbol = _symbol(symbol) if symbol is not None else None

    def __call__(self, symbol, start, end):
        if self.symbol and symbol != self.symbol:
            return
        with self.path.open(encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            columns = reader.fieldnames or []
            if not {"date", "close_usd"}.issubset(columns) or ("symbol" not in columns and not self.symbol):
                raise ValueError("CSV 需要 date、close_usd 及 symbol 列或显式绑定证券代码")
            for row in reader:
                key = _symbol(row.get("symbol", self.symbol))
                if self.symbol and key != self.symbol:
                    raise ValueError("行情文件的证券与声明不符")
                if key == symbol and start <= _date(row["date"]).isoformat() <= end:
                    yield dict(symbol=key, date=row["date"], close_usd=row["close_usd"])


def _markers(symbol, start, end, through):
    for r in CachedTools().samples():
        if (symbol == r["ticker"] and start <= r["filing_date"] <= end
                and cutoff(r["available_at"]) <= through):
            yield dict(date=r["filing_date"], accession=r["accession"], available_at=r["available_at"])


def example_prices(symbol, start, end):
    # Invented closing prices. Do not insert the acquisition consideration as a price.
    for day, value in (("2025-02-28",19.40), ("2025-03-03",24.12), ("2025-03-25",24.30),
                       ("2025-04-10",23.38), ("2025-04-25",24.05), ("2025-05-15",25.06),
                       ("2025-05-30",25.85)):
        if start <= day <= end:
            yield dict(symbol=symbol, date=day, close_usd=value)


def prices(symbol, start, end, as_of, *, provider=None):
    """Query unadjusted daily USD closes using provider(symbol, start, end).

    A provider yields mappings with symbol, date, close_usd. Only dates through
    a completed Eastern day can cross this boundary. No forward filling.
    """
    key = _symbol(symbol)
    start, end = _date(start).isoformat(), _date(end).isoformat()
    if start > end:
        raise ValueError("起始日不能晚于结束日")
    limit = cutoff(as_of)
    through = limit.date()
    if limit.time() < time(23, 59, 59):
        through -= timedelta(days=1)
    visible = min(through.isoformat(), end)
    bundled = provider is None
    result = dict(symbol=key, start=start, end=end, as_of=limit.isoformat(), through=visible,
                  currency="USD", basis="unadjusted_close", series=[], disclosures=[],
                  simulation=None, status="empty", source="provided" if not bundled else "bundled")
    if visible < start:
        return result
    result["disclosures"] = list(_markers(key, start, visible, limit))
    if bundled:
        if key != "ALTO":
            return dict(result, status="unavailable", source=None,
                        notice="包内没有此证券的行情，可由宿主接入符合约定的行情源。")
        provider = example_prices
    points = {}
    for row in provider(key, start, visible):
        if not isinstance(row, dict) or _symbol(row.get("symbol")) != key:
            raise ValueError("行情服务返回了未标明证券或其他证券的数据")
        d = _date(row.get("date")).isoformat()
        if not start <= d <= visible:
            continue
        try:
            value = float(row["close_usd"])
        except (TypeError, ValueError, KeyError, OverflowError):
            raise ValueError("收盘价须为正数美元值") from None
        if (not isfinite(value) or value <= 0 or isinstance(row["close_usd"], bool)
                or (d in points and points[d] != value)):
            raise ValueError("收盘价无效或同日价格冲突")
        points[d] = value
    result["series"] = [dict(date=d, close=points[d], kind="close") for d in sorted(points)]
    if points:
        result["status"] = "ok"
    return result
