"""Page-addressable local retrieval. Only the case analyst receives retrieved text."""
import argparse
from collections import Counter
import math
from pathlib import Path
import re

from common.bridge import digest, read, require

BUNDLED_INDEX = Path(__file__).resolve().parents[2] / "assets" / "book_index.json"


def index_path():
    return BUNDLED_INDEX


INDEX = index_path()
INDEX_DIGEST = "0b31eb7b818e631c275e0ddffffadfcb9bf268dd5f580a3bbd6bcffe706235f1"


def terms(text):
    """Chinese bigrams plus Latin terms, without a hand-authored mapping from queries to cases."""
    for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.lower()):
        if word.isascii() or len(word) == 1:
            yield word
        else:
            yield from (word[i:i+2] for i in range(len(word)-1))


def reference(hit):
    return {k:v for k,v in hit.items() if k != "text"}


class Library:
    def __init__(self, document):
        self.book = document["book"]
        self.sections = {}
        self.chunks = []
        self.df = Counter()
        self.catalog = []
        for s in document["sections"]:
            key = s["id"]
            self.sections[key] = s
            pages = list(map(int, s["pages"]))
            self.catalog.append(dict(id=key, title=s["title"], chapter=s["chapter"],
                                     case=s["case"], pages=[pages[0], pages[-1]]))
            # One original page inside a section is the retrieval unit.
            for n, text in s["pages"].items():
                freq = Counter(terms(text))
                freq.update(list(terms(s["title"] + " " + s["chapter"]))*2)
                self.df.update(freq.keys())
                self.chunks.append((key, int(n), freq, sum(freq.values())))
        self.avg = sum(c[-1] for c in self.chunks) / len(self.chunks)

    @classmethod
    def local(cls, path=None):
        path = index_path() if path is None else Path(path)
        require(path.is_file(), "缺少本地案例库，请检查 assets/book_index.json。")
        doc = read(path)
        require(digest(doc) == INDEX_DIGEST,
                "案例库内容变化，请核对当前版本")
        return cls(doc)

    def retrieve(self, query, open_ids=(), *, limit=3):
        """BM25 across all chapters. Expand compact cases in full, otherwise include adjacent pages."""
        q = set(terms(query))
        weights = {t: math.log((len(self.chunks)+1)/(self.df[t]+.5)) for t in sorted(q)}
        ranked = []
        for key, page, freq, size in self.chunks:
            k = 1.2*(.25+.75*size/self.avg)
            score = sum(w*freq[t]*2.2/(freq[t]+k) for t,w in weights.items() if t in freq)
            if score:
                ranked.append((score, key, page))
        ranked.sort(key=lambda x:-x[0])
        best = {}
        for _, key, page in ranked:
            best.setdefault(key, page)
        selected = [i for i in open_ids if isinstance(i, str) and i in self.sections]
        result = []
        for key in dict.fromkeys(selected + list(best)):
            s = self.sections[key]
            pages = list(s["pages"])
            center = str(best.get(key, int(pages[0])))
            whole = key in selected or s["case"]
            if not whole:
                i = pages.index(center)
                pages = pages[max(0,i-1):i+2]
            text = [{"page":int(p), "passage":s["pages"][p]} for p in pages]
            result.append(dict(id=key, title=s["title"], chapter=s["chapter"], book=self.book, match_page=int(center),
                               pages=list(map(int,pages)), complete=len(pages)==len(s["pages"]),
                               text=text, sha256=digest(text)))
            if len(result) >= max(limit,len(set(selected))):
                break
        return result


def main():
    parser = argparse.ArgumentParser(description="试查本地案例库，不请求模型")
    parser.add_argument("--query")
    args = parser.parse_args()
    library = Library.local()
    print("案例集", library.book, "分节", len(library.catalog),
          "案例", sum(x["case"] for x in library.catalog), "索引摘要", INDEX_DIGEST)
    if args.query:
        for hit in library.retrieve(args.query):
            print(reference(hit))


if __name__ == "__main__":
    main()
