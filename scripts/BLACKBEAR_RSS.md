# BlackBear episode sync

`.github/workflows/blackbear-rss.yml` reads the BlackBear RSS feed and, when a new episode is actually out, commits the same public fields the Monday hand-edit used to change. If nothing is new, it does not commit.

RSS: <https://s1.proxy.wavpub.com/blackbearpodcasting.xml>

Official archive (episode numbers and the “共 N 期” count): <https://blackbearpodcast.com/episodes/>

The workflow runs four times a day, at 00:15, 06:15, 12:15, and 18:15 UTC (08:15, 14:15, 20:15, and 02:15 Asia/Shanghai), and on `workflow_dispatch`. Pull requests run the unit tests and a dry run only.

## What a new episode changes

On `/` and `/en/`, and on `/p/blackbear/` and `/en/p/blackbear/`:

- the public episode count (swatch, status, ledger, room description, facts, and the “八年下来积累了 N 期” / “Eight years and N episodes later” lines)
- a new first row in 最新节目 / Latest episodes (date, title, link)
- a new milestone, with 「最新一期」 left only on the newest Chinese entry
- the related-link “全集” / “all N episodes” line and the latest-episode link

On every page, the footer 最近更新 / Last updated date. In `sitemap-0.xml` and `sitemap-index.xml`, every `lastmod`. One new line at the top of `CHANGELOG.md`.

Other project pages keep their copy. 鹭誌 stays 2027年1月1日创刊 / Launching 1 January 2027. 新马探校 stays 连载中 · 1/10, LIS, 2026-08-07, and the EP195 prequel. Footer dates on those pages do move, because they share the site footer.

## What it never changes

- 「前 195 期全文转写」
- “First 195 episodes transcribed”
- “first 195 episodes transcribed and searchable”
- the decorative SVG wave whose path contains `T196 22` (that is not an episode count)

The updater checks those strings before it writes. If a replacement would touch them, or if the count phrases are not where it expects, it writes nothing and the job fails.

## Episode number

Do not use the RSS item count, and do not use `itunes:episode`. On 2026-12-07 the feed had 196 items and numbered the newest item as episode 1, while the official archive said 共 197 期. EP196 is on the archive and on this site, and it is absent from the feed.

The public number comes from a title match on the archive page when that page lists the episode. If the archive is down or does not list it yet, the number is the site’s current count plus one. One run accepts at most the next 8 episodes, and only when the numbers are contiguous. A gap (archive says 200 while the site is still on 197) fails the run instead of guessing.

A same-calendar-day title change is not treated as a new episode unless the archive assigns it a higher number. Trailers and bonuses are ignored.

## Official episode URL

`https://blackbearpodcast.com/ep/{n}/` is written only when a GET returns HTTP 200, the final URL is on `blackbearpodcast.com` under `/ep/{n}/`, and the body contains both the episode title and `EP{n}`.

If that page is missing, the row, milestone, and latest-episode link use the RSS `<link>` after that URL itself returns HTTPS 200. For this feed that link is the Ximalaya episode. The archive line stays honest about what the official site already has (`官网（前 N 期全集）` / `Website (first N episodes)`), and the copy says the official episode page is not up yet.

If neither URL is usable, the run writes nothing and waits. It does not invent `/ep/{n}/`.

A later run upgrades that fallback once `/ep/{n}/` passes the check. The upgrade does not add a second row and does not bump the count again. After the official link is in place, another run with the same RSS episode is a no-op.

## How EP198 would land

Assume the site is on EP197 (2026-12-06, `https://blackbearpodcast.com/ep/197/`) and the RSS gains a newer item.

1. Counts move from 197 to 198 on the homepage and `/p/blackbear/` in both languages. Transcript lines stay at 195. `T196 22` stays.
2. The new title and its RSS date become the first 最新节目 row. The EP197 row stays.
3. Milestones gain “第 198 期 / Episode 198”. The Chinese EP197 line is no longer called 最新一期. EP195, EP196, and the anniversary lines stay.
4. If `https://blackbearpodcast.com/ep/198/` returns HTTP 200 and includes the title, that URL is the row, the milestone, and “官网 · 第 198 期” / “Official site · Episode 198”. The archive line becomes “198 期全集” / “all 198 episodes”.
5. If `/ep/198/` is not a confirmed 200, those links use the RSS `<link>` instead, and the archive line stays “前 197 期全集” / “first 197 episodes”. The next successful check replaces those links with `/ep/198/` without adding another row.
6. Every footer and both sitemap `lastmod` values become that run’s Asia/Shanghai date. `CHANGELOG.md` gets one `rss-sync` line. No other project copy changes.

## Publishing

`main` is not branch-protected, so the workflow’s `contents: write` permission is enough to push the episode commit with the default `GITHUB_TOKEN`. No new secret is stored in this repo.

GitHub does not start a branch Pages build for a commit pushed with `GITHUB_TOKEN` ([publishing source](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site)). After a content push, or when the latest Pages build is not the current `main` commit, the workflow calls `POST /repos/{owner}/{repo}/pages/builds` so the live site rebuilds from `main`.

If that call is rejected, the episode commit is already on `main` and the job fails. A maintainer can add a repository secret named `PAGES_DEPLOY_TOKEN` (a fine-grained PAT with contents write on this repo). When that secret exists, the workflow pushes with it, which does trigger the normal branch Pages build. Nothing else about the sync requires the secret.

## Local check

```bash
python3 scripts/test_update_blackbear_episode.py
python3 scripts/update_blackbear_episode.py --dry-run
```

`--dry-run` prints `NO_CHANGE` when the site already shows the newest RSS episode and does not modify files.
