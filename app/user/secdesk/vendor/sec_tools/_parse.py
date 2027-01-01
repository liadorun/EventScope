"""EDGAR document text. Original order is preserved, including visible tables."""
import re
from html.parser import HTMLParser
from html import unescape
from urllib.parse import urlsplit, parse_qs
from ._http import Problem, allowed


def compact(s):
    return ' '.join(s.replace('\u200b','').replace('\xad','').split())

def decode_html(blob):
    if isinstance(blob, str):
        return blob
    try:
        return blob.decode('utf-8-sig')
    except UnicodeDecodeError:
        return blob.decode('cp1252', errors='replace')


# Inspect declarations in the inline style only. Skip quoted CSS strings and
# comments so a literal such as content:";display:none;" is never a rule.
_CSS_TEXT = re.compile(r"""/\*.*?\*/|"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'""", re.S)
_VISIBILITY = re.compile(r"(display|visibility)\s*:\s*([a-z-]+)\s*(!\s*important)?", re.I)


def hidden_style(style):
    if not style or not re.search('display|visibility', style, re.I):
        return False
    style = _CSS_TEXT.sub(lambda m: ' ' if m[0].startswith('/') else '""', style)
    current = {}
    for rule in style.split(';'):
        match = _VISIBILITY.fullmatch(rule.strip())
        if not match:
            continue
        prop, value, priority = match.groups()
        prop = prop.lower()
        if priority or not current.get(prop, (None, False))[1]:
            current[prop] = (value.lower(), bool(priority))
    return (current.get('display', ('',))[0] == 'none'
            or current.get('visibility', ('',))[0] in ('hidden', 'collapse'))


class PassageParser(HTMLParser):
    blocks=set('p div br hr tr section article li caption h1 h2 h3 h4 h5 h6 table pre header footer blockquote'.split())
    omit={'title','head','noscript','script','style','ix:header','ix:hidden','ix:resources','ix:references','svg','template'}
    void=set('area base br col embed hr img input link meta param source track wbr'.split())
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.entries=[]
        self.buf=[]
        self.hide=[]
        self.in_body=False
        self.rowdepth=0
        self.cellcount=0

    def flush(self):
        s=compact(''.join(self.buf))
        if s and s.strip('| '):
            self.entries.append(s)
        self.buf=[]

    def handle_starttag(self,tag,attrs):
        if self.hide:
            if tag==self.hide[-1]:
                self.hide.append(tag)
            return
        a=dict(attrs)
        if (tag in self.omit or 'hidden' in a or hidden_style(a.get('style'))
                or (a.get('aria-hidden') or '').strip().lower() == 'true'):
            if tag not in self.void:
                self.hide.append(tag)
            return
        if tag=='body':
            self.in_body=True
        if not self.in_body:
            return
        if tag=='tr':
            self.flush()
            self.rowdepth+=1
            self.cellcount=0
        elif tag in ('td','th') and self.rowdepth:
            if self.cellcount:
                self.buf.append(' | ')
            self.cellcount+=1
        elif tag in self.blocks:
            if self.rowdepth:
                self.buf.append(' ')
            else:
                self.flush()

    def handle_endtag(self,tag):
        if self.hide:
            if tag==self.hide[-1]:
                self.hide.pop()
            return
        if tag=='body':
            self.flush()
            self.in_body=False
        elif tag=='tr':
            self.flush()
            self.rowdepth=max(0,self.rowdepth-1)
        elif tag in self.blocks:
            if self.rowdepth:
                self.buf.append(' ')
            else:
                self.flush()

    def handle_data(self,s):
        if self.in_body and not self.hide:
            self.buf.append(s)


def clean_tags(text):
    return compact(unescape(re.sub(r"<[^>]*>", " ", text)))


def parse_index(body, acc, day, ciks):
    """Only accept file links under this accession and an identified registrant."""
    text = decode_html(body)
    flat = clean_tags(text)
    if not re.search(r"Accession No\.\s*" + re.escape(acc) + r"\b", flat, re.I) or not re.search(
            r"Filing Date\s+" + re.escape(day) + r"\b", flat, re.I):
        raise Problem("INDEX_MISMATCH", "申报编号或申报日期与详情页不一致。")
    listed = {x.zfill(10) for x in re.findall(r"[?&]CIK=(\d{1,10})\b", unescape(text), re.I)}
    if listed and not listed.intersection(ciks):
        raise Problem("INDEX_MISMATCH", "SEC 详情页主体不匹配。")
    docs = {}
    for tr in re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.I | re.S):
        cells = re.findall(r"<td\b[^>]*>(.*?)</td>", tr, re.I | re.S)
        if len(cells) < 4:
            continue
        ref = re.search(r"""<a\b[^>]*\bhref\s*=\s*["']([^"']+)["']""", cells[2], re.I)
        if not ref:
            if clean_tags(cells[2]):
                raise Problem("BAD_DIRECTORY", "SEC 目录列缺少文件链接。")
            continue
        link = urlsplit(unescape(ref.group(1)))
        if link.netloc and link.netloc != "www.sec.gov":
            raise Problem("UNSAFE_LINK", "目录包含非 SEC 地址。")
        path = link.path
        if path in ("/ix", "/ix.xhtml", "/ixviewer/doc/action"):
            path = parse_qs(link.query).get("doc", [""])[0]
        url = "https://www.sec.gov" + path
        pieces = path.split("/")
        if (not allowed(url) or len(pieces) != 7 or pieces[5] != acc.replace("-", "")
                or pieces[4].zfill(10) not in (listed or set(ciks))):
            raise Problem("BAD_DIRECTORY", "文件链接与申报主体或编号不符。")
        filename = pieces[-1]
        doctype = clean_tags(cells[3]) or clean_tags(cells[1]) or "OTHER"
        key = acc + "/" + filename
        size = clean_tags(cells[4]).replace(",", "") if len(cells) > 4 else ""
        doc = dict(document_id=key, filename=filename, doc_type=doctype, url=url,
                   availability="not_obtained")
        if size.isdigit():
            doc["sec_bytes"] = int(size)
        if key in docs and docs[key]["url"] != url:
            raise Problem("BAD_DIRECTORY", "文件名冲突。")
        docs.setdefault(key, doc)
    if not docs:
        raise Problem("BAD_DIRECTORY", "SEC 未返回可识别的分件目录。")
    return list(docs.values())


def content(doc, body):
    name = doc["filename"].lower()
    if not name.endswith((".htm", ".html", ".txt")) or body.startswith((b"%PDF", b"PK\x03\x04")):
        raise Problem("UNSUPPORTED_FORMAT", "正文仅支持 HTML 和纯文本。")
    s = decode_html(body)
    if re.search(r"undeclared automated tool|request rate threshold exceeded|<title>\s*access denied", s, re.I):
        raise Problem("SEC_BLOCKED", "SEC 访问提示页，未当作正文。", True)
    partial = "\ufffd" in s
    if re.search(r"<(?:html|body|p|table|div|pre|br)\b", s, re.I):
        reader = PassageParser()
        reader.in_body = not re.search(r"<body\b", s, re.I)
        try:
            reader.feed(s)
            reader.close()
            reader.flush()
        except (ValueError, AssertionError, RecursionError):
            partial = True
        parts = reader.entries
        if re.search(r"<body\b", s, re.I) and not re.search(r"</body\s*>", s, re.I):
            partial = True
    else:
        # SGML submission wrappers are not individual exhibits.
        if "<SEC-DOCUMENT>" in s.upper():
            raise Problem("UNSUPPORTED_FORMAT", "请从目录按文件 ID 读取单独分件。")
        parts = [compact(line) for line in s.splitlines() if line.strip()]
    if not parts or not any(v.strip() for v in parts):
        raise Problem("EMPTY_TEXT", "无可提取文本，可能为扫描件。")
    if doc.get("sec_bytes") and len(body) != doc["sec_bytes"]:
        # EDGAR sometimes adds an external script outside the filed text.
        cleaned = re.sub(rb'<script\s+[^>]*src="[^"]+"[^>]*>\s*</script>(?=</body>)',
                         b"", body, flags=re.I)
        if len(cleaned) != doc["sec_bytes"]:
            partial = True
    return dict(document_id=doc["document_id"], parse_status="partial" if partial else "ok",
                passages=parts)

