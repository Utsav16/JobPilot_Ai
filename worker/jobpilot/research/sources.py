"""Source collectors for company research. All requests go through `Fetcher` (robots, rate limits).

What is collected and why:
- company site: homepage + about/careers/blog/changelog/docs (what they build, who they are, what changed);
- the company's own RSS/Atom feed if the site advertises one (recent posts with first-party URLs);
- Google News RSS search: headline, date and publisher only. Article links are Google redirect URLs; we never keep,
  decode or follow them. (Note: news.google.com's robots.txt currently disallows /rss/ for all agents, so in live
  runs this source is skipped by the robots check — by design we do not override robots.txt.)
- GitHub org repos and recent open issues (public API; GITHUB_TOKEN optional, never logged);
- Hacker News (Algolia API) launch/show posts mentioning the company.
v2 (`search_sources`, when a search client is configured; CONTRACTS §14):
- search results for recent news / funding / launches and the founders' public talks and posts, kept only when the
  result names the company, with their URLs (they are "returned by search", so a brief may cite them);
- a GitHub org found through search when the company's pages link none, accepted only if the org's own profile
  points at the company's website or carries the company's name (we still never guess an org from the name).
LinkedIn results are dropped here: research never uses LinkedIn content (people finding keeps such links only as
links). Everything from search is untrusted text.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote, quote_plus, urljoin, urlsplit

from ..ai.support import iso, parse_ts
from ..ai.textutil import short, site_key, url_key
from ..collect.normalize import company_key
from ..rag.html import Page, parse_html
from ..search import SearchCapReached, SearchError
from ..search import news as search_news
from ..search import web as search_web
from ..search.net import is_linkedin
from .fetch import Fetcher

SITE_LABELS: list[tuple[str, str]] = [
    ("about", r"(?<![a-z])(about|company|team|who-we-are|our-story|mission)(?![a-z])"),
    ("careers", r"(?<![a-z])(careers?|jobs|join-us|join|hiring|work-with-us)(?![a-z])"),
    ("blog", r"(?<![a-z])(blog|news|insights|articles|engineering)(?![a-z])"),
    ("changelog", r"(?<![a-z])(changelog|release-?notes|releases|whats-new|what-s-new|updates)(?![a-z])"),
    ("docs", r"(?<![a-z])(docs|documentation|developers?|api-reference|guides)(?![a-z])"),
]
FALLBACK_PATHS = {"about": "/about", "careers": "/careers", "blog": "/blog", "changelog": "/changelog",
                  "docs": "/docs"}
_GH_RESERVED = {"features", "about", "pricing", "login", "join", "sponsors", "orgs", "topics", "marketplace",
                "explore", "settings", "enterprise", "site", "contact", "collections", "trending", "apps",
                "customer-stories", "security", "readme", "events", "github", "signup", "solutions", "resources"}


@dataclass
class SitePage:
    url: str
    label: str
    page: Page


@dataclass
class Collected:
    """Everything gathered for one company (input to the research prompt)."""
    pages: list[SitePage] = field(default_factory=list)
    feed_items: list[dict] = field(default_factory=list)
    news_url: str | None = None
    news: list[dict] = field(default_factory=list)
    github_org: str | None = None
    repos: list[dict] = field(default_factory=list)
    issues: list[dict] = field(default_factory=list)
    hn_url: str | None = None
    hn: list[dict] = field(default_factory=list)
    search: list[dict] = field(default_factory=list)      # v2: search results + "kind" (news | talks), untrusted
    search_skipped: str | None = None

    def source_urls(self) -> list[str]:
        """Every URL a brief may cite: fetched pages plus item URLs returned by feeds/APIs/search we queried."""
        urls = [p.url for p in self.pages] + [i["url"] for i in self.feed_items if i.get("url")]
        if self.news_url and self.news:
            urls.append(self.news_url)
        if self.github_org and (self.repos or self.issues):
            urls.append(f"https://github.com/{self.github_org}")
        urls += [r["url"] for r in self.repos] + [i["url"] for i in self.issues] + [h["url"] for h in self.hn]
        urls += [r["url"] for r in self.search if r.get("url")]
        out, seen = [], set()
        for u in urls:
            k = url_key(u)
            if u and k not in seen:
                seen.add(k)
                out.append(u)
        return out


def same_site(url: str, base: str) -> bool:
    return bool(site_key(url)) and site_key(url) == site_key(base)


def discover(home: Page, base_url: str) -> dict[str, str]:
    """Map labels (about/careers/blog/changelog/docs) to same-site links found on the homepage."""
    found: dict[str, str] = {}
    for href, text in home.links:
        if not href.startswith(("http://", "https://")) or not same_site(href, base_url):
            continue
        parts = urlsplit(href)
        if url_key(href) == url_key(base_url):
            continue
        hay = f"{parts.hostname or ''} {parts.path.lower().replace('_', '-')} {text.lower().replace(' ', '-')}"
        for label, rx in SITE_LABELS:
            if label not in found and re.search(rx, hay):
                found[label] = href
                break
    return found


def _date(value: str | None) -> str:
    if not value:
        return ""
    try:
        return iso(parsedate_to_datetime(value))[:10]
    except (TypeError, ValueError, IndexError):
        ts = parse_ts(value)
        return iso(ts)[:10] if ts else value[:10]


def parse_feed(xml_text: str) -> list[dict]:
    """RSS 2.0 / Atom items as {title, url, date, source}. Documents with DTDs/entities are refused (XML bombs)."""
    head = (xml_text or "")[:4096].upper()
    if "<!DOCTYPE" in head or "<!ENTITY" in (xml_text or "").upper():
        return []
    try:
        root = ET.fromstring((xml_text or "").encode("utf-8"))
    except ET.ParseError:
        return []
    items: list[dict] = []
    for item in root.iter():
        tag = item.tag.split("}")[-1]
        if tag not in ("item", "entry"):
            continue
        fields = {c.tag.split("}")[-1]: c for c in item}
        title = " ".join(((fields.get("title").text if fields.get("title") is not None else "") or "").split())
        link = ""
        if "link" in fields:
            link_el = fields["link"]
            link = (link_el.text or "").strip() or link_el.attrib.get("href", "")
        # Elements without children are falsy, so never chain them with `or`.
        date_el = next((fields[k] for k in ("pubDate", "published", "updated") if fields.get(k) is not None), None)
        source_el = fields.get("source")
        items.append({"title": title, "url": link, "date": _date(date_el.text if date_el is not None else None),
                      "source": " ".join((source_el.text or "").split()) if source_el is not None else ""})
    return [i for i in items if i["title"]]


def collect_site(fetcher: Fetcher, website: str, max_pages: int) -> tuple[list[SitePage], list[dict]]:
    """Homepage + up to max_pages-1 more pages; then the site's feed if a page slot is left."""
    pages: list[SitePage] = []
    feed_items: list[dict] = []
    if max_pages <= 0:
        return pages, feed_items
    home = fetcher.get(website)
    if home is None or "html" not in (home.content_type or "html"):
        return pages, feed_items
    home_page = parse_html(home.text, home.final_url)
    pages.append(SitePage(home.final_url, "homepage", home_page))
    links = discover(home_page, home.final_url)
    seen = {url_key(home.final_url)}
    for label in ("about", "careers", "blog", "changelog", "docs"):
        if len(pages) >= max_pages:
            break
        url = links.get(label) or urljoin(home.final_url, FALLBACK_PATHS[label])
        if url_key(url) in seen:
            continue
        seen.add(url_key(url))
        got = fetcher.get(url)
        if got is not None and "html" in (got.content_type or "html"):
            seen.add(url_key(got.final_url))
            pages.append(SitePage(got.final_url, label, parse_html(got.text, got.final_url)))
    feeds = [f for p in pages for f in p.page.feeds if same_site(f, home.final_url)]
    if feeds and len(pages) < max_pages:          # the feed uses one of the company's page slots
        got = fetcher.get(feeds[0])
        if got is not None:
            feed_items = [i for i in parse_feed(got.text)[:8] if i.get("url") and same_site(i["url"], home.final_url)]
    return pages, feed_items


def google_news(fetcher: Fetcher, company: str, *, limit: int = 8) -> tuple[str, list[dict]]:
    """Headlines for "<company>" from Google News RSS: {title, date, source} only — never article links."""
    url = f"https://news.google.com/rss/search?q={quote_plus(chr(34) + company + chr(34))}&hl=en-IN&gl=IN&ceid=IN:en"
    got = fetcher.get(url)
    if got is None:
        return url, []
    out = []
    for item in parse_feed(got.text):
        title, source = item["title"], item.get("source") or ""
        if source and title.endswith(f" - {source}"):
            title = title[: -len(source) - 3].rstrip()
        out.append({"title": title, "date": item["date"], "source": source})
        if len(out) >= limit:
            break
    return url, out


def github_org_from_pages(pages: list[SitePage]) -> str | None:
    """Most-linked github.com account on the company's own pages (we never guess an org from the name)."""
    counts: Counter[str] = Counter()
    for p in pages:
        for href, _ in p.page.links:
            parts = urlsplit(href)
            if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
                continue
            seg = [s for s in parts.path.split("/") if s]
            if seg and seg[0].lower() not in _GH_RESERVED and re.fullmatch(r"[A-Za-z0-9-]{1,39}", seg[0]):
                counts[seg[0]] += 1
    return counts.most_common(1)[0][0] if counts else None


def _gh_headers(token: str | None) -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def github(fetcher: Fetcher, org: str, token: str | None = None) -> tuple[list[dict], list[dict]]:
    """Recently pushed public repos (no forks/archived) and open issues of the top two repos."""
    headers = _gh_headers(token)
    got = fetcher.get(f"https://api.github.com/orgs/{quote(org)}/repos?sort=pushed&per_page=10&type=public",
                      headers=headers)
    if got is None:
        got = fetcher.get(f"https://api.github.com/users/{quote(org)}/repos?sort=pushed&per_page=10",
                          headers=headers)
    try:
        data = json.loads(got.text) if got is not None else []
    except ValueError:
        data = []
    repos = []
    for r in data if isinstance(data, list) else []:
        if r.get("fork") or r.get("archived") or not r.get("html_url"):
            continue
        repos.append({"name": r.get("name", ""), "url": r["html_url"], "description": r.get("description") or "",
                      "stars": int(r.get("stargazers_count") or 0), "pushed": (r.get("pushed_at") or "")[:10],
                      "language": r.get("language") or ""})
    repos = repos[:5]
    issues = []
    for r in repos[:2]:
        got = fetcher.get(f"https://api.github.com/repos/{quote(org)}/{quote(r['name'])}/issues"
                          f"?state=open&sort=created&direction=desc&per_page=5", headers=headers)
        try:
            items = json.loads(got.text) if got is not None else []
        except ValueError:
            items = []
        for i in items if isinstance(items, list) else []:
            if "pull_request" in i or not i.get("html_url"):
                continue
            issues.append({"repo": r["name"], "title": " ".join((i.get("title") or "").split()),
                           "url": i["html_url"], "created": (i.get("created_at") or "")[:10]})
    return repos, issues[:6]


def hn_launches(fetcher: Fetcher, company: str, *, limit: int = 5) -> tuple[str, list[dict]]:
    """HN stories whose title mentions the company; Launch HN / Show HN first."""
    url = f"https://hn.algolia.com/api/v1/search?query={quote(company)}&tags=story&hitsPerPage=20"
    got = fetcher.get(url)
    try:
        hits = (json.loads(got.text) if got is not None else {}).get("hits", [])
    except (ValueError, AttributeError):
        hits = []
    name = company.lower()
    rows = []
    for h in hits:
        title = " ".join((h.get("title") or "").split())
        if not title or name not in title.lower() or not h.get("objectID"):
            continue
        rows.append({"title": title, "points": int(h.get("points") or 0), "date": (h.get("created_at") or "")[:10],
                     "url": f"https://news.ycombinator.com/item?id={h['objectID']}",
                     "launch": title.lower().startswith(("launch hn", "show hn"))})
    rows.sort(key=lambda r: (not r["launch"], -r["points"]))
    return url, rows[:limit]


# --------------------------------------------------------------------------------------------- v2: search sources
SEARCH_QUERIES: tuple[tuple[str, str, str, str | None], ...] = (
    ("news", "news", '"{name}" funding OR raises OR launch OR launches', "year"),
    ("talks", "web", '"{name}" founder talk OR podcast OR interview OR blog', None),
    ("github", "web", '"{name}" site:github.com', None),
)
_LIMITS = {"news": 5, "talks": 3}


def _names_company(name: str, text: str) -> bool:
    key = company_key(name)
    low = text.lower()
    return bool(key) and (re.search(rf"(?<![a-z0-9]){re.escape(name.lower())}(?![a-z0-9])", low) is not None
                          or key in company_key(text))


def github_org_from_url(url: str | None) -> str | None:
    """'https://github.com/acmefreight/router' -> 'acmefreight' (reserved GitHub paths are not orgs)."""
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
        return None
    seg = [x for x in parts.path.split("/") if x]
    if seg and seg[0].lower() not in _GH_RESERVED and re.fullmatch(r"[A-Za-z0-9-]{1,39}", seg[0]):
        return seg[0]
    return None


def search_sources(store: Any, settings: Any, client: Any, company: dict) -> tuple[list[dict], list[str], str | None]:
    """(news/talk results that name the company, GitHub org candidates, reason search stopped or None)."""
    name = str(company.get("name") or "").strip()
    if not name:
        return [], [], "no company name"
    kept: list[dict] = []
    orgs: list[str] = []
    seen: set[str] = set()
    for label, kind, template, fresh in SEARCH_QUERIES:
        query = template.format(name=name)
        fn = search_news if kind == "news" else search_web
        try:
            results = fn(store, settings, query, count=8, freshness=fresh, client=client,
                         company_id=company.get("id"))
        except SearchCapReached:
            return kept, orgs, "search: daily cap reached"
        except SearchError as exc:
            return kept, orgs, f"search failed: {short(str(exc), 120)}"
        n = 0
        for r in results:
            url = r.get("url") or ""
            text = f"{r.get('title') or ''} {r.get('snippet') or ''}"
            if not url or is_linkedin(url) or url_key(url) in seen or not _names_company(name, text):
                continue
            if label == "github":
                org = github_org_from_url(url)
                if org and org not in orgs:
                    orgs.append(org)
                continue
            if n >= _LIMITS[label]:
                continue
            seen.add(url_key(url))
            kept.append({**r, "kind": label})
            n += 1
    return kept, orgs, None


def github_org_from_search(fetcher: Fetcher, orgs: list[str], company: dict, website: str | None,
                           token: str | None = None) -> str | None:
    """The first candidate org whose GitHub profile links the company's site or carries the company's name."""
    for org in orgs[:2]:
        got = fetcher.get(f"https://api.github.com/orgs/{quote(org)}", headers=_gh_headers(token))
        try:
            data = json.loads(got.text) if got is not None else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            continue
        blog = str(data.get("blog") or "").strip()
        if blog and website:
            blog_url = blog if "://" in blog else f"https://{blog}"
            if site_key(blog_url) == site_key(website):
                return org
        if data.get("name") and company_key(str(data["name"])) == company_key(company.get("name")):
            return org
    return None
