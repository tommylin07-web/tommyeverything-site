#!/usr/bin/env python3
"""Update tommyeverything.com when the BlackBear RSS publishes an episode.

Reads https://s1.proxy.wavpub.com/blackbearpodcasting.xml. If the newest
episode is already on the site, this exits without editing files. Otherwise
it updates the same public fields as the Monday hand-edit: episode counts,
the latest on-air row, the BlackBear milestone and related links, every
footer date, and sitemap lastmod values.

The public episode number is not the RSS item count and not itunes:episode.
The feed's itunes:episode values run backwards (newest is 1), and the feed
is missing at least one episode the official archive already lists (EP196
as of 2026-12-07: 196 RSS items, archive "共 197 期"). The number comes
from a title match on https://blackbearpodcast.com/episodes/ when that
page is available, otherwise from the site's current count plus one.

https://blackbearpodcast.com/ep/{n}/ is used only after a GET returns
HTTP 200, the final host is blackbearpodcast.com, and the body contains
both the episode title and EP{n}. Anything else keeps the RSS <link>
(Ximalaya) after that URL itself returns HTTP 200. If neither URL is
usable, the run writes nothing and waits for the next schedule.

Never edited, even on a real bump:
- transcript claims 「前 195 期全文转写」, "First 195 episodes transcribed",
  and "first 195 episodes transcribed and searchable"
- 鹭誌 / New Amoyer (2027年1月1日创刊 / Launching 1 January 2027)
- 新马探校 (连载中 · 1/10, LIS / 2026-08-07, EP195 prequel)
- the decorative SVG wave path that contains T196 22

See scripts/BLACKBEAR_RSS.md.
"""

from __future__ import annotations

import argparse
import html
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

RSS_URL = "https://s1.proxy.wavpub.com/blackbearpodcasting.xml"
ARCHIVE_URL = "https://blackbearpodcast.com/episodes/"
UA = "tommyeverything-blackbear-sync/1.0 (+https://tommyeverything.com)"
SHANGHAI = ZoneInfo("Asia/Shanghai")
ITUNES = "http://www.itunes.com/dtds/podcast-1.0.dtd"

# One run will not invent a long backlog. The on-air list only grows;
# it is not trimmed, so a bug cannot dump the whole feed onto the homepage.
MAX_NEW_PER_RUN = 8

PROTECTED = (
    "前 195 期全文转写",
    "First 195 episodes transcribed",
    "first 195 episodes transcribed and searchable",
    "T196 22",
    "2027年1月1日创刊",
    "Launching 1 January 2027",
    "连载中 · 1/10",
    "Ongoing · 1/10",
    "2026-08-07",
    "前传：黑熊电台 EP195",
    "The prequel: BlackBear EP195",
    "想听前传，看黑熊电台 EP195",
    "For the prequel, listen to BlackBear EP195",
    "https://blackbearpodcast.com/ep/195/",
    "https://blackbearpodcast.com/ep/1/",
    "https://blackbearpodcast.com/ep/116/",
)

ZH_COUNT_RE = re.compile(r"播客本体 · (\d+) 期 · 双周更")
EN_COUNT_RE = re.compile(r"The podcast · (\d+) eps · biweekly")
ROW_RE = re.compile(
    r'<a class="row" href="([^"]+)" target="_blank" rel="noopener">'
    r'<span class="date">(\d{4}-\d{2}-\d{2})</span><h4>(.*?)</h4></a>'
)
ZH_LINKS_RE = re.compile(
    r'<ul class="detail-links"> <li><a href="https://blackbearpodcast.com" '
    r'target="_blank" rel="noopener">官网（(?:前 )?\d+ 期全集） ↗</a></li>'
    r'<li><a href="[^"]+" target="_blank" rel="noopener">'
    r'(?:官网|喜马拉雅|小宇宙|收听页) · 第 \d+ 期 ↗</a></li>'
)
EN_LINKS_RE = re.compile(
    r'<ul class="detail-links"> <li><a href="https://blackbearpodcast.com" '
    r'target="_blank" rel="noopener">Website \((?:all|first) \d+ episodes\) ↗</a></li>'
    r'<li><a href="[^"]+" target="_blank" rel="noopener">'
    r'(?:Official site|Ximalaya|Xiaoyuzhou|Listen) · Episode \d+ ↗</a></li>'
)
ZH_SIDE_RE = re.compile(
    r'(<span class="oa">ON AIR</span><p>)这家公司的起点。[^<]*(</p>)'
)
EN_SIDE_RE = re.compile(
    r'(<span class="oa">ON AIR</span><p>)Where this company began\.[^<]*(</p>)'
)
FOOTER_ZH_RE = re.compile(r"(<span class=\"updated\">最近更新 )\d{4}-\d{2}-\d{2}(</span>)")
FOOTER_EN_RE = re.compile(r"(<span class=\"updated\">Last updated )\d{4}-\d{2}-\d{2}(</span>)")
LASTMOD_RE = re.compile(r"<lastmod>\d{4}-\d{2}-\d{2}</lastmod>")


class SyncError(RuntimeError):
    """The tree is not in the shape this updater knows how to edit."""


@dataclass(frozen=True)
class RssItem:
    title: str
    link: str
    published: date
    episode_type: str


@dataclass(frozen=True)
class Archive:
    title_to_num: dict[str, int]
    declared_count: int | None


@dataclass(frozen=True)
class Site:
    count: int
    latest_title: str
    latest_date: date
    latest_href: str
    onair_titles: frozenset[str]


@dataclass(frozen=True)
class Planned:
    number: int
    title: str
    published: date
    href: str
    kind: str  # "official" or "ximalaya"
    official_complete: int


@dataclass(frozen=True)
class Result:
    status: str  # NO_CHANGE, UPDATED, DRY_RUN
    reason: str
    subject: str = ""
    body: str = ""


Probe = Callable[[str], tuple[int, str, str]]
ArchiveLoader = Callable[[], Archive | None]


def normalize(value: str) -> str:
    text = html.unescape(value).replace("\u00a0", "").replace("\u3000", "")
    text = re.sub(r"\s+", "", text)
    return text.translate(str.maketrans({
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "—": "-",
        "–": "-",
        "－": "-",
        "，": ",",
        "。": ".",
        "：": ":",
        "（": "(",
        "）": ")",
    })).casefold()


def official_url(number: int) -> str:
    if number < 1 or number > 10000:
        raise SyncError(f"refusing episode number {number}")
    return f"https://blackbearpodcast.com/ep/{number}/"


def canon_url(url: str) -> str:
    return url.split("#", 1)[0].split("?", 1)[0].rstrip("/")


def https_url(url: str) -> str | None:
    cleaned = html.unescape(url).strip()
    parsed = urllib.parse.urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc:
        return None
    return cleaned


def platform_labels(url: str) -> tuple[str, str]:
    host = urllib.parse.urlparse(url).netloc.lower()
    if "ximalaya.com" in host:
        return "喜马拉雅", "Ximalaya"
    if "xiaoyuzhoufm.com" in host:
        return "小宇宙", "Xiaoyuzhou"
    return "收听页", "Listen"


def fetch(url: str, timeout: float = 45) -> tuple[int, str, str]:
    import time

    request = urllib.request.Request(url, headers={"User-Agent": UA})
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                body = response.read(2_000_000).decode("utf-8", "replace")
                return response.status, body, response.geturl()
        except urllib.error.HTTPError as error:
            raw = error.read(200_000).decode("utf-8", "replace")
            return error.code, raw, url
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = error
            if attempt == 0:
                time.sleep(2)
    raise SyncError(f"fetch failed for {url}: {last_error}")


def parse_rss(payload: bytes) -> list[RssItem]:
    import xml.etree.ElementTree as ET

    try:
        root = ET.fromstring(payload)
    except ET.ParseError as error:
        raise SyncError(f"RSS is not valid XML: {error}") from error
    channel = root.find("channel")
    if channel is None:
        raise SyncError("RSS has no channel")
    items: list[RssItem] = []
    for node in channel.findall("item"):
        title = (node.findtext("title") or "").strip()
        link = (node.findtext("link") or "").strip()
        pub = (node.findtext("pubDate") or "").strip()
        kind = (node.findtext(f"{{{ITUNES}}}episodeType") or "full").strip().lower()
        if not title or not pub:
            continue
        try:
            published = parsedate_to_datetime(pub).astimezone(SHANGHAI).date()
        except (TypeError, ValueError, IndexError):
            continue
        items.append(RssItem(title=title, link=link, published=published, episode_type=kind))
    if not items:
        raise SyncError("RSS contained no dated episodes")
    return items


def parse_archive(page: str) -> Archive:
    titles: dict[str, int] = {}
    for tag in re.findall(r"<a\b[^>]*>", page):
        href_match = re.search(r'href="([^"]+)"', tag)
        title_match = re.search(r'data-title="([^"]*)"', tag)
        if href_match is None or title_match is None:
            continue
        number_match = re.search(r"/ep/(\d+)/", href_match.group(1))
        if number_match is None:
            continue
        titles[normalize(html.unescape(title_match.group(1)))] = int(number_match.group(1))
    declared = None
    match = re.search(r"共\s*(\d+)\s*期", page)
    if match:
        declared = int(match.group(1))
    return Archive(title_to_num=titles, declared_count=declared)


def html_files(root: Path) -> list[Path]:
    files = [
        path
        for path in root.glob("**/*.html")
        if ".git" not in path.parts and "scripts" not in path.parts
    ]
    if len(files) < 4:
        raise SyncError(f"expected the static site under {root}, found {len(files)} html files")
    return files


def load_tree(root: Path) -> dict[str, str]:
    tree: dict[str, str] = {}
    for path in html_files(root):
        tree[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    for name in ("sitemap-0.xml", "sitemap-index.xml", "CHANGELOG.md"):
        path = root / name
        if not path.is_file():
            raise SyncError(f"missing {name}")
        tree[name] = path.read_text(encoding="utf-8")
    return tree


def read_site(tree: dict[str, str]) -> Site:
    counts: list[int] = []
    for name, pattern in (
        ("index.html", ZH_COUNT_RE),
        ("p/blackbear/index.html", ZH_COUNT_RE),
        ("en/index.html", EN_COUNT_RE),
        ("en/p/blackbear/index.html", EN_COUNT_RE),
    ):
        found = [int(value) for value in pattern.findall(tree[name])]
        if not found:
            raise SyncError(f"{name} has no BlackBear episode count")
        counts.extend(found)
    if len(set(counts)) != 1:
        raise SyncError(f"episode counts disagree: {counts}")
    rows = []
    titles: set[str] = set()
    for name in ("index.html", "en/index.html"):
        found = list(ROW_RE.finditer(tree[name]))
        if not found:
            raise SyncError(f"{name} has no on-air rows")
        href, row_date, title = found[0].group(1), found[0].group(2), html.unescape(found[0].group(3))
        rows.append((href, row_date, normalize(title), title))
        titles.update(normalize(html.unescape(match.group(3))) for match in found)
    if len({(canon_url(href), row_date, key) for href, row_date, key, _title in rows}) != 1:
        raise SyncError("Chinese and English homepages disagree on the latest on-air row")
    href, row_date, _key, title = rows[0]
    return Site(
        count=counts[0],
        latest_title=title,
        latest_date=date.fromisoformat(row_date),
        latest_href=html.unescape(href),
        onair_titles=frozenset(titles),
    )


def newest_item(items: list[RssItem]) -> RssItem:
    eligible = [item for item in items if item.episode_type not in {"trailer", "bonus"}]
    if not eligible:
        raise SyncError("RSS has no full episodes")
    return max(eligible, key=lambda item: (item.published, item.title))


def official_page_ok(status: int, body: str, final_url: str, title: str, number: int) -> bool:
    if status != 200:
        return False
    parsed = urllib.parse.urlparse(final_url)
    if parsed.scheme != "https" or parsed.netloc != "blackbearpodcast.com":
        return False
    if not parsed.path.rstrip("/").endswith(f"/ep/{number}"):
        return False
    if title not in body and normalize(title) not in normalize(body):
        return False
    return f"EP{number}" in body


def choose_link(item: RssItem, number: int, probe: Probe) -> tuple[str, str] | None:
    official = official_url(number)
    status, body, final = probe(official)
    if official_page_ok(status, body, final, item.title, number):
        return official, "official"
    fallback = https_url(item.link)
    if fallback is None:
        return None
    if canon_url(fallback) == canon_url(official):
        return None
    status, _body, final = probe(fallback)
    final_parsed = urllib.parse.urlparse(final)
    if status == 200 and final_parsed.scheme == "https":
        return fallback, "fallback"
    return None


def assign_numbers(site: Site, items: list[RssItem], archive: Archive | None) -> list[tuple[RssItem, int]]:
    chosen: list[tuple[RssItem, int | None]] = []
    seen: set[str] = set()
    for item in items:
        if item.episode_type in {"trailer", "bonus"}:
            continue
        key = normalize(item.title)
        if not key or key in seen or key in site.onair_titles:
            continue
        seen.add(key)
        archived = archive.title_to_num.get(key) if archive else None
        if archived is not None and archived <= site.count:
            continue
        if archived is None and item.published <= site.latest_date:
            continue
        if archived is None and normalize(item.title) == normalize(site.latest_title):
            continue
        chosen.append((item, archived))
    chosen.sort(key=lambda pair: (pair[0].published, pair[1] or 10**9, pair[0].title))
    assigned: list[tuple[RssItem, int]] = []
    used: set[int] = set()
    cursor = site.count + 1
    for item, archived in chosen:
        if archived is None:
            while cursor in used:
                cursor += 1
            number = cursor
            cursor += 1
        else:
            number = archived
            used.add(number)
            cursor = max(cursor, number + 1)
        assigned.append((item, number))
    return assigned


def numbers_are_contiguous(site_count: int, numbers: list[int]) -> bool:
    expected = list(range(site_count + 1, site_count + 1 + len(numbers)))
    return numbers == expected


def official_complete_count(site: Site, archive: Archive | None) -> int:
    if archive and archive.declared_count is not None and archive.declared_count >= site.count:
        return archive.declared_count
    return site.count


def build_plan(
    site: Site,
    items: list[RssItem],
    archive: Archive | None,
    probe: Probe,
) -> list[Planned] | None:
    """Return episodes to publish, or None when the site should stay as it is.

    A None return with the newest RSS item already matching an official link
    is the steady state. Returning an empty plan is not used; callers turn
    'waiting for a real URL' into a no-change result before this returns.
    """
    pending = assign_numbers(site, items, archive)
    if not pending:
        return None
    if len(pending) > MAX_NEW_PER_RUN:
        pending = pending[:MAX_NEW_PER_RUN]
    complete = official_complete_count(site, archive)
    publishable: list[Planned] = []
    for item, number in pending:
        if number <= site.count or number > site.count + MAX_NEW_PER_RUN:
            raise SyncError(
                f"refusing episode number {number}; site is at {site.count} "
                f"and one run accepts at most +{MAX_NEW_PER_RUN}"
            )
        link = choose_link(item, number, probe)
        if link is None:
            print(
                f"waiting: EP{number} {item.title!r} has no official HTTP 200 "
                "and no working RSS link",
                file=sys.stderr,
            )
            break
        href, kind = link
        publishable.append(Planned(
            number=number,
            title=item.title,
            published=item.published,
            href=href,
            kind=kind,
            official_complete=complete,
        ))
    if not publishable:
        return None
    numbers = [episode.number for episode in publishable]
    if not numbers_are_contiguous(site.count, numbers):
        raise SyncError(
            f"episode numbers {numbers} are not contiguous after {site.count}; "
            "leaving the site unchanged"
        )
    return publishable


def needs_archive(site: Site, items: list[RssItem]) -> bool:
    newest = newest_item(items)
    if normalize(newest.title) == normalize(site.latest_title) and newest.published <= site.latest_date:
        return False
    return True


def upgrade_needed(site: Site) -> bool:
    return canon_url(site.latest_href) != canon_url(official_url(site.count))


def must_replace(text: str, old: str, new: str, expected: int, label: str) -> str:
    found = text.count(old)
    if found != expected:
        raise SyncError(f"{label}: expected {expected} of {old!r}, found {found}")
    return text.replace(old, new)


def bump_counts(tree: dict[str, str], old: int, new: int) -> None:
    if old == new:
        return
    em = "\u2014"
    zh_index = tree["index.html"]
    zh_index = must_replace(zh_index, f"播客本体 · {old} 期 · 双周更", f"播客本体 · {new} 期 · 双周更", 2, "zh homepage status")
    zh_index = must_replace(zh_index, f'<div class="num">{old} 期</div>', f'<div class="num">{new} 期</div>', 1, "zh homepage ledger")
    zh_index = must_replace(
        zh_index,
        f"年开播的厦门话题播客，{old} 期、双周更",
        f"年开播的厦门话题播客，{new} 期、双周更",
        1,
        "zh homepage room",
    )
    tree["index.html"] = zh_index

    zh_bb = tree["p/blackbear/index.html"]
    zh_bb = must_replace(
        zh_bb,
        f"年开播的厦门话题播客，{old} 期、双周更",
        f"年开播的厦门话题播客，{new} 期、双周更",
        4,
        "zh blackbear descriptions",
    )
    zh_bb = must_replace(zh_bb, f"播客本体 · {old} 期 · 双周更", f"播客本体 · {new} 期 · 双周更", 1, "zh blackbear status")
    zh_bb = must_replace(
        zh_bb,
        f'<span class="fact">{old} 期 · 8 年双周更</span>',
        f'<span class="fact">{new} 期 · 8 年双周更</span>',
        1,
        "zh blackbear fact",
    )
    zh_bb = must_replace(zh_bb, f"八年下来积累了 {old} 期", f"八年下来积累了 {new} 期", 1, "zh blackbear body")
    tree["p/blackbear/index.html"] = zh_bb

    en_index = tree["en/index.html"]
    en_index = must_replace(
        en_index,
        f"The podcast · {old} eps · biweekly",
        f"The podcast · {new} eps · biweekly",
        2,
        "en homepage status",
    )
    en_index = must_replace(
        en_index,
        f'<div class="num">{old}</div> <div class="lbl">episodes &amp; transcripts</div>',
        f'<div class="num">{new}</div> <div class="lbl">episodes &amp; transcripts</div>',
        1,
        "en homepage ledger",
    )
    en_index = must_replace(
        en_index,
        f"since 2018 {em} {old} episodes, biweekly",
        f"since 2018 {em} {new} episodes, biweekly",
        1,
        "en homepage room",
    )
    tree["en/index.html"] = en_index

    en_bb = tree["en/p/blackbear/index.html"]
    en_bb = must_replace(
        en_bb,
        f"since 2018 {em} {old} episodes, biweekly",
        f"since 2018 {em} {new} episodes, biweekly",
        4,
        "en blackbear descriptions",
    )
    en_bb = must_replace(
        en_bb,
        f"The podcast · {old} eps · biweekly",
        f"The podcast · {new} eps · biweekly",
        1,
        "en blackbear status",
    )
    en_bb = must_replace(
        en_bb,
        f'<span class="fact">{old} eps · 8 yrs biweekly</span>',
        f'<span class="fact">{new} eps · 8 yrs biweekly</span>',
        1,
        "en blackbear fact",
    )
    en_bb = must_replace(
        en_bb,
        f"Eight years and {old} episodes later",
        f"Eight years and {new} episodes later",
        1,
        "en blackbear body",
    )
    tree["en/p/blackbear/index.html"] = en_bb


def row_html(episode: Planned) -> str:
    title = html.escape(episode.title, quote=False)
    href = html.escape(episode.href, quote=True)
    return (
        f'<a class="row" href="{href}" target="_blank" rel="noopener">'
        f'<span class="date">{episode.published.isoformat()}</span><h4>{title}</h4></a>'
    )


def prepend_row(page: str, episode: Planned) -> str:
    match = ROW_RE.search(page)
    if match is None:
        raise SyncError("on-air list disappeared")
    current = html.unescape(match.group(3))
    if normalize(current) == normalize(episode.title):
        raise SyncError(f"on-air list already starts with {episode.title!r}")
    return page[: match.start()] + row_html(episode) + page[match.start() :]


def replace_first_href(page: str, href: str) -> str:
    match = ROW_RE.search(page)
    if match is None:
        raise SyncError("on-air list disappeared")
    safe = html.escape(href, quote=True)
    replacement = (
        f'<a class="row" href="{safe}" target="_blank" rel="noopener">'
        f'<span class="date">{match.group(2)}</span><h4>{match.group(3)}</h4></a>'
    )
    return page[: match.start()] + replacement + page[match.end() :]


def zh_milestone(episode: Planned) -> str:
    title = html.escape(episode.title, quote=False)
    href = html.escape(episode.href, quote=True)
    if episode.kind == "official":
        sentence = f"最新一期《{title}》。"
        label = f"EP{episode.number} ↗"
    else:
        platform, _english = platform_labels(episode.href)
        sentence = f"最新一期《{title}》已在{platform}上线（官网尚未出单集页）。"
        label = f"{platform} ↗"
    return (
        f"<li><b>{episode.published.isoformat()} · 第 {episode.number} 期。</b>"
        f'{sentence}<a href="{href}" target="_blank" rel="noopener">{label}</a></li>'
    )


def en_milestone(episode: Planned) -> str:
    title = html.escape(episode.title, quote=False)
    href = html.escape(episode.href, quote=True)
    if episode.kind == "official":
        sentence = f" On the official site: 「{title}」. "
        label = f"EP{episode.number} ↗"
    else:
        _chinese, platform = platform_labels(episode.href)
        sentence = (
            f" Latest episode, 「{title}」, is out on {platform} "
            "(no official episode page yet). "
        )
        label = f"{platform} ↗"
    return (
        f"<li><b>{episode.published.isoformat()} · Episode {episode.number}.</b>"
        f'{sentence}<a href="{href}" target="_blank" rel="noopener">{label}</a></li>'
    )


def demote_previous_latest(page: str, language: str) -> str:
    if language == "zh":
        needle = "。</b>最新一期"
        if page.count(needle) > 1:
            raise SyncError("more than one current Chinese milestone")
        return page.replace(needle, "。</b>", 1)
    needle = ".</b> Latest episode, "
    if page.count(needle) > 1:
        raise SyncError("more than one current English fallback milestone")
    return page.replace(needle, ".</b> ", 1)


def insert_milestone(page: str, heading: str, item: str) -> str:
    match = re.search(rf"(<h2>{re.escape(heading)}</h2> <ul>.*?)(</ul>)", page)
    if match is None:
        raise SyncError(f"missing {heading} list")
    return page[: match.end(1)] + item + page[match.start(2) :]


def replace_latest_milestone(page: str, heading: str, pattern: str, number: int, item: str) -> str:
    match = re.search(rf"<h2>{re.escape(heading)}</h2> <ul>(.*?)</ul>", page)
    if match is None:
        raise SyncError(f"missing {heading} list")
    latest = None
    latest_number = None
    for li in re.findall(r"<li>.*?</li>", match.group(1)):
        found = re.search(pattern, li)
        if found:
            latest = li
            latest_number = int(found.group(1))
    if latest is None or latest_number != number:
        raise SyncError(f"{heading} latest episode is {latest_number}, expected {number}")
    if match.group(1).count(latest) != 1:
        raise SyncError(f"{heading} milestone markup is not unique")
    inner = match.group(1).replace(latest, item, 1)
    return page[: match.start(1)] + inner + page[match.end(1) :]


def zh_links(episode: Planned) -> str:
    href = html.escape(episode.href, quote=True)
    if episode.kind == "official":
        archive = f"官网（{episode.number} 期全集）"
        latest = f"官网 · 第 {episode.number} 期"
    else:
        platform, _english = platform_labels(episode.href)
        archive = f"官网（前 {episode.official_complete} 期全集）"
        latest = f"{platform} · 第 {episode.number} 期"
    return (
        '<ul class="detail-links"> <li><a href="https://blackbearpodcast.com" '
        f'target="_blank" rel="noopener">{archive} ↗</a></li>'
        f'<li><a href="{href}" target="_blank" rel="noopener">{latest} ↗</a></li>'
    )


def en_links(episode: Planned) -> str:
    href = html.escape(episode.href, quote=True)
    if episode.kind == "official":
        archive = f"Website (all {episode.number} episodes)"
        latest = f"Official site · Episode {episode.number}"
    else:
        _chinese, platform = platform_labels(episode.href)
        archive = f"Website (first {episode.official_complete} episodes)"
        latest = f"{platform} · Episode {episode.number}"
    return (
        '<ul class="detail-links"> <li><a href="https://blackbearpodcast.com" '
        f'target="_blank" rel="noopener">{archive} ↗</a></li>'
        f'<li><a href="{href}" target="_blank" rel="noopener">{latest} ↗</a></li>'
    )


def replace_once(pattern: re.Pattern[str], page: str, replacement: str, label: str) -> str:
    page, count = pattern.subn(lambda _match: replacement, page, count=1)
    if count != 1:
        raise SyncError(f"{label} matched {count} times")
    return page


def replace_side(pattern: re.Pattern[str], page: str, sentence: str, label: str) -> str:
    matches = list(pattern.finditer(page))
    if len(matches) != 1:
        raise SyncError(f"{label} matched {len(matches)} times")
    match = matches[0]
    replacement = match.group(1) + sentence + match.group(2)
    return page[: match.start()] + replacement + page[match.end() :]


def set_links_and_side(tree: dict[str, str], episode: Planned) -> None:
    tree["p/blackbear/index.html"] = replace_once(
        ZH_LINKS_RE, tree["p/blackbear/index.html"], zh_links(episode), "zh related links"
    )
    tree["en/p/blackbear/index.html"] = replace_once(
        EN_LINKS_RE, tree["en/p/blackbear/index.html"], en_links(episode), "en related links"
    )
    if episode.kind == "official":
        zh_side = "这家公司的起点。最新一期已在官网上线。"
        en_side = "Where this company began. The latest episode is now on the official site."
    else:
        platform, english = platform_labels(episode.href)
        zh_side = f"这家公司的起点。最新一期已在{platform}上线，官网尚未出单集页。"
        en_side = (
            "Where this company began. The latest episode is on "
            f"{english}; the official episode page is not up yet."
        )
    tree["index.html"] = replace_side(ZH_SIDE_RE, tree["index.html"], zh_side, "zh on-air note")
    tree["en/index.html"] = replace_side(EN_SIDE_RE, tree["en/index.html"], en_side, "en on-air note")


def apply_new_episode(tree: dict[str, str], episode: Planned) -> None:
    site = read_site(tree)
    if episode.number != site.count + 1:
        raise SyncError(f"refusing to jump from {site.count} to {episode.number}")
    bump_counts(tree, site.count, episode.number)
    tree["p/blackbear/index.html"] = insert_milestone(
        demote_previous_latest(tree["p/blackbear/index.html"], "zh"),
        "里程碑",
        zh_milestone(episode),
    )
    tree["en/p/blackbear/index.html"] = insert_milestone(
        demote_previous_latest(tree["en/p/blackbear/index.html"], "en"),
        "Milestones",
        en_milestone(episode),
    )
    tree["index.html"] = prepend_row(tree["index.html"], episode)
    tree["en/index.html"] = prepend_row(tree["en/index.html"], episode)
    set_links_and_side(tree, episode)


def apply_upgrade(tree: dict[str, str], episode: Planned) -> None:
    site = read_site(tree)
    if episode.number != site.count:
        raise SyncError(f"upgrade number {episode.number} does not match site {site.count}")
    for name in ("index.html", "en/index.html"):
        tree[name] = replace_first_href(tree[name], episode.href)
    tree["p/blackbear/index.html"] = replace_latest_milestone(
        tree["p/blackbear/index.html"], "里程碑", r"第 (\d+) 期", episode.number, zh_milestone(episode)
    )
    tree["en/p/blackbear/index.html"] = replace_latest_milestone(
        tree["en/p/blackbear/index.html"],
        "Milestones",
        r"Episode (\d+)\.",
        episode.number,
        en_milestone(episode),
    )
    set_links_and_side(tree, episode)


def stamp_dates(tree: dict[str, str], today: date) -> None:
    iso = today.isoformat()
    for name, text in list(tree.items()):
        if not name.endswith(".html"):
            continue
        zh = len(FOOTER_ZH_RE.findall(text))
        en = len(FOOTER_EN_RE.findall(text))
        if zh + en != 1:
            raise SyncError(f"{name} has {zh + en} footer dates")
        if zh:
            tree[name] = FOOTER_ZH_RE.sub(rf"\g<1>{iso}\2", text, count=1)
        else:
            tree[name] = FOOTER_EN_RE.sub(rf"\g<1>{iso}\2", text, count=1)
    for name in ("sitemap-0.xml", "sitemap-index.xml"):
        if not LASTMOD_RE.search(tree[name]):
            raise SyncError(f"{name} has no lastmod")
        tree[name] = LASTMOD_RE.sub(f"<lastmod>{iso}</lastmod>", tree[name])


def changelog_line(today: date, site: Site, episodes: list[Planned], upgrade: bool) -> str:
    latest = episodes[-1]
    title = latest.title.replace("|", "/")
    if upgrade:
        summary = (
            f"黑熊第 {latest.number} 期官网单集页已返回 HTTP 200，"
            f"中英文改链至 blackbearpodcast.com/ep/{latest.number}/"
        )
        sources = f"blackbearpodcast.com/ep/{latest.number}; blackbearpodcast.com/episodes"
    else:
        old = site.count
        new = latest.number
        if latest.kind == "official":
            link_note = f"中英文链至 blackbearpodcast.com/ep/{latest.number}/"
            sources = (
                f"blackbearpodcast.com/ep/{latest.number}; "
                "s1.proxy.wavpub.com/blackbearpodcasting.xml"
            )
        else:
            platform, _english = platform_labels(latest.href)
            host = urllib.parse.urlparse(latest.href).netloc or "rss-link"
            link_note = f"官网单集页未返回 HTTP 200，中英文暂链{platform}"
            sources = f"{host}; s1.proxy.wavpub.com/blackbearpodcasting.xml"
        if len(episodes) == 1:
            added = f"新增 {latest.published.isoformat()} 最新一期《{title}》"
        else:
            added = (
                f"新增 {episodes[0].published.isoformat()}–{latest.published.isoformat()} "
                f"共 {len(episodes)} 期，最新一期《{title}》"
            )
        summary = f"黑熊 {old}→{new} 期，{added}，{link_note}"
    return (
        f"{today.isoformat()} | /, /p/blackbear/ + /en/ mirrors, sitemap | "
        f"{summary}；全文转写仍写前 195 期；页脚最近更新+sitemap lastmod {today.isoformat()} | "
        f"{sources} | rss-sync\n"
    )


def commit_message(today: date, site: Site, episodes: list[Planned], upgrade: bool) -> tuple[str, str]:
    latest = episodes[-1]
    if upgrade:
        subject = f"Site update {today.isoformat()}: BlackBear episode {latest.number} official page."
        body = (
            f"Point episode {latest.number} at {official_url(latest.number)} now that it "
            f"returns HTTP 200 and includes the episode title. The public count stays "
            f"{latest.number}. Transcript claims stay at the first 195 episodes. "
            f"Footer and sitemap dates move to {today.isoformat()}."
        )
    else:
        subject = f"Site update {today.isoformat()}: BlackBear episode {latest.number}."
        if latest.kind == "official":
            link = (
                f"Official page {official_url(latest.number)} returned HTTP 200 and "
                "includes the episode title."
            )
        else:
            link = (
                f"{official_url(latest.number)} did not return a usable HTTP 200, so the "
                f"new row links to the RSS page {latest.href} instead."
            )
        body = (
            f"Bump the public count from {site.count} to {latest.number} "
            f"({len(episodes)} new RSS episode{'s' if len(episodes) != 1 else ''}: "
            f"{latest.published.isoformat()} 《{latest.title}》). {link} "
            "Transcript claims stay at the first 195 episodes. "
            f"Footer and sitemap dates move to {today.isoformat()}. "
            f"RSS: {RSS_URL}"
        )
    return subject, body


def protected_counts(tree: dict[str, str]) -> dict[str, int]:
    blob = "\n".join(text for name, text in tree.items() if name.endswith(".html"))
    return {phrase: blob.count(phrase) for phrase in PROTECTED}


def forbid_unverified_official_links(before: dict[str, str], after: dict[str, str], episodes: list[Planned]) -> None:
    for episode in episodes:
        if episode.kind == "official":
            continue
        url = official_url(episode.number)
        for name, text in after.items():
            if text.count(url) > before.get(name, "").count(url):
                raise SyncError(f"{name} gained {url} without an HTTP 200 check")


def apply_plan(
    tree: dict[str, str],
    site: Site,
    episodes: list[Planned],
    today: date,
    upgrade: bool,
) -> tuple[str, str]:
    before_protected = protected_counts(tree)
    before = dict(tree)
    if upgrade:
        apply_upgrade(tree, episodes[0])
    else:
        for episode in episodes:
            apply_new_episode(tree, episode)
    stamp_dates(tree, today)
    tree["CHANGELOG.md"] = changelog_line(today, site, episodes, upgrade) + tree["CHANGELOG.md"]
    after_protected = protected_counts(tree)
    if after_protected != before_protected:
        changed = {
            key: (before_protected[key], after_protected[key])
            for key in PROTECTED
            if before_protected[key] != after_protected[key]
        }
        raise SyncError(f"protected copy changed: {changed}")
    forbid_unverified_official_links(before, tree, episodes)
    return commit_message(today, site, episodes, upgrade)


def write_tree(root: Path, before: dict[str, str], after: dict[str, str]) -> list[str]:
    written: list[str] = []
    for name, text in after.items():
        if before.get(name) == text:
            continue
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(name)
    return written


def reason_for(site: Site, episodes: list[Planned] | None, upgrade: bool, waiting: str) -> str:
    if episodes and upgrade:
        episode = episodes[0]
        return (
            f"EP{episode.number} official page is HTTP 200; replacing {site.latest_href} "
            f"with {episode.href}"
        )
    if episodes:
        latest = episodes[-1]
        return (
            f"EP{site.count} -> EP{latest.number} ({latest.published.isoformat()} "
            f"{latest.title}); link={latest.kind} {latest.href}"
        )
    if waiting:
        return waiting
    return (
        f"site EP{site.count} ({site.latest_date.isoformat()} {site.latest_title}) "
        f"already matches the newest RSS item; link is {site.latest_href}"
    )


def run(
    root: Path,
    rss_payload: bytes,
    today: date,
    probe: Probe,
    load_archive: ArchiveLoader,
    dry_run: bool,
) -> Result:
    tree = load_tree(root)
    original = dict(tree)
    site = read_site(tree)
    items = parse_rss(rss_payload)
    newest = newest_item(items)
    print(
        f"rss items={len(items)} newest={newest.published.isoformat()} {newest.title}",
        file=sys.stderr,
    )
    archive: Archive | None = None
    if needs_archive(site, items):
        archive = load_archive()
        if archive is None:
            print("official archive unavailable; numbering from the site count", file=sys.stderr)
        elif archive.declared_count is not None:
            print(
                f"archive declares {archive.declared_count} episodes "
                f"and {len(archive.title_to_num)} titled links",
                file=sys.stderr,
            )
    pending = assign_numbers(site, items, archive)
    episodes = build_plan(site, items, archive, probe) if pending else None
    upgrade = False
    waiting = ""
    if pending and not episodes:
        waiting = (
            "RSS has a newer episode, but neither the official episode page nor the "
            "RSS link returned HTTP 200; waiting"
        )
    if episodes is None and upgrade_needed(site):
        link = choose_link(
            RssItem(site.latest_title, site.latest_href, site.latest_date, "full"),
            site.count,
            probe,
        )
        if link is not None and link[1] == "official":
            episodes = [Planned(
                number=site.count,
                title=site.latest_title,
                published=site.latest_date,
                href=link[0],
                kind="official",
                official_complete=site.count,
            )]
            upgrade = True
        else:
            waiting = (
                f"RSS is not ahead of EP{site.count}, and {official_url(site.count)} "
                "is still not a confirmed episode page; leaving the current link in place"
            )
    if not episodes:
        return Result("NO_CHANGE", reason_for(site, None, False, waiting))

    subject, body = apply_plan(tree, site, episodes, today, upgrade)
    reason = reason_for(site, episodes, upgrade, "")
    if dry_run:
        return Result("DRY_RUN", reason, subject, body)
    written = write_tree(root, original, tree)
    if not written:
        return Result("NO_CHANGE", "plan produced no file changes")
    print("wrote " + ", ".join(written), file=sys.stderr)
    return Result("UPDATED", reason, subject, body)


def live_probe() -> Probe:
    cache: dict[str, tuple[int, str, str]] = {}

    def probe(url: str) -> tuple[int, str, str]:
        if url not in cache:
            cache[url] = fetch(url)
            print(f"GET {url} -> {cache[url][0]}", file=sys.stderr)
        return cache[url]

    return probe


def live_archive_loader() -> ArchiveLoader:
    def load() -> Archive | None:
        try:
            status, body, _final = fetch(ARCHIVE_URL)
        except SyncError as error:
            print(str(error), file=sys.stderr)
            return None
        if status != 200:
            print(f"archive HTTP {status}", file=sys.stderr)
            return None
        return parse_archive(body)

    return load


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync BlackBear episode fields from the official RSS.")
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--rss-file", type=Path)
    parser.add_argument("--today", help="Override Asia/Shanghai today, YYYY-MM-DD")
    parser.add_argument("--message-file", type=Path, help="Write the commit message here when files change")
    args = parser.parse_args(argv)
    today = date.fromisoformat(args.today) if args.today else datetime.now(SHANGHAI).date()
    try:
        if args.rss_file:
            payload = args.rss_file.read_bytes()
        else:
            status, text, _final = fetch(RSS_URL)
            if status != 200:
                raise SyncError(f"RSS HTTP {status}")
            payload = text.encode("utf-8")
        result = run(
            args.root.resolve(),
            payload,
            today,
            live_probe(),
            live_archive_loader(),
            args.dry_run,
        )
    except SyncError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(result.status)
    print(f"REASON: {result.reason}")
    if result.subject and args.message_file and result.status == "UPDATED":
        args.message_file.write_text(f"{result.subject}\n\n{result.body}\n", encoding="utf-8")
    elif result.subject and result.status == "DRY_RUN":
        print(f"COMMIT_SUBJECT: {result.subject}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
