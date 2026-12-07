#!/usr/bin/env python3
"""Fixture tests for the BlackBear RSS updater. No network."""

from __future__ import annotations

import html
import re
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime
from email.utils import format_datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import request_pages_build
import update_blackbear_episode as sync

ROOT = Path(__file__).resolve().parents[1]
CONTENT = {
    "index.html",
    "en/index.html",
    "p/blackbear/index.html",
    "en/p/blackbear/index.html",
}
NEW_TITLE = "自动化测试新一期：鱼竿与好奇心"
NEW_LINK = "https://www.ximalaya.com/sound/999000111"


def copy_site(dst: Path) -> None:
    for pattern in ("**/*.html", "sitemap-0.xml", "sitemap-index.xml", "CHANGELOG.md"):
        for src in ROOT.glob(pattern):
            if any(part in {".git", "scripts", ".github"} for part in src.parts):
                continue
            rel = src.relative_to(ROOT)
            target = dst / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)


def rss_xml(items: list[dict]) -> bytes:
    blocks = []
    for item in items:
        published = datetime(item["y"], item["m"], item["d"], 10, 0, tzinfo=sync.SHANGHAI)
        blocks.append(
            "<item>"
            f"<title>{html.escape(item['title'])}</title>"
            f"<link>{item['link']}</link>"
            f"<pubDate>{format_datetime(published)}</pubDate>"
            f"<itunes:episodeType>{item.get('type', 'full')}</itunes:episodeType>"
            "</item>"
        )
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
        f"<channel><title>fixture</title>{''.join(blocks)}</channel></rss>"
    )
    return xml.encode()


def current_item(root: Path) -> dict:
    site = sync.read_site(sync.load_tree(root))
    return {
        "title": site.latest_title,
        "link": site.latest_href,
        "y": site.latest_date.year,
        "m": site.latest_date.month,
        "d": site.latest_date.day,
    }


def new_item(**overrides) -> dict:
    item = {
        "title": NEW_TITLE,
        "link": NEW_LINK,
        "y": 2026,
        "m": 12,
        "d": 20,
    }
    item.update(overrides)
    return item


def official_body(title: str, number: int) -> str:
    return f"<title>{html.escape(title)} | 黑熊电台 EP{number}</title><h1>{html.escape(title)}</h1>"


def snapshot(root: Path) -> dict[str, str]:
    return sync.load_tree(root)


def dates_only(text: str) -> str:
    text = re.sub(r"(最近更新 |Last updated )\d{4}-\d{2}-\d{2}", r"\1DATE", text)
    return sync.LASTMOD_RE.sub("<lastmod>DATE</lastmod>", text)


class UpdateBlackBearTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        copy_site(self.root)
        self.today = date(2026, 12, 21)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def site(self) -> sync.Site:
        return sync.read_site(sync.load_tree(self.root))

    def run_sync(self, payload: bytes, probe, archive=None, today=None, dry_run=False):
        def load_archive():
            if archive is None:
                return None
            if callable(archive):
                return archive()
            return archive

        return sync.run(
            self.root,
            payload,
            today or self.today,
            probe,
            load_archive,
            dry_run,
        )

    def test_matching_rss_is_a_noop_and_does_not_fetch(self) -> None:
        before = snapshot(self.root)

        def probe(_url: str):
            raise AssertionError("official page should not be fetched when the site already matches")

        def load_archive():
            raise AssertionError("archive should not be fetched when the site already matches")

        result = self.run_sync(rss_xml([current_item(self.root)]), probe, load_archive)
        self.assertEqual(result.status, "NO_CHANGE")
        self.assertIn("EP197", result.reason)
        self.assertEqual(snapshot(self.root), before)

    def test_dry_run_plans_a_new_episode_without_writing(self) -> None:
        before = snapshot(self.root)
        result = self.run_sync(
            rss_xml([new_item(), current_item(self.root)]),
            self.official_probe(),
            dry_run=True,
        )
        self.assertEqual(result.status, "DRY_RUN")
        self.assertIn("EP198", result.reason)
        self.assertIn("https://blackbearpodcast.com/ep/198/", result.body)
        self.assertEqual(snapshot(self.root), before)

    def test_official_200_bumps_public_fields_and_rerun_is_noop(self) -> None:
        before = snapshot(self.root)
        result = self.run_sync(rss_xml([new_item(), current_item(self.root)]), self.official_probe())
        self.assertEqual(result.status, "UPDATED")
        after = snapshot(self.root)
        self.assertEqual(self.site().count, 198)
        self.assertEqual(self.site().latest_title, NEW_TITLE)
        self.assertEqual(self.site().latest_href, "https://blackbearpodcast.com/ep/198/")
        self.assertEqual(self.site().latest_date, date(2026, 12, 20))
        self.assert_protected(before, after)
        self.assert_unrelated_pages_only_change_dates(before, after)
        self.assertIn("播客本体 · 198 期 · 双周更", after["index.html"])
        self.assertIn("The podcast · 198 eps · biweekly", after["en/index.html"])
        self.assertIn("八年下来积累了 198 期", after["p/blackbear/index.html"])
        self.assertIn("Eight years and 198 episodes later", after["en/p/blackbear/index.html"])
        self.assertIn("官网（198 期全集）", after["p/blackbear/index.html"])
        self.assertIn("Website (all 198 episodes)", after["en/p/blackbear/index.html"])
        self.assertIn("这家公司的起点。最新一期已在官网上线。", after["index.html"])
        self.assertNotIn("第 197 期。</b>最新一期", after["p/blackbear/index.html"])
        self.assertIn(f"第 198 期。</b>最新一期《{NEW_TITLE}》", after["p/blackbear/index.html"])
        self.assertIn("Episode 197.</b> On the official site:", after["en/p/blackbear/index.html"])
        self.assertIn(f"Episode 198.</b> On the official site: 「{NEW_TITLE}」", after["en/p/blackbear/index.html"])
        self.assertEqual(after["index.html"].count('<a class="row"'), before["index.html"].count('<a class="row"') + 1)
        self.assertTrue(after["CHANGELOG.md"].startswith("2026-12-21 |"))
        self.assertIn("全文转写仍写前 195 期", after["CHANGELOG.md"].splitlines()[0])
        self.assertIn("rss-sync", after["CHANGELOG.md"].splitlines()[0])
        self.assertEqual(after["CHANGELOG.md"].splitlines()[1], before["CHANGELOG.md"].splitlines()[0])
        self.assertIn("<lastmod>2026-12-21</lastmod>", after["sitemap-0.xml"])
        self.assertIn("<lastmod>2026-12-21</lastmod>", after["sitemap-index.xml"])
        self.assertIn("最近更新 2026-12-21", after["p/fairloo/index.html"])
        self.assertIn("Last updated 2026-12-21", after["en/p/newamoyer/index.html"])
        self.assertIn("T196 22", after["index.html"])
        self.assertNotIn("T198", after["index.html"])

        again = self.run_sync(rss_xml([new_item(), current_item(self.root)]), self.official_probe())
        self.assertEqual(again.status, "NO_CHANGE")
        self.assertEqual(snapshot(self.root), after)

    def test_missing_official_page_uses_rss_link_and_can_upgrade_later(self) -> None:
        state = {"official": False}

        def probe(url: str):
            if url == "https://blackbearpodcast.com/ep/198/":
                if state["official"]:
                    return 200, official_body(NEW_TITLE, 198), url
                return 404, "missing", url
            if url == NEW_LINK:
                return 200, "player", url
            return 404, "no", url

        result = self.run_sync(rss_xml([new_item(), current_item(self.root)]), probe)
        self.assertEqual(result.status, "UPDATED")
        page = (self.root / "index.html").read_text(encoding="utf-8")
        blackbear = (self.root / "p/blackbear/index.html").read_text(encoding="utf-8")
        english = (self.root / "en/p/blackbear/index.html").read_text(encoding="utf-8")
        self.assertIn(NEW_LINK, page)
        self.assertNotIn("https://blackbearpodcast.com/ep/198/", page)
        self.assertNotIn("https://blackbearpodcast.com/ep/198/", blackbear)
        self.assertNotIn("https://blackbearpodcast.com/ep/198/", english)
        self.assertIn("官网（前 197 期全集）", blackbear)
        self.assertIn("喜马拉雅 · 第 198 期", blackbear)
        self.assertIn("Website (first 197 episodes)", english)
        self.assertIn("官网尚未出单集页", blackbear)
        self.assertIn("前 195 期全文转写", page)
        self.assertEqual(page.count('<a class="row"'), 5)
        rows_before_upgrade = page.count('<a class="row"')

        state["official"] = True
        upgraded = self.run_sync(
            rss_xml([new_item(), current_item(self.root)]),
            probe,
            today=date(2026, 12, 22),
        )
        self.assertEqual(upgraded.status, "UPDATED")
        self.assertEqual(self.site().count, 198)
        self.assertEqual(self.site().latest_href, "https://blackbearpodcast.com/ep/198/")
        upgraded_page = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertEqual(upgraded_page.count('<a class="row"'), rows_before_upgrade)
        self.assertNotIn(NEW_LINK, upgraded_page)
        self.assertIn("官网（198 期全集）", (self.root / "p/blackbear/index.html").read_text(encoding="utf-8"))
        self.assertIn("最近更新 2026-12-22", upgraded_page)
        self.assertIn("HTTP 200", (self.root / "CHANGELOG.md").read_text(encoding="utf-8").splitlines()[0])

    def test_no_safe_link_writes_nothing(self) -> None:
        before = snapshot(self.root)

        def probe(_url: str):
            return 404, "no", _url

        result = self.run_sync(rss_xml([new_item(), current_item(self.root)]), probe)
        self.assertEqual(result.status, "NO_CHANGE")
        self.assertIn("waiting", result.reason)
        self.assertEqual(snapshot(self.root), before)

    def test_official_200_without_the_episode_title_is_not_linked(self) -> None:
        def probe(url: str):
            if url == "https://blackbearpodcast.com/ep/198/":
                return 200, "<title>节目归档 | 黑熊电台 EP198</title>", url
            if url == NEW_LINK:
                return 200, "player", url
            return 404, "no", url

        self.run_sync(rss_xml([new_item()]), probe)
        page = (self.root / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("https://blackbearpodcast.com/ep/198/", page)
        self.assertIn(NEW_LINK, page)

    def test_archive_number_is_used_and_a_gap_is_refused(self) -> None:
        archive = sync.parse_archive(
            f'<p>共 198 期</p><a href="/ep/198/" data-title="{html.escape(NEW_TITLE)}">'
        )
        result = self.run_sync(rss_xml([new_item()]), self.official_probe(), archive)
        self.assertEqual(result.status, "UPDATED")
        self.assertEqual(self.site().count, 198)

        root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        copy_site(root)
        before = sync.load_tree(root)
        gapped = sync.parse_archive(
            f'<p>共 200 期</p><a href="/ep/200/" data-title="{html.escape(NEW_TITLE)}">'
        )

        def run_gap():
            return sync.run(
                root,
                rss_xml([new_item()]),
                self.today,
                self.official_probe(200),
                lambda: gapped,
                False,
            )

        with self.assertRaises(sync.SyncError):
            run_gap()
        self.assertEqual(sync.load_tree(root), before)

    def test_rss_item_count_is_not_the_episode_number(self) -> None:
        payload = rss_xml([
            new_item(),
            {"title": "老节目甲", "link": "https://www.ximalaya.com/sound/1", "y": 2020, "m": 1, "d": 1},
            {"title": "老节目乙", "link": "https://www.ximalaya.com/sound/2", "y": 2019, "m": 1, "d": 1},
        ])
        self.run_sync(payload, self.official_probe())
        self.assertEqual(self.site().count, 198)
        self.assertNotIn(">3 期<", (self.root / "index.html").read_text(encoding="utf-8"))

    def test_trailer_and_same_day_retitle_do_not_bump(self) -> None:
        before = snapshot(self.root)
        trailer = rss_xml([
            {"title": "预告", "link": NEW_LINK, "y": 2026, "m": 12, "d": 21, "type": "trailer"},
            current_item(self.root),
        ])
        result = self.run_sync(trailer, self.official_probe())
        self.assertEqual(result.status, "NO_CHANGE")
        retitle = rss_xml([
            new_item(y=2026, m=12, d=6, title="同一天改了标题"),
        ])
        result = self.run_sync(retitle, self.official_probe())
        self.assertEqual(result.status, "NO_CHANGE")
        self.assertEqual(snapshot(self.root), before)

    def test_two_new_episodes_land_newest_first(self) -> None:
        second = new_item(title="第二集测试标题", d=27, link="https://www.ximalaya.com/sound/999000222")

        def probe(url: str):
            if url == "https://blackbearpodcast.com/ep/198/":
                return 200, official_body(NEW_TITLE, 198), url
            if url == "https://blackbearpodcast.com/ep/199/":
                return 200, official_body(second["title"], 199), url
            return 404, "no", url

        result = self.run_sync(rss_xml([second, new_item(), current_item(self.root)]), probe)
        self.assertEqual(result.status, "UPDATED")
        self.assertEqual(self.site().count, 199)
        self.assertEqual(self.site().latest_title, second["title"])
        blackbear = (self.root / "p/blackbear/index.html").read_text(encoding="utf-8")
        self.assertIn("第 198 期", blackbear)
        self.assertIn("第 199 期。</b>最新一期", blackbear)
        self.assertNotIn("第 198 期。</b>最新一期", blackbear)

    def test_broken_count_markup_does_not_write(self) -> None:
        path = self.root / "index.html"
        path.write_text(
            path.read_text(encoding="utf-8").replace("播客本体 · 197 期 · 双周更", "播客本体 · 197 期 · 每周", 1),
            encoding="utf-8",
        )
        before = snapshot(self.root)
        with self.assertRaises(sync.SyncError):
            self.run_sync(rss_xml([new_item()]), self.official_probe())
        self.assertEqual(snapshot(self.root), before)

    def official_probe(self, number: int = 198):
        def probe(url: str):
            if url == f"https://blackbearpodcast.com/ep/{number}/":
                return 200, official_body(NEW_TITLE, number), url
            if url == NEW_LINK:
                return 200, "player", url
            return 404, "no", url

        return probe

    def assert_protected(self, before: dict[str, str], after: dict[str, str]) -> None:
        self.assertEqual(sync.protected_counts(before), sync.protected_counts(after))
        for phrase in sync.PROTECTED:
            self.assertGreaterEqual(sync.protected_counts(after)[phrase], 1, phrase)

    def assert_unrelated_pages_only_change_dates(self, before: dict[str, str], after: dict[str, str]) -> None:
        for name in before:
            if name in CONTENT or name == "CHANGELOG.md":
                continue
            self.assertEqual(dates_only(before[name]), dates_only(after[name]), name)
            if name.endswith(".html"):
                self.assertTrue(
                    "2026-12-21" in after[name],
                    name,
                )


class PagesBuildDecisionTests(unittest.TestCase):
    def test_matching_built_commit_does_not_request_another_build(self) -> None:
        head = "abc123"
        self.assertFalse(request_pages_build.needs_build(200, {"commit": head, "status": "built"}, head))
        self.assertFalse(request_pages_build.needs_build(200, {"commit": head, "status": "building"}, head))

    def test_behind_or_failed_build_requests_another(self) -> None:
        self.assertTrue(request_pages_build.needs_build(200, {"commit": "old", "status": "built"}, "new"))
        self.assertTrue(request_pages_build.needs_build(200, {"commit": "same", "status": "errored"}, "same"))
        self.assertTrue(request_pages_build.needs_build(404, None, "new"))


if __name__ == "__main__":
    unittest.main()
