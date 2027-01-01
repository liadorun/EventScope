"""SEC public market directory. No research, file downloads or ticker fan-out."""
from collections import Counter
from datetime import date, datetime, timedelta
from html import unescape
import re
import time
from urllib.parse import urlsplit, urljoin
from xml.etree import ElementTree as ET

from ._catalog import NY, company_json, day_end, moment, note, parse_columns
from ._http import Problem

_BASE = 'https://www.sec.gov'
_NS = '{http://www.w3.org/2005/Atom}'
_ARCHIVE = re.compile(r'edgar/data/([0-9]{1,10})/([0-9]{10}-[0-9]{2}-[0-9]{6})\.txt')
_ENTRY = re.compile(r'/Archives/edgar/data/([0-9]{1,10})/(?:([0-9]{18})/)?([0-9]{10}-[0-9]{2}-[0-9]{6})-index\.html?')
# Use a consistent snapshot across short-interval changes of form filters.
_FEED_SECONDS = 600


def daily_url(d):
    quarter = (d.month - 1) // 3 + 1
    return f"{_BASE}/Archives/edgar/daily-index/{d.year}/QTR{quarter}/master.{d:%Y%m%d}.idx"


def feed_url(start):
    return f"{_BASE}/cgi-bin/browse-edgar?action=getcurrent&owner=include&start={start}&count=100&output=atom"


def _row(acc, cik, issuer, form, day, instant, basis, description=None):
    link = f"{_BASE}/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{acc}-index.htm"
    return dict(accession=acc, ciks=[cik], issuer_name=issuer, ticker=None, form=form,
                filing_date=day, report_date=None, accepted_at=None, available_at=instant.isoformat(),
                time_basis=basis, index_url=link, primary_document=None,
                primary_description=description, item_codes=[])


def parse_daily(blob, start, end, out):
    """SEC master date is Date Filed, not the date in the file name."""
    text = blob.decode('latin-1')
    head = re.search(r'(?im)^CIK\|Company Name\|Form Type\|Date Filed\|File ?Name\s*$', text)
    if not head:
        raise Problem('BAD_INDEX', 'SEC 每日申报目录的表头无效。')
    for line in text[head.end():].splitlines():
        if not line.strip(' -\r\t'):
            continue
        try:
            raw_cik, name, form, filed, path = (s.strip() for s in line.split('|'))
            match = _ARCHIVE.fullmatch(path)
            if not (re.fullmatch('[0-9]{1,10}', raw_cik) and name and form and match):
                raise ValueError
            if re.fullmatch('[0-9]{8}', filed):
                filed = filed[:4]+'-'+filed[4:6]+'-'+filed[6:]
            if not start <= filed <= end:
                continue
            instant = day_end(filed)
        except ValueError:
            note(out, 'daily_row', '每日目录有行无法核对，已保留其余有效申报。')
            continue
        folder, acc = match.groups()
        row = _row(acc, folder.zfill(10), name, form, filed, instant, 'SEC 日索引只有申报日，按美东申报日日终可见')
        if raw_cik.zfill(10) not in row['ciks']:
            row['ciks'].append(raw_cik.zfill(10))
        yield row


def _atom(item, limit):
    stamp = moment(item.findtext(_NS+'updated', '')).astimezone(NY)
    if stamp > limit:
        return stamp, None
    category = item.find(_NS+'category')
    form = (category.get('term') if category is not None else '') or ''
    link = next((el.get('href') for el in item.findall(_NS+'link') if el.get('href')), '')
    target = urlsplit(urljoin(_BASE, link))
    match = _ENTRY.fullmatch(target.path)
    if not match or target.netloc != 'www.sec.gov' or not form or target.scheme != 'https':
        raise ValueError('link')
    folder, dirname, acc = match.groups()
    if dirname and dirname != acc.replace('-', ''):
        raise ValueError('accession')
    native = unescape(item.findtext(_NS+'summary', ''))
    summary = re.sub(r'\s+', ' ', re.sub(r'<[^>]*>', ' ', native)).strip()
    filed = re.search(r'\bFiled\s*:\s*(\d{4}-\d{2}-\d{2})', summary, re.I)
    day = date.fromisoformat(filed[1]) if filed else stamp.date()
    if day > limit.date():
        return stamp, None
    title = item.findtext(_NS+'title', '').strip()
    title = re.sub(r'^' + re.escape(form) + r'\s*-\s*', '', title, flags=re.I)
    title = re.sub(r'\s*\([0-9]{1,10}\)\s*(?:\([^()]+\))?\s*$', '', title)
    basis = 'SEC 最新申报源更新时间，非精确首发时间'
    if not filed:
        basis += '；申报日暂按美东更新日，打开时核实'
    label = (category.get('label') or '').strip()
    if label.casefold() == 'form type':
        label = ''
    codes, headings = [], []
    for part in re.split(r'(?i)<br\s*/?>|[\r\n]+', native):
        line = re.sub(r'\s+', ' ', re.sub(r'<[^>]*>', '', part)).strip()
        match = re.match(r'Item\s+(\d+(?:\.\d+)?)\b\s*[:–-]?\s*(.*)', line, re.I)
        if match:
            if match[1] not in codes:
                codes.append(match[1])
            if match[2] and line not in headings:
                headings.append(line)
    description = ' · '.join(headings) or label or None
    row = _row(acc, folder.zfill(10), title or folder, form.strip(), day.isoformat(), stamp, basis, description)
    row['item_codes'] = codes
    return stamp, row


def _feed(client, limit, out, details):
    offset, seen, anchor = 0, set(), None
    midnight = limit.replace(hour=0, minute=0, second=0, microsecond=0)
    while True:
        # Only the first page chooses the snapshot. Subsequent pages cached before
        # it must be discarded, while a long-running download may still be reused.
        now = time.time()
        since = anchor if anchor is not None else max(midnight.timestamp(),
                         min(now-_FEED_SECONDS, limit.timestamp()))
        raw, _, fetched = client.fetch(feed_url(offset), max(0, now-since)+0.01)
        details['pages'] += 1
        if offset == 0:
            anchor = fetched
            through = min(limit, datetime.fromtimestamp(fetched, NY))
            details['as_of'] = through.isoformat(timespec='seconds')
            out['coverage']['through'] = details['as_of']
        try:
            if b'<!DOCTYPE' in raw.upper():
                raise ValueError
            root = ET.fromstring(raw)
            if root.tag != _NS+'feed':
                raise ValueError
        except (ET.ParseError, ValueError):
            raise Problem('BAD_FEED', 'SEC 最新申报源格式异常。')
        page = root.findall(_NS+'entry')
        if not page:
            break
        # Some endpoints repeat their last result for all greater offsets.
        # Include links and issuers because several CIKs can share one accession.
        identities = {(el.findtext(_NS+'id'), el.findtext(_NS+'title'),
                       tuple(link.get('href') for link in el.findall(_NS+'link')))
                      for el in page}
        if not identities - seen:
            break
        seen.update(identities)
        reached_prior_day = False
        for item in page:
            try:
                stamp, row = _atom(item, limit)
            except (ValueError, TypeError, AttributeError, OverflowError):
                note(out, 'feed_row', '部分最新披露缺少可验证的时间或申报链接。')
                continue
            if stamp.date() < limit.date():
                reached_prior_day = True
            if row and row['filing_date'] == limit.date().isoformat():
                yield row
        if reached_prior_day:
            return
        offset += len(page)
    details['status'] = 'partial'
    note(out, 'feed_window', '最新披露源未覆盖至今日零点，当前仅展示已获取记录。')


def market_listing(client, args, limit, out):
    cutoff = limit.astimezone(NY)
    today = cutoff.date()
    start = date.fromisoformat(args['start_date'])
    end = min(today, date.fromisoformat(args['end_date']))
    if start > end:
        raise Problem('BAD_REQUEST', '查询日期无效。')
    coverage = out['coverage']
    coverage.update(scope='sec_market', start_date=start.isoformat(), end_date=end.isoformat(),
                    through=min(cutoff, day_end(end.isoformat())).isoformat(timespec='seconds'),
                    sources=[], total=0)
    forms = set(args.get('forms', ()))
    unique, counts = {}, Counter()
    def include(row):
        form = row['form']
        prev = unique.get(row['accession'])
        if prev is None:
            row['forms'] = [form]
            unique[row['accession']] = row
            counts[form] += 1
            return
        if prev['filing_date'] != row['filing_date']:
            note(out, 'conflict', '同一申报号的申报日期不一致，详情请以原件为准。')
        if form not in prev['forms']:
            counts[form] += 1
            prev['forms'].append(form)
        # Preserve source-specific names and links for cross-listed filings.
        for item in (prev, row):
            meta = {key:item[key] for key in ('form','issuer_name','index_url','filing_date')}
            meta['ciks'] = list(item['ciks'])
            if item is prev and 'registrations' in prev:
                continue
            registrations = prev.setdefault('registrations', [])
            if meta not in registrations:
                registrations.append(meta)
        for cik in row['ciks']:
            if cik not in prev['ciks']:
                prev['ciks'].append(cik)
        if form in forms and prev['form'] not in forms:
            for key in ('form','issuer_name','index_url','primary_description','item_codes'):
                prev[key] = row[key]
            prev['ciks'] = list(dict.fromkeys(row['ciks'] + prev['ciks']))
        elif form == prev['form'] and not prev['item_codes'] and row['item_codes']:
            prev.update(item_codes=row['item_codes'], primary_description=row['primary_description'])

    errors, successful = [], 0
    day = start
    last_closed = min(end, today-timedelta(days=1)).isoformat()
    while day <= end:
        stamp = day.isoformat()
        if day.weekday() >= 5:
            coverage['sources'].append(dict(date=stamp, kind='weekend', status='no_scheduled_index'))
            day += timedelta(days=1)
            continue
        is_today = day == today
        source = dict(date=stamp, kind='feed' if is_today else 'daily',
                      url=feed_url(0) if is_today else daily_url(day), pages=0)
        coverage['sources'].append(source)
        before = len(unique)
        try:
            if is_today:
                rows = _feed(client, cutoff, out, source)
            else:
                raw, _, _ = client.fetch(source['url'], 21600)
                source['pages'] = 1
                rows = parse_daily(raw, args['start_date'], last_closed, out)
            for row in rows:
                include(row)
            source.setdefault('status', 'ok')
            successful += 1
        except Problem as exc:
            errors.append(exc)
            source.update(status='error', error=exc.code)
            note(out, stamp, f"{stamp} 部分或全部申报未取得（{exc.code}），不能据此判断没有公告。")
        source['added'] = len(unique)-before
        day += timedelta(days=1)
    coverage['form_counts'] = dict(counts)
    coverage['all_total'] = len(unique)
    selected = [r for r in unique.values() if not forms or r['form'] in forms]
    coverage['total'] = len(selected)
    if errors and not successful and not unique:
        raise errors[0]
    if errors:
        coverage['through'] = None
    return sorted(selected, key=lambda r:(r['filing_date'], r['available_at'], r['accession']), reverse=True)


def complete_metadata(client, row, limit):
    """Only the selected accession is resolved. Leave the rest as directory entries."""
    for cik in row['ciks']:
        try:
            source, _ = company_json(client, cik)
        except Problem as exc:
            if exc.code in ('SEC_HTTP_404', 'WRONG_COMPANY'):
                continue
            raise
        day = row['filing_date']
        scratch = dict(status='ok', coverage={'gaps':[]}, warnings=[])
        entries = parse_columns(source['filings']['recent'], source, cik, day, day,
                                set(row.get('forms') or [row['form']]), limit, scratch)
        for candidate in entries:
            if candidate['accession'] == row['accession']:
                candidate['ciks'] = list(dict.fromkeys([cik]+row['ciks']))
                for key in ('forms','registrations','primary_description'):
                    if key in row:
                        candidate[key] = row[key]
                client.remember([candidate])
                return candidate
    # A new submission may have reached the live feed before its CIK index.
    # The SEC detail page validates both date and accession before we use it.
    return row
