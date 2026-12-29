"""只返回出版机构登记的题录，不推断全文或实验结论。"""
import re
from html import unescape
from urllib.parse import quote

import httpx

from app.services import is_int32


class LiteratureUnavailable(Exception):
    pass


def clean(value):
    if isinstance(value, list):
        value = next(iter(value), "")
    if not isinstance(value, str):
        return ""
    text = re.sub(r"<[^>]*>", "", unescape(value)).replace("\0", "")
    return " ".join(text.split())[:500]


def normalize(row):
    doi = row.get("DOI", "")
    title = clean(row.get("title"))
    if not title or not isinstance(doi, str) or not re.fullmatch(r"10\.\d{4,9}/[^\s\x00-\x1f]{1,350}", doi):
        return None
    authors = []
    for person in (row.get("author") or [])[:8]:
        name = clean(person.get("name")) or " ".join(
            filter(None, (clean(person.get("given")), clean(person.get("family"))))
        )
        if name:
            authors.append(name)
    year = row.get("published", {}).get("date-parts", [[None]])[0][0]
    return {"title": title, "doi": doi, "url": "https://doi.org/" + quote(doi),
            "authors": authors, "year": year if type(year) is int and 1000 <= year <= 9999 else None,
            "venue": clean(row.get("container-title")), "type": clean(row.get("type"))}


def search_literature(query, limit=5, from_year=None):
    if not is_int32(limit) or not 1 <= limit <= 10:
        raise ValueError
    params = {"query.bibliographic": query, "rows": limit,
              "select": "title,author,DOI,published,container-title,type"}
    if from_year is not None:
        if not is_int32(from_year) or not 1800 <= from_year <= 2100:
            raise ValueError
        params["filter"] = f"from-pub-date:{from_year}-01-01"
    try:
        response = httpx.get("https://api.crossref.org/works", params=params, timeout=10,
                             headers={"User-Agent": "PaperOps/1.0"}, follow_redirects=False)
        response.raise_for_status()
        rows = response.json()["message"]["items"]
        if not isinstance(rows, list):
            raise ValueError
    except (httpx.HTTPError, KeyError, ValueError, TypeError):
        raise LiteratureUnavailable from None
    found = {}
    for row in rows[:limit]:
        try:
            item = normalize(row)
        except (TypeError, AttributeError, IndexError, KeyError):
            continue
        if item and (not from_year or (item["year"] or 0) >= from_year):
            found.setdefault(item["doi"].lower(), item)
    return list(found.values())
