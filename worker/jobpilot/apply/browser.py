"""Browsers that read and fill application forms (CONTRACTS §15): `PlaywrightBrowser(settings)` and `FakeBrowser(...)`.

Both have the same small interface, used by `apply.fetch_form` and `apply.submit`:

    read_form(url) -> FormRead                     # fields, blockers, closed-posting text; no typing, no clicks
    fill_form(url, plan, *, submit, screenshot_path) -> FillOutcome
    close()

`fill_form` opens the form, stops at once on a blocker (CAPTCHA, login wall, email-code step: a person must take
over, nothing is filled), types the planned answers, re-reads the form to find required fields that are still
empty, takes a full-page screenshot, and clicks the final submit button only when `submit=True` and nothing is
missing. It never types into password fields, never creates accounts and never solves a challenge.

`real` tells `apply.submit` whether the live switches apply (CONTRACTS §12): True for PlaywrightBrowser, False for
FakeBrowser (an in-memory form; nothing leaves the machine).

PlaywrightBrowser launches the installed browser (`settings.apply.browser_channel`, default "msedge"; no browser
download), appends `settings.user_agent` to the browser's user agent, blocks images/media/fonts, blocks service
workers and downloads, and with `network=False` (tests) aborts every request except file:, data:, about: and blob:.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import dom
from .fields import match_option

log = logging.getLogger(__name__)

# A 1x1 transparent PNG: what FakeBrowser writes as its "screenshot".
_PNG_1PX = bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                         "1f15c4890000000d4944415478da63f8ffff3f0005fe02fe0dc6a1a10000000049454e44ae426082")
_LOCAL_SCHEMES = ("file:", "data:", "about:", "blob:")
_BLOCKED_TYPES = frozenset({"image", "media", "font"})


class BrowserError(RuntimeError):
    """The form could not be opened or used (navigation failed, the page broke). Nothing was submitted."""


class BrowserUnavailable(BrowserError):
    """Playwright is not installed or the configured browser cannot be launched."""


@dataclass
class FormRead:
    """What a browser saw on a form page."""
    url: str
    fields: list[dict[str, Any]] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    closed: str | None = None
    title: str = ""
    final_url: str = ""
    known: bool = True        # False: FakeBrowser has no page for this URL


@dataclass
class FillOutcome:
    """The result of one fill (and maybe submit) attempt."""
    url: str
    filled: list[str] = field(default_factory=list)
    missing_required: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    closed: str | None = None
    submitted: bool = False               # the final submit button was clicked
    confirmation: str | None = None
    errors: list[str] = field(default_factory=list)   # validation messages shown after the click
    screenshot_path: str | None = None    # the filled form
    after_screenshot_path: str | None = None
    final_url: str = ""
    held_back: list[str] = field(default_factory=list)   # file fields not attached in a dry run (attaching can upload)


def _norm(text: str | None) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def pair_plan(plan: list[dict[str, Any]], fields: list[dict[str, Any]]) -> list[tuple[dict[str, Any], dict | None]]:
    """Each planned answer with the live field it belongs to (same name, else same label), or None."""
    by_name = {f["name"]: f for f in fields if f.get("name")}
    by_label: dict[str, dict] = {}
    for f in fields:
        by_label.setdefault(_norm(f.get("label")), f)
    out = []
    for p in plan:
        live = by_name.get(p.get("name") or "") or (by_label.get(_norm(p.get("label"))) if _norm(p.get("label"))
                                                     else None)
        out.append((p, live))
    return out


def _empty(value: Any) -> bool:
    return value is None or value is False or value == "" or value == []


def coerce_value(plan_item: dict[str, Any], live: dict[str, Any]) -> tuple[Any, str | None]:
    """The value to put in `live` for a planned answer, or (None, problem)."""
    value = plan_item.get("value")
    ftype = live.get("type")
    label = live.get("label") or live.get("name")
    if ftype in ("select", "radio"):
        opt = match_option(value, live.get("options") or [])
        return (opt, None) if opt else (None, f"{label}: no option matches the approved answer")
    if ftype in ("multiselect", "checkbox_group"):
        values = value if isinstance(value, list) else [value]
        picked = [match_option(v, live.get("options") or []) for v in values]
        if not values or any(p is None for p in picked):
            return None, f"{label}: an approved choice is not among the options"
        return picked, None
    if ftype == "checkbox":
        if isinstance(value, bool):
            return value, None
        text = str(value or "").strip().lower()
        if text in ("yes", "true", "checked", "i agree", "agree", "1"):
            return True, None
        if text in ("no", "false", "unchecked", "0"):
            return False, None
        return None, f"{label}: not a yes/no answer"
    if ftype == "file":
        path = Path(str(value or ""))
        if not value or not path.is_file():
            return None, f"{label}: the file to upload does not exist"
        return str(path), None
    return ("" if value is None else str(value)), None


def _shot_paths(screenshot_path: str | Path | None) -> tuple[Path | None, Path | None]:
    if not screenshot_path:
        return None, None
    p = Path(screenshot_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p, p.with_name(p.stem + "-after" + (p.suffix or ".png"))


# ----------------------------------------------------------------------------------------------- fake
class FakeBrowser:
    """An in-memory browser over synthetic HTML (tests, the offline demo). Nothing touches the network.

    `pages` maps URLs to HTML (a string or a path to a fixture file). A URL without a page behaves like a plain form
    with exactly the planned fields. `after_submit` maps URLs to the page shown after the submit click (default: a
    confirmation with `confirmation` as its text); `errors` maps URLs to exceptions raised when they are opened.
    Records `visits`, `fills` (url -> {name: value}), `submits` and `screenshots` for assertions.
    """
    real = False

    def __init__(self, pages: dict[str, str | Path] | None = None, *,
                 after_submit: dict[str, str | Path] | None = None, confirmation: str = "Thank you for applying!",
                 errors: dict[str, BaseException] | None = None) -> None:
        self.pages = {u: self._load(h) for u, h in (pages or {}).items()}
        self.after_submit = {u: self._load(h) for u, h in (after_submit or {}).items()}
        self.confirmation = confirmation
        self.errors = dict(errors or {})
        self.visits: list[str] = []
        self.fills: list[tuple[str, dict[str, Any]]] = []
        self.submits: list[str] = []
        self.screenshots: list[str] = []
        self.closed = False

    @staticmethod
    def _load(html: str | Path) -> str:
        if isinstance(html, Path):
            return html.read_text(encoding="utf-8")
        return html

    def __enter__(self) -> FakeBrowser:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self.closed = True

    def _open(self, url: str) -> dom.Node | None:
        self.visits.append(url)
        if url in self.errors:
            raise self.errors[url]
        html = self.pages.get(url)
        return dom.parse_html(html) if html is not None else None

    def read_form(self, url: str) -> FormRead:
        """Fields and blockers of the page at `url` (known=False when there is no page for it)."""
        root = self._open(url)
        if root is None:
            return FormRead(url=url, final_url=url, known=False)
        title = next((n.text() for n in root.iter() if n.tag == "title"), "")
        return FormRead(url=url, fields=dom.extract_fields(root), blockers=dom.detect_blockers(root),
                        closed=dom.detect_closed(root.text()), title=title, final_url=url)

    def _shoot(self, path: Path | None) -> str | None:
        if path is None:
            return None
        path.write_bytes(_PNG_1PX)
        self.screenshots.append(str(path))
        return str(path)

    def fill_form(self, url: str, plan: list[dict[str, Any]], *, submit: bool,
                  screenshot_path: str | Path | None = None) -> FillOutcome:
        """Fill the in-memory form; click submit only when asked and nothing required is missing."""
        shot, after = _shot_paths(screenshot_path)
        root = self._open(url)
        out = FillOutcome(url=url, final_url=url)
        if root is None:
            live_fields = [{"label": p.get("label"), "name": p.get("name"), "type": p.get("type") or "text",
                            "required": bool(p.get("required")), "options": list(p.get("options") or []),
                            "refs": [i]} for i, p in enumerate(plan)]
        else:
            out.blockers = dom.detect_blockers(root)
            out.closed = dom.detect_closed(root.text())
            if out.blockers or out.closed:
                out.screenshot_path = self._shoot(shot)
                return out
            live_fields = dom.extract_fields(root)
        values: dict[str, Any] = {}
        for item, live in pair_plan(plan, live_fields):
            if live is None:
                out.problems.append(f"{item.get('label') or item.get('name')}: not on the live form")
                continue
            value, problem = coerce_value(item, live)
            if problem:
                out.problems.append(problem)
                continue
            values[live["name"]] = value
            out.filled.append(live["name"])
        self.fills.append((url, values))
        out.missing_required = [f.get("label") or f["name"] for f in live_fields
                                if f.get("required") and _empty(values.get(f["name"]))]
        out.screenshot_path = self._shoot(shot)
        if not submit or out.missing_required:
            return out
        if root is not None and not dom.submit_buttons(root):
            out.problems.append("no submit button found on the form")
            return out
        self.submits.append(url)
        out.submitted = True
        page = self.after_submit.get(url)
        if page is None:
            out.confirmation = self.confirmation
        else:
            result = dom.page_outcome(dom.parse_html(page), url)
            out.confirmation, out.errors = result["confirmation"], result["errors"]
            out.blockers, out.closed = result["blockers"], result["closed"]
        out.after_screenshot_path = self._shoot(after)
        return out


# ----------------------------------------------------------------------------------------------- playwright
class PlaywrightBrowser:
    """Playwright driving the installed Edge/Chrome (sync API; one instance per thread). See module docstring."""
    real = True

    def __init__(self, settings: Any, *, network: bool = True, headless: bool | None = None,
                 form_wait_s: float = 5.0) -> None:
        self.settings = settings
        self.network = network
        self.headless = settings.apply.headless if headless is None else headless
        self.timeout_ms = float(settings.apply.timeout_s) * 1000.0
        self.form_wait_ms = max(0.0, float(form_wait_s) * 1000.0)   # how long scripts may take to render a form
        self._pw: Any = None
        self._browser: Any = None
        self._user_agent: str | None = None
        self.aborted: list[str] = []          # requests this browser refused (network off, images, media, fonts)
        self._errors: tuple[type[BaseException], ...] = ()
        self._timeout_error: type[BaseException] | None = None

    def __repr__(self) -> str:
        return f"PlaywrightBrowser(channel={self.settings.apply.browser_channel!r}, network={self.network})"

    def __enter__(self) -> PlaywrightBrowser:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- lifecycle
    def _start(self) -> None:
        if self._browser is not None:
            return
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import TimeoutError as PlaywrightTimeout
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise BrowserUnavailable("Playwright is not installed: pip install \"jobpilot[apply]\" (it drives your "
                                     "installed Edge; no browser download is needed)") from exc
        self._errors = (PlaywrightError,)
        self._timeout_error = PlaywrightTimeout
        channel = self.settings.apply.browser_channel
        try:
            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(channel=channel, headless=self.headless)
        except PlaywrightError as exc:
            self.close()
            raise BrowserUnavailable(f"could not launch the {channel!r} browser with Playwright "
                                     f"({type(exc).__name__}); check settings.apply.browser_channel") from exc
        probe = self._browser.new_context()
        try:
            base = probe.new_page().evaluate("navigator.userAgent")
        finally:
            probe.close()
        self._user_agent = f"{base} {self.settings.user_agent}".strip()

    def close(self) -> None:
        """Close the browser and stop Playwright (safe to call twice)."""
        browser, pw = self._browser, self._pw
        self._browser = self._pw = None
        if browser is not None:
            try:
                browser.close()
            except self._errors as exc:     # already gone
                log.debug("browser close: %s", type(exc).__name__)
        if pw is not None:
            pw.stop()

    def _route(self, route: Any) -> None:
        request = route.request
        url = request.url
        if not url.startswith(_LOCAL_SCHEMES) and (not self.network or request.resource_type in _BLOCKED_TYPES):
            self.aborted.append(url.split("?")[0][:200])
            route.abort()
            return
        route.continue_()

    def _open(self, url: str) -> tuple[Any, Any, int | None]:
        self._start()
        context = self._browser.new_context(user_agent=self._user_agent, accept_downloads=False,
                                            service_workers="block", locale="en-US",
                                            viewport={"width": 1280, "height": 1000})
        context.set_default_timeout(self.timeout_ms)
        context.route("**/*", self._route)
        page = context.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=self.timeout_ms)
        except self._errors as exc:
            context.close()
            raise BrowserError(f"could not open the form ({type(exc).__name__})") from exc
        self._settle(page)
        return context, page, (response.status if response is not None else None)

    def _settle(self, page: Any, *, idle_ms: float = 8000.0, form: bool = True) -> None:
        """Wait for scripts to render the page (best effort; a slow page is read as it is)."""
        try:
            if page.url.startswith(_LOCAL_SCHEMES):
                page.wait_for_load_state("load", timeout=min(idle_ms, self.timeout_ms))
            else:
                page.wait_for_load_state("networkidle", timeout=min(idle_ms, self.timeout_ms))
        except self._errors:
            log.debug("page did not finish loading; reading it as it is")
        if not form:
            return
        try:
            page.wait_for_selector("input, select, textarea", timeout=min(self.form_wait_ms, self.timeout_ms))
        except self._errors:
            log.debug("no form controls appeared")

    def _frame_blockers(self, page: Any) -> list[str]:
        out = []
        for frame in page.frames[1:]:
            if re.search(dom.CAPTCHA_SRC, frame.url or "", re.I):
                out.append("CAPTCHA (challenge frame)")
        return out

    def _read(self, page: Any) -> dict[str, Any]:
        data = page.evaluate(dom.EXTRACT_JS)
        data["blockers"] = list(dict.fromkeys(list(data.get("blockers") or []) + self._frame_blockers(page)))
        return data

    # -- interface
    def read_form(self, url: str) -> FormRead:
        """Open `url` and read its fields and blockers. Nothing is typed or clicked."""
        context, page, status = self._open(url)
        try:
            data = self._read(page)
            closed = data.get("closed") or (f"HTTP {status}" if status and status >= 400 else None)
            return FormRead(url=url, fields=data.get("fields") or [], blockers=data.get("blockers") or [],
                            closed=closed, title=data.get("title") or "", final_url=data.get("url") or url)
        finally:
            context.close()

    def _fill_one(self, page: Any, live: dict[str, Any], value: Any) -> None:
        refs = live.get("refs") or []
        loc = page.locator(f'[data-jobpilot-field="{refs[0]}"]')
        ftype = live.get("type")
        if ftype in ("select",):
            loc.select_option(label=value)
        elif ftype == "multiselect":
            loc.select_option(label=list(value))
        elif ftype in ("radio", "checkbox_group"):
            wanted = [value] if ftype == "radio" else list(value)
            for opt, ref in zip(live.get("options") or [], refs):
                target = page.locator(f'[data-jobpilot-field="{ref}"]')
                if opt in wanted:
                    target.check()
                elif ftype == "checkbox_group" and target.is_checked():
                    target.uncheck()
        elif ftype == "checkbox":
            if value:
                loc.check()
            else:
                loc.uncheck()
        elif ftype == "file":
            loc.set_input_files(value)
        else:
            loc.fill(str(value))

    def fill_form(self, url: str, plan: list[dict[str, Any]], *, submit: bool,
                  screenshot_path: str | Path | None = None) -> FillOutcome:
        """Fill the live form; click the final submit only when `submit` and nothing required is missing."""
        shot, after = _shot_paths(screenshot_path)
        context, page, status = self._open(url)
        out = FillOutcome(url=url, final_url=url)
        try:
            data = self._read(page)
            out.blockers = data.get("blockers") or []
            out.closed = data.get("closed") or (f"HTTP {status}" if status and status >= 400 else None)
            if out.blockers or out.closed:
                out.screenshot_path = self._shoot(page, shot)
                return out
            for item, live in pair_plan(plan, data.get("fields") or []):
                if live is None:
                    out.problems.append(f"{item.get('label') or item.get('name')}: not on the live form")
                    continue
                value, problem = coerce_value(item, live)
                if problem:
                    out.problems.append(problem)
                    continue
                if not submit and live.get("type") == "file":
                    # Many ATS pages upload an attachment the moment it is chosen, so a dry run never attaches
                    # files: nothing of the owner's leaves the browser until the owner allows a real submit.
                    out.held_back.append(live.get("label") or live["name"])
                    continue
                try:
                    self._fill_one(page, live, value)
                except self._errors as exc:
                    out.problems.append(f"{live.get('label') or live['name']}: could not be filled "
                                        f"({type(exc).__name__})")
                    continue
                out.filled.append(live["name"])
            again = self._read(page)
            out.blockers = again.get("blockers") or []
            out.missing_required = [f.get("label") or f["name"] for f in again.get("fields") or []
                                    if f.get("required") and _empty(f.get("value"))
                                    and (f.get("label") or f["name"]) not in out.held_back]
            out.screenshot_path = self._shoot(page, shot)
            if not submit or out.missing_required or out.blockers:
                return out
            if not page.evaluate(dom.SUBMIT_JS):
                out.problems.append("no submit button found on the form")
                return out
            page.locator('[data-jobpilot-submit="1"]').first.click()
            out.submitted = True
            page.wait_for_timeout(1500)
            self._settle(page, idle_ms=15000.0, form=False)
            result = page.evaluate(dom.OUTCOME_JS)
            out.confirmation = result.get("confirmation")
            out.errors = result.get("errors") or []
            out.blockers = list(dict.fromkeys((result.get("blockers") or []) + self._frame_blockers(page)))
            out.closed = result.get("closed")
            out.final_url = result.get("url") or url
            out.after_screenshot_path = self._shoot(page, after)
            return out
        except self._errors as exc:
            if out.submitted:
                out.problems.append(f"the page broke after the submit click ({type(exc).__name__})")
                return out
            raise BrowserError(f"the form broke while filling it ({type(exc).__name__})") from exc
        finally:
            context.close()

    def _shoot(self, page: Any, path: Path | None) -> str | None:
        if path is None:
            return None
        try:
            page.screenshot(path=str(path), full_page=True)
        except self._errors as exc:
            log.warning("screenshot failed (%s)", type(exc).__name__)
            return None
        return str(path)


__all__ = ["BrowserError", "BrowserUnavailable", "FakeBrowser", "FillOutcome", "FormRead", "PlaywrightBrowser",
           "coerce_value", "pair_plan"]
