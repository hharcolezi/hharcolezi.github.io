#!/usr/bin/env python3
"""Read the public Sheet at build time; render only approved website fields.

prepare changes the runner checkout only: no commits and no Sheet writes.
verify checks the complete Jekyll output before publication.
"""
from __future__ import annotations
import argparse
import csv
import hashlib
import html
import io
import json
import os
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from bs4 import BeautifulSoup

SHEET_ID = "12bFYV-4WC1PhxKrnSVh5s3SPfe63fY3qd_qXybD43qw"
SPECS = {
    "homepage": ("1002262062", {"section", "sort_order", "text_before", "link_label", "link_url", "text_after"}),
    "news": ("1326369063", {"date", "description"}),
    "publications": ("1565301812", {"category", "year", "authors", "title", "not_on_website", "featured_home"}),
    "projects": ("1323298866", {"title", "period", "in_website"}),
    "students": ("1794000060", {"level", "name", "completed", "period", "project_title"}),
    "teaching": ("1100989932", {"course", "year", "institution"}),
    "software": ("1684913614", {"category", "name", "in_website", "sort_order"}),
}
PAGES = {
    "news": ("_pages/about.md", "news-list", "news-state", ".news-item", "index.html"),
    "publications": ("_pages/publications.md", "pubs-list", "pubs-state", ".pub-card", "publications/index.html"),
    "projects": ("_pages/projects.md", "projects-list", "projects-state", ".sheet-card", "projects/index.html"),
    "students": ("_pages/students.md", "students-list", "students-state", ".sheet-card", "students/index.html"),
    "teaching": ("_pages/teaching.md", "teaching-list", "teaching-state", ".sheet-card", "teaching/index.html"),
    "software": ("_pages/software.md", "software-list", "software-state", ".sheet-card", "software/index.html"),
}
NAV_PATHS = ["/", "/publications/", "/projects/", "/students/", "/teaching/", "/software/", "/cv/"]
INDEXABLE_URLS = {
    "https://hharcolezi.github.io/",
    "https://hharcolezi.github.io/publications/",
    "https://hharcolezi.github.io/projects/",
    "https://hharcolezi.github.io/students/",
    "https://hharcolezi.github.io/teaching/",
    "https://hharcolezi.github.io/software/",
    # Public documents reported as excluded in Search Console. Listing them
    # supplies a discovery/canonical hint; it does not guarantee indexing.
    "https://hharcolezi.github.io/files/HHA_CV.pdf",
    "https://hharcolezi.github.io/files/2022_HHA_Thesis_UBFC_Presentation.pdf",
    "https://hharcolezi.github.io/files/2017_UNEMAT_Final_Work.pdf",
    "https://hharcolezi.github.io/files/2026_01_AAAI_Poster_MLE_RR.pdf",
    "https://hharcolezi.github.io/files/2025_10_ECAI_Anonymity_Fairness_Poster.pdf",
}
OBSOLETE_OUTPUTS = [
    "markdown/index.html",
    "non-menu-page/index.html",
    "misc/index.html",
    "portfolio/index.html",
    "talkmap.html",
    "page-archive/index.html",
    "collection-archive/index.html",
    "year-archive/index.html",
    "categories/index.html",
    "tags/index.html",
    "terms/index.html",
    "publication/geoind-predicting-art/index.html",
    "teaching/2014-spring-teaching-1/index.html",
    "teaching/2015-spring-teaching-1/index.html",
    "talks/2012-03-01-talk-1/index.html",
    "talks/2013-03-01-tutorial-1/index.html",
    "talks/2014-02-01-talk-2/index.html",
    "talks/2014-03-01-talk-3/index.html",
    "posts/2012/08/blog-post-1/index.html",
    "posts/2013/08/blog-post-2/index.html",
    "posts/2014/08/blog-post-3/index.html",
    "posts/2012/08/blog-post-4/index.html",
]
SOFTWARE_CATEGORIES = ["Libraries & Tools", "Datasets"]
FORMULA_ERRORS = {"#REF!", "#VALUE!", "#DIV/0!", "#N/A", "#NAME?", "#NUM!", "#ERROR!"}

class InvalidData(ValueError):
    pass


def key(value: str) -> str:
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower().strip()
    return re.sub(r"[^a-z0-9]+", "_", value).strip("_")


def h(value: object) -> str:
    # Keep authored content out of both HTML and Liquid's template language.
    return html.escape(str(value), quote=True).replace("{", "&#123;").replace("}", "&#125;")


def get(row: dict, *fields: str) -> str:
    return next((str(row[f]).strip() for f in fields if str(row.get(f, "")).strip()), "")


def boolean(value: object) -> bool:
    v = str(value).strip().lower()
    if v in {"true", "1", "yes", "y", "x"}:
        return True
    if v in {"false", "0", "no", "n", ""}:
        return False
    raise InvalidData(f"Unrecognized boolean {value!r}; use TRUE or FALSE.")


def public(row: dict) -> bool:
    return not boolean(row.get("not_on_website", ""))


def safe_url(value: str) -> str:
    value = str(value).strip()
    parsed = urlsplit(value)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname
            or parsed.username or parsed.password or re.search(r"[\x00-\x20]", value)):
        raise InvalidData("A website link must be an absolute HTTP(S) URL without credentials.")
    # The site's legacy HTTP links redirect to HTTPS. Publish the preferred
    # URL directly, without changing external hosts or nonstandard ports.
    if parsed.scheme == "http" and parsed.netloc.lower() == "hharcolezi.github.io":
        return parsed._replace(scheme="https").geturl()
    return value


def link(label: str, url: str = "") -> str:
    if not str(url).strip():
        return h(label)
    return f'<a href="{h(safe_url(url))}" target="_blank" rel="noopener noreferrer">{h(label)}</a>'


def rich(value: str) -> str:
    """Keep basic authored formatting; reject executable markup."""
    soup = BeautifulSoup(value, "html.parser")
    allowed = {"b", "strong", "i", "em", "sub", "sup", "br", "span", "p", "ul", "ol", "li", "a"}
    for node in list(soup.find_all(True)):
        if node.name in {"script", "style", "iframe", "object", "svg", "form"}:
            raise InvalidData("Executable markup is not permitted in Sheet content.")
        if node.name not in allowed:
            node.unwrap()
            continue
        url = node.get("href", "") if node.name == "a" else ""
        node.attrs = {}
        if url:
            node.attrs = {"href": safe_url(url), "target": "_blank", "rel": "noopener noreferrer"}
    return str(soup).replace("{", "&#123;").replace("}", "&#125;")


def news_text(text: str) -> str:
    """Same link notation as the news sheet; preserve text and newlines."""
    pattern = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)|<(https?://[^ <>]+)>")
    parts, end = [], 0
    for match in pattern.finditer(text):
        parts.append(h(text[end:match.start()]))
        parts.append(link(match[1] or match[3], match[2] or match[3]))
        end = match.end()
    parts.append(h(text[end:]))
    return "".join(parts).replace("\n", "<br>")


def parse_csv(text: str, name: str) -> list[dict[str, str]]:
    if text.lstrip().lower().startswith(("<!doctype", "<html")):
        raise InvalidData(f"{name}: Google returned an HTML/login page, not CSV.")
    lines = list(csv.reader(io.StringIO(text.lstrip("\ufeff")), strict=True))
    if not lines:
        raise InvalidData(f"{name}: empty response.")
    headers = [key(x) for x in lines[0]]
    nonempty = [x for x in headers if x]
    if len(nonempty) != len(set(nonempty)):
        raise InvalidData(f"{name}: duplicate column headings.")
    missing = SPECS[name][1] - set(headers)
    if missing:
        raise InvalidData(f"{name}: missing columns {sorted(missing)}.")
    rows = []
    for number, values in enumerate(lines[1:], 2):
        if len(values) > len(headers) and any(values[len(headers):]):
            raise InvalidData(f"{name}: row {number} has more values than headers.")
        # Whitespace in homepage text fragments is intentional.
        row = {header: values[i] if i < len(values) else "" for i, header in enumerate(headers) if header}
        if any(str(v).strip() in FORMULA_ERRORS for v in row.values()):
            raise InvalidData(f"{name}: row {number} contains a spreadsheet formula error.")
        if any(str(v).strip() for v in row.values()):
            rows.append(row)
    return rows


def download(name: str) -> str:
    gid = SPECS[name][0]
    url = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/gviz/tq?tqx=out:csv&headers=1&gid={gid}"
    error = None
    for attempt in range(3):
        try:
            request = Request(url, headers={"User-Agent": "HHA-monthly-static-website/1.0", "Cache-Control": "no-cache"})
            with urlopen(request, timeout=30) as response:
                content = response.read(4_000_001)
                if len(content) > 4_000_000:
                    raise InvalidData(f"{name}: unexpected response size.")
                return content.decode("utf-8-sig", errors="strict")
        except (OSError, UnicodeError) as exc:
            error = exc
            if attempt < 2:
                time.sleep(2 ** attempt)
    raise InvalidData(f"Could not fetch {name} after three attempts: {error}")


def number(value: str, default: int = 0) -> int:
    return int(value) if str(value).strip().isdigit() else default


def chip(value: str) -> str:
    return f'<span class="sheet-chip">{h(value)}</span>' if value else ""


def paragraph(label: str, value: str, *, markup: bool = False, muted: bool = False) -> str:
    if not value:
        return ""
    css = ' class="sheet-meta"' if muted else ""
    prefix = f"<strong>{h(label)}:</strong> " if label else ""
    return f"<p{css}>{prefix}{value if markup else h(value)}</p>"


def card(title: str, contents: str, chips: str = "") -> str:
    return f'<article class="sheet-card"><div>{chips}</div><h3>{title}</h3>{contents}</article>'


def section(title: str, content: str) -> str:
    return f'<section class="sheet-section"><h2>{h(title)}</h2><div class="sheet-grid">{content}</div></section>' if content else ""


def render_home(rows: list[dict]) -> dict[str, str]:
    allowed = {"about", "research", "background", "keyword", "position", "hero_summary", "focus"}
    groups = defaultdict(list)
    seen = set()
    for row in rows:
        label = get(row, "section").lower()
        if not label:
            continue
        if label not in allowed:
            raise InvalidData(f"homepage: unknown section {label!r}.")
        identity = (label, get(row, "sort_order"))
        if identity in seen:
            raise InvalidData(f"homepage: duplicate section/order {identity}.")
        seen.add(identity)
        groups[label].append(row)
    result = {}
    focus_icons = [
        ("fas fa-lock", "focus-blue"),
        ("fas fa-search", "focus-cyan"),
        ("fas fa-balance-scale", "focus-amber"),
        ("fas fa-globe", "focus-green"),
    ]
    for label in allowed:
        if not groups[label]:
            raise InvalidData(f"homepage: required section {label!r} is empty.")
        ordered = sorted(groups[label], key=lambda r: number(get(r, "sort_order")))
        if label == "keyword":
            result[label] = "".join(f'<span>{h(r.get("text_before", ""))}</span>' for r in ordered)
        elif label == "focus":
            items = []
            for idx, row in enumerate(ordered):
                icon, color = focus_icons[min(idx, len(focus_icons) - 1)]
                items.append(
                    f'<div class="research-focus-item">'
                    f'<span class="research-focus-item__icon {color}"><i class="{icon}" aria-hidden="true"></i></span>'
                    f'<div><strong>{h(row.get("text_before", ""))}</strong>'
                    f'<span>{h(row.get("text_after", ""))}</span></div></div>'
                )
            result[label] = "".join(items)
        else:
            fragments = []
            for row in ordered:
                # The owner deliberately made the position headline non-clickable.
                url = "" if label == "position" else get(row, "link_url")
                fragments.append(h(row.get("text_before", "")) + link(row.get("link_label", ""), url) + h(row.get("text_after", "")))
            result[label] = "".join(fragments)
        if not BeautifulSoup(result[label], "html.parser").get_text().strip():
            raise InvalidData(f"homepage: section {label!r} has no text.")
    return result


def visible_rows(name: str, rows: list[dict]) -> list[dict]:
    rows = [r for r in rows if public(r)]
    if name == "news":
        return [r for r in rows if get(r, "description", "news", "content", "news_html")]
    if name == "publications":
        return [r for r in rows if get(r, "title")]
    if name == "projects":
        return [r for r in rows if get(r, "title") and boolean(r.get("in_website", ""))]
    if name == "students":
        return [r for r in rows if get(r, "name")]
    if name == "teaching":
        return [
            r for r in rows
            if get(r, "course", "description")
            and key(get(r, "role")) == "principal_instructor"
        ]
    if name == "software":
        return [r for r in rows if get(r, "name") and get(r, "category") in SOFTWARE_CATEGORIES and boolean(r.get("in_website", ""))]
    return rows


def render_news(rows: list[dict]) -> str:
    out = []
    for row in sorted(rows, key=lambda r: get(r, "date"), reverse=True):
        date = get(row, "date")
        match = re.fullmatch(r"(\d{4})-(\d{2})(?:-\d{2})?", date)
        if not match or not 1 <= int(match[2]) <= 12:
            raise InvalidData("news: dates must use YYYY-MM-DD or YYYY-MM.")
        label = f"{['Jan','Feb','Mar','Apr','May','Jun','Jul','Aug','Sep','Oct','Nov','Dec'][int(match[2])-1]} {match[1]}"
        contents = rich(get(row, "news_html")) if get(row, "news_html") else news_text(get(row, "description", "news", "content"))
        out.append(f'<article class="news-item"><div class="news-date">{h(label)}</div><div class="news-content">{contents}</div></article>')

    visible = "".join(out[:5])
    extra = out[5:]
    if not extra:
        return visible
    return (
        visible
        + '<details class="news-more"><summary>Show all news '
        + f'<span>({len(extra)} more)</span></summary>'
        + '<div class="news-more__items">'
        + "".join(extra)
        + '</div></details>'
    )


def render_publications(rows: list[dict]) -> str:
    groups = defaultdict(list)

    resource_icons = {
        "PDF": "fas fa-file-pdf",
        "Code": "fas fa-code",
        "Dataset": "fas fa-database",
        "Slides": "fas fa-images",
        "Poster": "fas fa-image",
        "Video": "fas fa-video",
    }

    def resource(label: str, url: str) -> str:
        if not url:
            return ""
        icon = resource_icons.get(label, "fas fa-link")
        return (
            f'<a class="pub-resource pub-resource--{h(key(label))}" href="{h(safe_url(url))}" '
            f'target="_blank" rel="noopener noreferrer">'
            f'<i class="{h(icon)}" aria-hidden="true"></i><span>{h(label)}</span></a>'
        )

    for row in sorted(rows, key=lambda r: get(r, "pub_date", "year"), reverse=True):
        category = get(row, "category")
        technical = any(s in category.lower() for s in ("thesis", "technical report"))
        group = "Technical Reports" if technical else get(row, "year")
        if not group:
            raise InvalidData("publications: a visible publication is missing its year.")

        year = get(row, "year") or "technical-report"
        title = rich(get(row, "title"))
        authors = rich(get(row, "authors"))
        venue = get(row, "venue")
        venue_url = get(row, "url_pub", "url")
        venue_html = link(venue, venue_url) if venue and venue_url else h(venue)

        links = []
        for field, label in (
            ("pdf", "PDF"),
            ("code", "Code"),
            ("dataset", "Dataset"),
            ("slides", "Slides"),
            ("poster", "Poster"),
            ("video", "Video"),
        ):
            if get(row, field):
                links.append(resource(label, get(row, field)))

        award = get(row, "awards")
        award_html = f'<span class="pub-award-inline">★ {h(award)}</span>' if award else ""

        bib = get(row, "bib_entry")
        bib_html = (
            f'<details class="pub-bibtex"><summary>BibTeX</summary><pre>{h(bib)}</pre></details>'
            if bib else ""
        )

        groups[group].append(
            f'<article class="pub-card" data-year="{h(year)}" data-type="{h(key(category).replace("_", "-") or "publication")}">'
            f'<h3 class="pub-title">{title}</h3>'
            f'<div class="pub-authors">{authors}</div>'
            f'<div class="pub-venue-line">{venue_html}{award_html}</div>'
            f'<div class="pub-links">{"".join(links)}</div>'
            f'{bib_html}</article>'
        )

    ordered = sorted((x for x in groups if x != "Technical Reports"), reverse=True)
    if "Technical Reports" in groups:
        ordered.append("Technical Reports")

    sections = []
    for group in ordered:
        count = len(groups[group])
        anchor = 'pub-technical-reports' if group == 'Technical Reports' else f'pub-{group}'
        sections.append(
            f'<section class="pub-year-group" id="{h(anchor)}">'
            f'<h2 class="pub-year-heading">{h(group)} <span class="pub-year-count">({count})</span></h2>'
            f'<div class="pub-year-list">{"".join(groups[group])}</div></section>'
        )
    return "".join(sections)

def render_featured_publications(rows: list[dict]) -> str:
    selected = [r for r in rows if boolean(r.get("featured_home", ""))]
    if not selected:
        raise InvalidData("publications: no rows are selected for the homepage; check featured_home.")
    if len(selected) > 4:
        raise InvalidData("publications: keep featured_home to at most four papers.")

    def small_link(label: str, url: str, icon: str) -> str:
        if not url:
            return ""
        return (
            f'<a href="{h(safe_url(url))}" target="_blank" rel="noopener noreferrer">'
            f'<i class="{icon}" aria-hidden="true"></i>{h(label)}</a>'
        )

    cards = []
    for row in sorted(selected, key=lambda r: get(r, "pub_date", "year"), reverse=True):
        venue = get(row, "venue")
        title = get(row, "title")
        title_html = link(title, get(row, "url_pub")) if get(row, "url_pub") else h(title)
        links = "".join(filter(None, [
            small_link("PDF", get(row, "pdf"), "fas fa-file-pdf"),
            small_link("Code", get(row, "code"), "fas fa-code"),
            small_link("Slides", get(row, "slides"), "fas fa-images"),
            small_link("Poster", get(row, "poster"), "fas fa-image"),
            small_link("Video", get(row, "video"), "fas fa-video"),
        ]))
        cards.append(
            f'<article class="featured-pub-card">'
            f'<span class="featured-pub-badge">{h(venue or get(row, "year"))}</span>'
            f'<h3>{title_html}</h3>'
            f'<p class="featured-pub-authors">{rich(get(row, "authors"))}</p>'
            f'<div class="featured-pub-links">{links}</div>'
            f'</article>'
        )
    return "".join(cards)


def render_projects(rows: list[dict]) -> str:
    groups = {"Current Projects": [], "Past Projects": []}
    this_year = datetime.now(timezone.utc).year
    for row in sorted(rows, key=lambda r: get(r, "date"), reverse=True):
        years = re.findall(r"\d{4}", get(row, "period"))
        current = not years or int(years[-1]) >= this_year or "present" in get(row, "period").lower()
        title = link(get(row, "title"), get(row, "project_url"))
        meta_parts = [x for x in (get(row, "period"), get(row, "organization"), get(row, "role")) if x]
        meta = " · ".join(meta_parts)
        scope = get(row, "scope")
        links = []
        if get(row, "program_url"):
            links.append(link("Program", get(row, "program_url")))
        if get(row, "project_url"):
            links.append(link("Project", get(row, "project_url")))
        card_html = (
            f'<article class="sheet-card"><h3>{title}</h3>'
            f'{f"<div class=\"soft-row-meta\">{h(meta)}</div>" if meta else ""}'
            f'{f"<p class=\"soft-row-desc\">{h(scope)}</p>" if scope else ""}'
            f'{f"<div class=\"soft-inline-links\">{"".join(links)}</div>" if links else ""}'
            f'</article>'
        )
        groups["Current Projects" if current else "Past Projects"].append(card_html)

    return "".join(
        f'<section class="soft-section"><h2>{h(title)}</h2><div class="soft-list">{"".join(cards)}</div></section>'
        for title, cards in groups.items() if cards
    )

def student_group(level: str) -> tuple[int, str]:
    v = level.lower().replace(".", "")
    if "phd" in v:
        return 0, "PhD Students"
    if "master" in v or "meng" in v or "msc" in v:
        return 1, "Master's Students"
    if "bachelor" in v or "beng" in v or "bsc" in v:
        return 2, "Bachelor Students"
    return 3, level or "Students"


def student_period(row: dict) -> str:
    period = get(row, "period")
    if not period:
        period = get(row, "year")
        if period and not boolean(row.get("completed", "")):
            period += " - present"
    period = re.sub(r"\s*(?:--?|[–—])\s*", "–", period)
    return re.sub(r"\bpresent\b", "present", period, flags=re.I)


def student_sort_key(row: dict) -> tuple[bool, int, int, str]:
    completed = boolean(row.get("completed", ""))
    years = [int(year) for year in re.findall(r"\b\d{4}\b", student_period(row))]
    start = years[0] if years else 0
    latest = years[-1] if completed and years else start
    return completed, -latest, -start, get(row, "name").casefold()


def render_students(rows: list[dict]) -> str:
    groups = {False: defaultdict(list), True: defaultdict(list)}
    for row in sorted(rows, key=student_sort_key):
        alumni = boolean(row.get("completed", ""))
        degree = student_group(get(row, "level"))
        name = link(get(row, "name"), get(row, "profile_url"))
        period = student_period(row)
        period_html = f' <span class="person-period">({h(period)})</span>' if period else ""
        award = get(row, "award")
        award_html = ""
        if award:
            award_text = link(award, get(row, "award_url")) if get(row, "award_url") else h(award)
            award_html = f'<span class="person-award">★ {award_text}</span>'
        groups[alumni][degree].append(
            f'<article class="sheet-card"><div class="person-name">{name}{period_html}</div>{award_html}</article>'
        )

    output = []
    for alumni, title in ((False, "Current Students"), (True, "Alumni")):
        if not groups[alumni]:
            continue
        subgroups = []
        for group in sorted(groups[alumni]):
            subgroups.append(
                f'<h3>{h(group[1])}</h3><div class="soft-list people-list">{"".join(groups[alumni][group])}</div>'
            )
        output.append(f'<section class="soft-section"><h2>{title}</h2>{"".join(subgroups)}</section>')
    return "".join(output)

def teaching_level(program: str) -> str:
    value = key(program)
    # Check undergraduate first because "undergraduate" contains "graduate".
    if any(token in value for token in ("undergraduate", "engineer", "bachelor", "beng", "bsc")):
        return "Undergraduate"
    if any(token in value for token in ("master", "msc", "meng", "phd", "doctor", "graduate")):
        return "Graduate"
    return ""


def render_teaching(rows: list[dict]) -> str:
    groups = defaultdict(list)
    for row in rows:
        course = h(get(row, "course", "description"))
        institution = link(get(row, "institution", "organization"), get(row, "institution_url"))
        session = get(row, "period")
        level = teaching_level(get(row, "program"))

        meta_parts = [part for part in (institution, h(session), h(level)) if part]
        groups[get(row, "year")].append(
            f'<article class="sheet-card"><h3>{course}</h3>'
            f'<div class="soft-row-meta">{" · ".join(meta_parts)}</div>'
            f'</article>'
        )

    return "".join(
        f'<section class="soft-section"><h2>{h(year)}</h2><div class="soft-list">{"".join(groups[year])}</div></section>'
        for year in sorted(groups, reverse=True)
    )

def render_software(rows: list[dict]) -> str:
    groups = defaultdict(list)
    for row in sorted(rows, key=lambda r: number(get(r, "sort_order"), 999)):
        links = []
        for field, label in (("github", "GitHub"), ("pypi", "PyPI"), ("paper", "Paper"), ("arxiv", "arXiv"), ("data_url", "Data")):
            if get(row, field):
                links.append(link(label, get(row, field)))
        groups[get(row, "category")].append(
            f'<article class="sheet-card"><h3>{h(get(row, "name"))}</h3>'
            f'{f"<p class=\"soft-row-desc\">{h(get(row, "description"))}</p>" if get(row, "description") else ""}'
            f'{f"<div class=\"soft-inline-links\">{"".join(links)}</div>" if links else ""}'
            f'</article>'
        )

    return "".join(
        f'<section class="soft-section"><h2>{h(name)}</h2><div class="soft-list">{"".join(groups[name])}</div></section>'
        for name in SOFTWARE_CATEGORIES if groups[name]
    )

RENDERERS = {"news": render_news, "publications": render_publications, "projects": render_projects, "students": render_students, "teaching": render_teaching, "software": render_software}

def replace_sections(source: str, updates: dict[str, str], states: list[str]) -> str:
    parts = source.split("---", 2)
    if len(parts) != 3 or parts[0].strip():
        raise InvalidData("A page is missing its Jekyll front matter.")
    soup = BeautifulSoup(parts[2], "html.parser")
    for script in soup.find_all("script"):
        if any(t in str(script) for t in ("google-sheet-utils", "HHASheets", "CSV_URL", SHEET_ID, "/gviz/tq")):
            script.decompose()
    for name in states:
        node = soup.find(id=name)
        if node:
            node.decompose()
    replacements = {}
    for name, content in updates.items():
        node = soup.find(id=name)
        if node is None:
            raise InvalidData(f"Required page element #{name} is missing; refusing to publish.")
        marker = f"HHA_BUILD_SLOT_{hashlib.sha256(name.encode()).hexdigest()}"
        if marker in source:
            raise InvalidData("Unexpected replacement marker.")
        node.clear()
        node.append(marker)
        replacements[marker] = content
    result = "---" + parts[1] + "---" + str(soup)
    for marker, content in replacements.items():
        result = result.replace(marker, content)
    return result


def prepare(root: Path, fixtures: Path | None = None) -> None:
    data = {name: parse_csv((fixtures / f"{name}.csv").read_text(encoding="utf-8") if fixtures else download(name), name) for name in SPECS}
    home = render_home(data["homepage"])
    report = {"schema": 1, "generated_at": datetime.now(timezone.utc).isoformat(), "source_commit": os.getenv("GITHUB_SHA", "local"), "counts": {}, "homepage": home, "labels": {}}
    pending = {}
    # Generate everything successfully before changing any source file.
    for name, (path, target, state, _, _) in PAGES.items():
        rows = visible_rows(name, data[name])
        if not rows:
            raise InvalidData(f"{name}: no visible records; refusing to replace a working page with an empty one.")
        report["counts"][name] = len(rows)
        label_key = {"news": "description", "students": "name", "software": "name", "teaching": "course"}.get(name, "title")
        report["labels"][name] = [get(r, label_key) for r in rows]
        if name == "students":
            report["student_periods"] = {get(r, "name"): student_period(r) for r in rows}
        updates = {target: RENDERERS[name](rows)}
        if name == "news":
            updates.update({
                "profile-about": home["about"],
                "profile-research": home["research"],
                "profile-background": home["background"],
                "profile-position": home["position"],
                "profile-hero-summary": home["hero_summary"],
                "profile-keywords": home["keyword"],
                "research-focus-list": home["focus"],
            })
        pending[root / path] = replace_sections((root / path).read_text(encoding="utf-8"), updates, [state])
    for path, content in pending.items():
        path.write_text(content, encoding="utf-8")
    report_path = root / "_automation-output" / "report.json"
    report_path.parent.mkdir(exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"counts": report["counts"], "homepage_sections": sorted(home)}, indent=2))


def text_normalized(markup: str) -> str:
    return " ".join(BeautifulSoup(markup, "html.parser").get_text().split())


def verify(site: Path, report_path: Path) -> None:
    report = json.loads(report_path.read_text(encoding="utf-8"))
    for name, (_, target, _, selector, filename) in PAGES.items():
        path = site / filename
        if not path.is_file():
            raise InvalidData(f"Jekyll did not produce {filename}.")
        soup = BeautifulSoup(path.read_text(encoding="utf-8"), "html.parser")
        root = soup.find(id=target)
        if root is None or len(root.select(selector)) != report["counts"][name]:
            raise InvalidData(f"{filename}: rendered record count does not match the live Sheet.")
        for label in report["labels"][name]:
            if name != "news" and text_normalized(label) not in text_normalized(str(root)):
                raise InvalidData(f"{filename}: a title/name disappeared during the build.")
        nav = [urlsplit(a.get("href", "")).path for a in soup.select("#site-nav .visible-links a")]
        if nav != NAV_PATHS:
            raise InvalidData(f"{filename}: navigation differs from the approved shared menu: {nav}.")
        for script in soup.find_all("script"):
            if any(t in str(script) for t in ("google-sheet-utils", "HHASheets", "CSV_URL", SHEET_ID, "/gviz/tq")):
                raise InvalidData(f"{filename}: browser-time Sheet code is still present.")
        for anchor in root.select("a[href]"):
            if safe_url(anchor["href"]) != anchor["href"]:
                raise InvalidData(f"{filename}: an internal link still uses a non-canonical URL.")
    home = BeautifulSoup((site / "index.html").read_text(encoding="utf-8"), "html.parser")
    home_bindings = {
        "about": "profile-about",
        "research": "profile-research",
        "background": "profile-background",
        "position": "profile-position",
        "hero_summary": "profile-hero-summary",
        "focus": "research-focus-list",
    }
    for name, node_id in home_bindings.items():
        node = home.find(id=node_id)
        expected = BeautifulSoup(report["homepage"][name], "html.parser")
        if node is None or text_normalized(str(node)) != text_normalized(str(expected)):
            raise InvalidData(f"Homepage {name} wording differs from its Sheet text.")
        if [a.get("href") for a in node.select("a")] != [a.get("href") for a in expected.select("a")]:
            raise InvalidData(f"Homepage {name} hyperlinks differ from the Sheet.")
    if home.select_one("#profile-position a"):
        raise InvalidData("The non-clickable position headline was changed into a link.")
    for resource in ("files/HHA_CV.pdf", "images/HHA_profile.png", "assets/css/sheet-cards.css", "assets/css/theme-toggle.css", "assets/js/main.min.js", "assets/js/theme-toggle.js"):
        if not (site / resource).is_file():
            raise InvalidData(f"Missing existing site resource: {resource}.")
    cv_page = site / "cv/index.html"
    if not cv_page.is_file():
        raise InvalidData("Jekyll did not produce the CV redirect page.")
    cv_html = cv_page.read_text(encoding="utf-8")
    if "<!doctype html>" not in cv_html.lower():
        raise InvalidData("CV route is not a standalone HTML redirect page.")
    if "https://hharcolezi.github.io/files/HHA_CV.pdf" not in cv_html:
        raise InvalidData("CV route no longer points to the compiled PDF.")
    if "<main" in cv_html.lower() or 'class="archive"' in cv_html.lower():
        raise InvalidData("CV redirect was wrapped in the site layout instead of staying standalone.")
    if (site / "talks/index.html").exists() or (site / "academic/index.html").exists():
        raise InvalidData("A removed Talks/Academic route has reappeared.")

    sitemap_path = site / "sitemap.xml"
    if not sitemap_path.is_file():
        raise InvalidData("Missing sitemap.xml.")
    try:
        sitemap_root = ET.fromstring(sitemap_path.read_text(encoding="utf-8"))
    except ET.ParseError as exc:
        raise InvalidData(f"sitemap.xml is not valid XML: {exc}") from exc
    ns = {"sm": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    sitemap_urls = {node.text.strip() for node in sitemap_root.findall(".//sm:loc", ns) if node.text}
    if sitemap_urls != INDEXABLE_URLS:
        raise InvalidData(
            "sitemap.xml differs from the intended canonical public pages: "
            f"expected {sorted(INDEXABLE_URLS)}, found {sorted(sitemap_urls)}"
        )
    for url in sitemap_urls:
        path = urlsplit(url).path
        if path.endswith(".pdf") and not (site / path.lstrip("/")).is_file():
            raise InvalidData(f"Sitemap references a missing public PDF: {path}.")

    robots_path = site / "robots.txt"
    if not robots_path.is_file():
        raise InvalidData("Missing robots.txt.")
    robots = robots_path.read_text(encoding="utf-8")
    if "User-agent: *" not in robots or "Sitemap: https://hharcolezi.github.io/sitemap.xml" not in robots:
        raise InvalidData("robots.txt does not advertise the canonical sitemap.")

    for obsolete in OBSOLETE_OUTPUTS:
        if (site / obsolete).exists():
            raise InvalidData(f"Obsolete AcademicPages/demo URL is still being published: {obsolete}")

    for alias in ("about/index.html", "about.html", "projects.html", "students.html", "resume/index.html"):
        if (site / alias).exists():
            raise InvalidData(f"Obsolete redirect alias is still being published: {alias}")

    if (site / "_automation").exists() or (site / "_automation-output").exists():
        raise InvalidData("Build internals were copied into the public site.")
    manifest = {k: report[k] for k in ("schema", "generated_at", "source_commit", "counts")}
    (site / "website-build.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("Static-site validation passed: content, links, counts, navigation and assets.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "verify"])
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--site", type=Path, default=Path("_site"))
    parser.add_argument("--fixtures", type=Path)
    args = parser.parse_args()
    if args.command == "prepare":
        prepare(args.root.resolve(), args.fixtures)
    else:
        verify(args.site.resolve(), args.root / "_automation-output/report.json")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"::error::{exc}", file=sys.stderr)
        sys.exit(1)
