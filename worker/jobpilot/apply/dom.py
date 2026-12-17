"""Reading application forms: fields, blockers (CAPTCHA, login wall, email code), closed postings, confirmations.

The same rules run in two places, so the fake and the real browser agree on the synthetic fixtures:

* `parse_html` + `extract_fields` / `detect_blockers` / `page_outcome` work on a small Python tree (stdlib
  `html.parser`), used by `FakeBrowser` and by tests;
* `EXTRACT_JS` / `OUTCOME_JS` run the same steps in the page through Playwright (`PlaywrightBrowser`).
  The JavaScript also uses computed styles to skip CSS-hidden honeypot inputs, which the Python side cannot see.

Field records: `{"label", "name", "type", "required", "options", "refs", "value"}`. `refs` are indices the browser
writes into `data-jobpilot-field` so it can find each control again (one per radio/checkbox option).

Label rules, in order: `<label for=id>`, a wrapping `<label>`, `aria-labelledby`, `aria-label`, then a label-like
element in the closest field container (`fieldset`, `li`, or a class containing field / question / form-group),
then `placeholder`, `title`, `name`. Radio and checkbox groups take the fieldset legend or the container label.
Required = the `required` / `aria-required` attribute or a `*` / `✱` marker in the label.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from html.parser import HTMLParser
from typing import Any

# Patterns shared with the JavaScript below (case-insensitive in both languages).
CAPTCHA_SRC = r"recaptcha|hcaptcha|challenges\.cloudflare\.com|turnstile|arkoselabs|funcaptcha|geetest|captcha"
CAPTCHA_CLASS = r"g-recaptcha|h-captcha|cf-turnstile|grecaptcha|frc-captcha|captcha"
CAPTCHA_NAMES = ("g-recaptcha-response", "h-captcha-response", "cf-turnstile-response")
LOGIN_TEXT = (r"sign in to (apply|continue)|log ?in to (apply|continue)|create an account to (apply|continue)|"
              r"you (must|need to) (be logged in|log ?in|sign in)|please (log ?in|sign in) to")
VERIFY_TEXT = (r"verification code|security code|one[- ]time (pass)?code|enter the code|"
               r"we (sent|emailed|have sent) (you )?(a|an|the) (code|verification)|check your (email|inbox) for "
               r"(a|the) code|confirm your email (address )?to continue")
CODE_FIELD = r"code|otp|\bpin\b|verif|security"
CLOSED_TEXT = (r"no longer accepting applications|(job|position|posting|role) (is )?(no longer|not) "
               r"(available|open|active)|position has been filled|(job|posting) has (been )?closed|"
               r"this job (has )?expired|page (you requested )?(was )?not found|404 not found")
CONFIRM_TEXT = (r"thank you for (applying|your application|submitting)|thanks for (applying|your application)|"
                r"application (was |has been )?(successfully )?(submitted|received|sent)|"
                r"we('ve| have) received your application|successfully (submitted|applied)|"
                r"your application is (in|complete)")
ERROR_TEXT = (r"(this|the) field is required|\bis required\b|can'?t be blank|cannot be blank|"
              r"please (fill|complete|enter|select|upload|provide)|invalid (email|phone|format|value)|"
              r"must be (a valid|at least)")
SUBMIT_TEXT = r"^(submit( (my )?application)?|apply( now)?|send( application)?|finish|complete application)$"
PLACEHOLDER_OPTION = r"^(select|choose|please (select|choose)|pick)\b|^[-—–.\s]*$"
CONTAINER_CLASS = r"field|question|form-group|input-wrapper|form-row|formrow|entry"
LABELISH_CLASS = r"label|question-title|title"

SKIP_INPUT_TYPES = frozenset({"hidden", "submit", "button", "reset", "image", "password", "search"})
_VOID = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source",
                   "track", "wbr"})
_NO_TEXT = frozenset({"script", "style", "template", "noscript", "head", "title"})
_CONTROL_TAGS = frozenset({"input", "select", "textarea"})
_I = re.IGNORECASE


class Node:
    """An element of the parsed page (children are Nodes or text strings)."""
    __slots__ = ("tag", "attrs", "children", "parent")

    def __init__(self, tag: str, attrs: dict[str, str], parent: "Node | None") -> None:
        self.tag = tag
        self.attrs = attrs
        self.children: list[Node | str] = []
        self.parent = parent

    def get(self, name: str, default: str | None = None) -> str | None:
        return self.attrs.get(name, default)

    def has(self, name: str) -> bool:
        return name in self.attrs

    @property
    def classes(self) -> str:
        return self.attrs.get("class") or ""

    def iter(self) -> Iterator["Node"]:
        """Descendant elements in document order."""
        for child in self.children:
            if isinstance(child, Node):
                yield child
                yield from child.iter()

    def ancestors(self) -> Iterator["Node"]:
        node = self.parent
        while node is not None:
            yield node
            node = node.parent

    def closest(self, pred: Callable[["Node"], bool]) -> "Node | None":
        if pred(self):
            return self
        return next((a for a in self.ancestors() if pred(a)), None)

    def contains(self, other: "Node") -> bool:
        return other is self or any(a is self for a in other.ancestors())

    def text(self, *, skip: "Node | None" = None, controls: bool = False) -> str:
        """Whitespace-collapsed text; `skip` leaves out one subtree, controls' own text is left out by default."""
        parts: list[str] = []

        def walk(node: Node) -> None:
            for child in node.children:
                if isinstance(child, str):
                    parts.append(child)
                elif child is skip or child.tag in _NO_TEXT or (not controls and child.tag in
                                                                   ("select", "textarea", "option", "button")):
                    continue
                else:
                    walk(child)

        walk(self)
        return " ".join(" ".join(parts).split())


class _Builder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#document", {}, None)
        self.stack: list[Node] = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        current = self.stack[-1]
        if tag == "option" and current.tag == "option":
            self.stack.pop()
            current = self.stack[-1]
        node = Node(tag, {k.lower(): (v if v is not None else "") for k, v in attrs}, current)
        current.children.append(node)
        if tag not in _VOID:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        current = self.stack[-1]
        current.children.append(Node(tag.lower(), {k.lower(): (v if v is not None else "") for k, v in attrs},
                                     current))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in _VOID:
            return
        for i in range(len(self.stack) - 1, 0, -1):
            if self.stack[i].tag == tag:
                del self.stack[i:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


def parse_html(markup: str) -> Node:
    """A tolerant element tree of `markup` (no scripts run)."""
    builder = _Builder()
    builder.feed(markup or "")
    builder.close()
    return builder.root


# ------------------------------------------------------------------------------------------------- fields
def _style_hidden(node: Node) -> bool:
    style = (node.get("style") or "").replace(" ", "").lower()
    return "display:none" in style or "visibility:hidden" in style


def is_hidden(node: Node) -> bool:
    """Hidden by attributes or inline style on the element or an ancestor (file inputs never count as hidden)."""
    if node.tag == "input" and (node.get("type") or "").lower() == "file":
        return False
    for n in [node, *node.ancestors()]:
        if n.has("hidden") or (n.get("aria-hidden") or "").lower() == "true" or _style_hidden(n):
            return True
    return False


def _input_type(node: Node) -> str:
    if node.tag == "select":
        return "multiselect" if node.has("multiple") else "select"
    if node.tag == "textarea":
        return "textarea"
    return (node.get("type") or "text").strip().lower() or "text"


def _is_container(node: Node) -> bool:
    return (node.tag in ("fieldset", "li") or (node.get("role") or "") in ("group", "radiogroup")
            or bool(re.search(CONTAINER_CLASS, node.classes, _I)))


def _is_labelish(node: Node) -> bool:
    return node.tag in ("label", "legend", "h3", "h4", "h5") or bool(re.search(LABELISH_CLASS, node.classes, _I))


def _is_option_label(node: Node, by_id: dict[str, Node]) -> bool:
    """A label that belongs to one radio/checkbox option rather than to the question."""
    if node.tag != "label":
        return False
    target = by_id.get(node.get("for") or "")
    if target is not None and _input_type(target) in ("radio", "checkbox"):
        return True
    return any(n.tag == "input" and _input_type(n) in ("radio", "checkbox") for n in node.iter())


class _Page:
    def __init__(self, root: Node) -> None:
        self.root = root
        self.by_id: dict[str, Node] = {}
        self.labels_for: dict[str, Node] = {}
        for n in root.iter():
            if n.get("id") and n.get("id") not in self.by_id:
                self.by_id[n.get("id") or ""] = n
            if n.tag == "label" and n.get("for") and n.get("for") not in self.labels_for:
                self.labels_for[n.get("for") or ""] = n

    def own_label(self, el: Node) -> str:
        if el.get("id") and el.get("id") in self.labels_for:
            return self.labels_for[el.get("id") or ""].text()
        wrap = el.closest(lambda n: n.tag == "label")
        if wrap is not None:
            return wrap.text(skip=el)
        ids = (el.get("aria-labelledby") or "").split()
        if ids:
            return " ".join(self.by_id[i].text() for i in ids if i in self.by_id)
        return el.get("aria-label") or ""

    def container_label(self, el: Node) -> str:
        for depth, anc in enumerate(el.ancestors()):
            if depth > 6 or anc.tag in ("form", "body", "#document"):
                break
            if not _is_container(anc):
                continue
            if anc.tag == "fieldset":
                legend = next((c for c in anc.children if isinstance(c, Node) and c.tag == "legend"), None)
                if legend is not None and legend.text():
                    return legend.text()
            for cand in anc.iter():
                if cand.contains(el) or not _is_labelish(cand) or _is_option_label(cand, self.by_id):
                    continue
                if any(n.tag in _CONTROL_TAGS for n in cand.iter()):
                    continue
                text = cand.text()
                if text:
                    return text
        return ""

    def label(self, el: Node) -> str:
        return (self.own_label(el) or self.container_label(el) or el.get("placeholder") or el.get("title")
                or el.get("name") or "")

    def group_label(self, el: Node) -> str:
        group = el.closest(lambda n: (n.get("role") or "") in ("radiogroup", "group"))
        if group is not None:
            ids = (group.get("aria-labelledby") or "").split()
            if ids:
                return " ".join(self.by_id[i].text() for i in ids if i in self.by_id)
            if group.get("aria-label"):
                return group.get("aria-label") or ""
        return self.container_label(el) or el.get("name") or ""


def _options(select: Node) -> list[str]:
    out = []
    for opt in select.iter():
        if opt.tag != "option":
            continue
        text = opt.text(controls=True)
        if (opt.get("value") or "") == "" and re.search(PLACEHOLDER_OPTION, text, _I):
            continue
        if text:
            out.append(text)
    return out


def _marked(text: str) -> bool:
    return "*" in text or "✱" in text


def extract_fields(root: Node) -> list[dict[str, Any]]:
    """Visible form fields of a page, in document order (see module docstring)."""
    page = _Page(root)
    controls = [n for n in root.iter() if n.tag in _CONTROL_TAGS]
    visible = [n for n in controls
               if not (n.tag == "input" and _input_type(n) in SKIP_INPUT_TYPES) and not is_hidden(n)]
    groups: dict[tuple[str, str], list[Node]] = {}
    for n in visible:
        t = _input_type(n)
        if t in ("radio", "checkbox") and n.get("name"):
            groups.setdefault((t, n.get("name") or ""), []).append(n)
    fields: list[dict[str, Any]] = []
    emitted: dict[tuple[str, str], dict[str, Any]] = {}
    for ref, n in enumerate(visible):
        t = _input_type(n)
        key = (t, n.get("name") or "")
        members = groups.get(key, [])
        if t in ("radio", "checkbox") and len(members) > 1 or t == "radio":
            if key in emitted:
                field = emitted[key]
                field["options"].append(page.own_label(n) or n.get("value") or "")
                field["refs"].append(ref)
                field["required"] = field["required"] or n.has("required") or \
                    (n.get("aria-required") or "") == "true"
                continue
            raw = page.group_label(n)
            field = {"label": raw, "name": n.get("name") or f"field_{ref}",
                     "type": "radio" if t == "radio" else "checkbox_group",
                     "required": n.has("required") or (n.get("aria-required") or "") == "true" or _marked(raw),
                     "options": [page.own_label(n) or n.get("value") or ""], "refs": [ref], "value": None}
            emitted[key] = field
            fields.append(field)
            continue
        raw = page.label(n)
        field = {"label": raw, "name": n.get("name") or n.get("id") or f"field_{ref}", "type": t,
                 "required": n.has("required") or (n.get("aria-required") or "") == "true" or _marked(raw),
                 "options": _options(n) if n.tag == "select" else [], "refs": [ref], "value": None}
        fields.append(field)
    for f in fields:
        f["label"] = " ".join(re.sub(r"[*✱]+", " ", f["label"]).split()).strip(" :")
    return fields


# ------------------------------------------------------------------------------------------------- blockers
def detect_blockers(root: Node) -> list[str]:
    """Why a person must take over: CAPTCHA widgets, a login wall, an email verification-code step."""
    found: list[str] = []
    text = root.text()
    for n in root.iter():
        src = n.get("src") or ""
        if n.tag in ("iframe", "script") and re.search(CAPTCHA_SRC, src, _I):
            found.append(f"CAPTCHA ({_captcha_kind(src)} {n.tag})")
        elif n.tag == "iframe" and re.search("captcha", n.get("title") or "", _I):
            found.append("CAPTCHA (iframe)")
        elif re.search(CAPTCHA_CLASS, n.classes, _I) or n.has("data-sitekey"):
            found.append(f"CAPTCHA ({_captcha_kind(n.classes)} widget)")
        elif (n.get("name") or "") in CAPTCHA_NAMES:
            found.append(f"CAPTCHA ({_captcha_kind(n.get('name') or '')} response field)")
        elif n.tag == "input" and (n.get("type") or "").lower() == "password":
            found.append("login wall (password field)")
    if re.search(LOGIN_TEXT, text, _I):
        found.append("login wall (sign-in required)")
    if re.search(VERIFY_TEXT, text, _I):
        page = _Page(root)
        if any(re.search(CODE_FIELD, f"{n.get('name') or ''} {n.get('id') or ''} {page.label(n)}", _I)
               for n in root.iter() if n.tag == "input" and not is_hidden(n)):
            found.append("email verification code step")
    return list(dict.fromkeys(found))


def _captcha_kind(text: str) -> str:
    low = text.lower()
    if "hcaptcha" in low or "h-captcha" in low:
        return "hCaptcha"
    if "turnstile" in low or "cloudflare" in low:
        return "Cloudflare Turnstile"
    if "recaptcha" in low:
        return "reCAPTCHA"
    return "captcha"


def detect_closed(text: str) -> str | None:
    """A 'posting closed' message on the page, if any."""
    m = re.search(CLOSED_TEXT, text or "", _I)
    return m.group(0) if m else None


def page_outcome(root: Node, url: str = "") -> dict[str, Any]:
    """After a submit click: confirmation text, validation errors and blockers on the resulting page."""
    text = root.text()
    m = re.search(CONFIRM_TEXT, text, _I)
    errors = []
    for n in root.iter():
        if (n.get("role") or "") == "alert" or re.search(r"(^|[\s_-])error", n.classes, _I):
            t = n.text()
            if t and re.search(ERROR_TEXT, t, _I):
                errors.append(t[:200])
    confirmed = bool(m) or bool(re.search(r"/(confirmation|thank[-_]?you|thanks|success|submitted)\b", url, _I))
    return {"confirmation": (m.group(0) if m else ("confirmation page" if confirmed else None)),
            "errors": list(dict.fromkeys(errors))[:10], "blockers": detect_blockers(root),
            "closed": detect_closed(text)}


def submit_buttons(root: Node) -> list[Node]:
    """Candidate final-submit buttons of a page (type=submit, or a button whose text says submit/apply)."""
    out = []
    for n in root.iter():
        if n.tag == "button" and ((n.get("type") or "submit").lower() == "submit"
                                  or re.search(SUBMIT_TEXT, n.text(), _I)):
            out.append(n)
        elif n.tag == "input" and (n.get("type") or "").lower() == "submit":
            out.append(n)
    return out


# ------------------------------------------------------------------------------------------------- JavaScript
_PATTERNS = json.dumps({
    "captchaSrc": CAPTCHA_SRC, "captchaClass": CAPTCHA_CLASS, "captchaNames": list(CAPTCHA_NAMES),
    "login": LOGIN_TEXT, "verify": VERIFY_TEXT, "codeField": CODE_FIELD, "closed": CLOSED_TEXT,
    "confirm": CONFIRM_TEXT, "error": ERROR_TEXT, "submit": SUBMIT_TEXT, "placeholder": PLACEHOLDER_OPTION,
    "container": CONTAINER_CLASS, "labelish": LABELISH_CLASS, "skipTypes": sorted(SKIP_INPUT_TYPES),
})

_JS_COMMON = """
const P = %s;
const rx = (s) => new RegExp(s, "i");
const norm = (s) => (s || "").replace(/\\s+/g, " ").trim();
const NO_TEXT = new Set(["SCRIPT", "STYLE", "TEMPLATE", "NOSCRIPT", "HEAD", "TITLE"]);
const CONTROL_TEXT = new Set(["SELECT", "TEXTAREA", "OPTION", "BUTTON"]);
function textOf(node, skip, controls) {
  const parts = [];
  const walk = (n) => {
    for (const c of n.childNodes) {
      if (c.nodeType === 3) parts.push(c.nodeValue);
      else if (c.nodeType === 1) {
        if (c === skip || NO_TEXT.has(c.tagName) || (!controls && CONTROL_TEXT.has(c.tagName))) continue;
        walk(c);
      }
    }
  };
  walk(node);
  return norm(parts.join(" "));
}
const cls = (el) => (typeof el.className === "string" ? el.className : (el.getAttribute("class") || ""));
function styleHidden(el) {
  const st = (el.getAttribute("style") || "").replace(/\\s/g, "").toLowerCase();
  return st.includes("display:none") || st.includes("visibility:hidden");
}
function isHidden(el) {
  const type = (el.getAttribute("type") || "").toLowerCase();
  if (el.tagName === "INPUT" && type === "file") return false;
  for (let n = el; n && n.nodeType === 1; n = n.parentElement) {
    if (n.hasAttribute("hidden") || (n.getAttribute("aria-hidden") || "").toLowerCase() === "true" || styleHidden(n))
      return true;
  }
  const cs = window.getComputedStyle(el);
  if (cs.display === "none" || cs.visibility === "hidden") return true;
  if (typeof el.checkVisibility === "function" && !el.checkVisibility({ checkVisibilityCSS: true })) return true;
  if (el.offsetParent === null && cs.position !== "fixed") return true;
  const r = el.getBoundingClientRect();
  if (r.right < 0 || r.bottom < 0) return true;
  return false;
}
function inputType(el) {
  if (el.tagName === "SELECT") return el.multiple ? "multiselect" : "select";
  if (el.tagName === "TEXTAREA") return "textarea";
  return (el.getAttribute("type") || "text").trim().toLowerCase() || "text";
}
function isContainer(n) {
  return n.tagName === "FIELDSET" || n.tagName === "LI" || ["group", "radiogroup"].includes(n.getAttribute("role") || "")
    || rx(P.container).test(cls(n));
}
function isLabelish(n) {
  return ["LABEL", "LEGEND", "H3", "H4", "H5"].includes(n.tagName) || rx(P.labelish).test(cls(n));
}
function isOptionLabel(n) {
  if (n.tagName !== "LABEL") return false;
  const f = n.getAttribute("for");
  const t = f ? document.getElementById(f) : null;
  if (t && ["radio", "checkbox"].includes(inputType(t))) return true;
  return Array.from(n.querySelectorAll("input")).some((i) => ["radio", "checkbox"].includes(inputType(i)));
}
function ownLabel(el) {
  if (el.id) {
    const l = Array.from(document.querySelectorAll("label[for]")).find((x) => x.getAttribute("for") === el.id);
    if (l) return textOf(l);
  }
  const wrap = el.closest("label");
  if (wrap) return textOf(wrap, el);
  const ids = (el.getAttribute("aria-labelledby") || "").split(/\\s+/).filter(Boolean);
  if (ids.length) return norm(ids.map((i) => { const x = document.getElementById(i); return x ? textOf(x) : ""; }).join(" "));
  return el.getAttribute("aria-label") || "";
}
function containerLabel(el) {
  let depth = 0;
  for (let a = el.parentElement; a; a = a.parentElement, depth++) {
    if (depth > 6 || a.tagName === "FORM" || a.tagName === "BODY") break;
    if (!isContainer(a)) continue;
    if (a.tagName === "FIELDSET") {
      const legend = Array.from(a.children).find((c) => c.tagName === "LEGEND");
      if (legend && textOf(legend)) return textOf(legend);
    }
    for (const cand of a.querySelectorAll("*")) {
      if (cand.contains(el) || !isLabelish(cand) || isOptionLabel(cand)) continue;
      if (cand.querySelector("input, select, textarea")) continue;
      const t = textOf(cand);
      if (t) return t;
    }
  }
  return "";
}
function labelOf(el) {
  return ownLabel(el) || containerLabel(el) || el.getAttribute("placeholder") || el.getAttribute("title")
    || el.getAttribute("name") || "";
}
function groupLabel(el) {
  const g = el.closest('[role="radiogroup"], [role="group"]');
  if (g) {
    const ids = (g.getAttribute("aria-labelledby") || "").split(/\\s+/).filter(Boolean);
    if (ids.length) return norm(ids.map((i) => { const x = document.getElementById(i); return x ? textOf(x) : ""; }).join(" "));
    if (g.getAttribute("aria-label")) return g.getAttribute("aria-label");
  }
  return containerLabel(el) || el.getAttribute("name") || "";
}
const marked = (t) => t.includes("*") || t.includes("✱");
const req = (el) => el.hasAttribute("required") || (el.getAttribute("aria-required") || "") === "true";
function blockers() {
  const found = [];
  const kind = (t) => { t = (t || "").toLowerCase();
    return t.includes("hcaptcha") || t.includes("h-captcha") ? "hCaptcha"
      : (t.includes("turnstile") || t.includes("cloudflare")) ? "Cloudflare Turnstile"
      : t.includes("recaptcha") ? "reCAPTCHA" : "captcha"; };
  for (const n of document.querySelectorAll("*")) {
    const src = n.getAttribute("src") || "";
    if (["IFRAME", "SCRIPT"].includes(n.tagName) && rx(P.captchaSrc).test(src)) found.push(`CAPTCHA (${kind(src)} ${n.tagName.toLowerCase()})`);
    else if (n.tagName === "IFRAME" && /captcha/i.test(n.getAttribute("title") || "")) found.push("CAPTCHA (iframe)");
    else if (rx(P.captchaClass).test(cls(n)) || n.hasAttribute("data-sitekey")) found.push(`CAPTCHA (${kind(cls(n))} widget)`);
    else if (P.captchaNames.includes(n.getAttribute("name") || "")) found.push(`CAPTCHA (${kind(n.getAttribute("name"))} response field)`);
    else if (n.tagName === "INPUT" && (n.getAttribute("type") || "").toLowerCase() === "password") found.push("login wall (password field)");
  }
  const text = textOf(document.body || document.documentElement);
  if (rx(P.login).test(text)) found.push("login wall (sign-in required)");
  if (rx(P.verify).test(text)) {
    const codeInput = Array.from(document.querySelectorAll("input")).some((n) => !isHidden(n) &&
      rx(P.codeField).test(`${n.getAttribute("name") || ""} ${n.id || ""} ${labelOf(n)}`));
    if (codeInput) found.push("email verification code step");
  }
  return Array.from(new Set(found));
}
function readValue(el) {
  const t = inputType(el);
  if (t === "checkbox" || t === "radio") return el.checked;
  if (t === "file") return el.files && el.files.length > 0 ? el.files[0].name : "";
  if (el.tagName === "SELECT") {
    const o = el.selectedOptions && el.selectedOptions[0];
    if (!o) return "";
    if ((o.value || "") === "" && rx(P.placeholder).test(textOf(o, null, true))) return "";
    return textOf(o, null, true);
  }
  return el.value || "";
}
"""

EXTRACT_JS = "() => {" + (_JS_COMMON % _PATTERNS) + """
  const controls = Array.from(document.querySelectorAll("input, select, textarea"));
  const visible = controls.filter((n) => !(n.tagName === "INPUT" && P.skipTypes.includes(inputType(n))) && !isHidden(n));
  const groups = {};
  for (const n of visible) {
    const t = inputType(n);
    if ((t === "radio" || t === "checkbox") && n.getAttribute("name")) {
      const k = t + "|" + n.getAttribute("name");
      (groups[k] = groups[k] || []).push(n);
    }
  }
  const fields = []; const emitted = {};
  visible.forEach((n, ref) => {
    n.setAttribute("data-jobpilot-field", String(ref));
    const t = inputType(n);
    const k = t + "|" + (n.getAttribute("name") || "");
    const members = groups[k] || [];
    if (((t === "radio" || t === "checkbox") && members.length > 1) || t === "radio") {
      if (emitted[k]) {
        const f = emitted[k];
        f.options.push(ownLabel(n) || n.getAttribute("value") || "");
        f.refs.push(ref);
        f.required = f.required || req(n);
        if (n.checked) f.value = (f.type === "radio") ? (ownLabel(n) || n.value) : [...(f.value || []), ownLabel(n) || n.value];
        return;
      }
      const raw = groupLabel(n);
      const f = { label: raw, name: n.getAttribute("name") || `field_${ref}`, type: t === "radio" ? "radio" : "checkbox_group",
        required: req(n) || marked(raw), options: [ownLabel(n) || n.getAttribute("value") || ""], refs: [ref],
        value: n.checked ? (t === "radio" ? (ownLabel(n) || n.value) : [ownLabel(n) || n.value]) : null };
      emitted[k] = f; fields.push(f); return;
    }
    const raw = labelOf(n);
    const opts = n.tagName === "SELECT" ? Array.from(n.querySelectorAll("option")).filter((o) =>
      !((o.getAttribute("value") || "") === "" && rx(P.placeholder).test(textOf(o, null, true)))).map((o) => textOf(o, null, true)).filter(Boolean) : [];
    fields.push({ label: raw, name: n.getAttribute("name") || n.id || `field_${ref}`, type: t,
      required: req(n) || marked(raw), options: opts, refs: [ref], value: readValue(n) });
  });
  for (const f of fields) f.label = norm(f.label.replace(/[*✱]+/g, " ")).replace(/^[\\s:]+|[\\s:]+$/g, "");
  const text = textOf(document.body || document.documentElement);
  const closed = (text.match(rx(P.closed)) || [null])[0];
  return { fields, blockers: blockers(), closed, title: document.title || "", url: location.href };
}"""

OUTCOME_JS = "() => {" + (_JS_COMMON % _PATTERNS) + """
  const text = textOf(document.body || document.documentElement);
  const m = text.match(rx(P.confirm));
  const errors = [];
  for (const n of document.querySelectorAll('[role="alert"], [class*="error"], [class*="Error"]')) {
    const t = textOf(n);
    if (t && rx(P.error).test(t)) errors.push(t.slice(0, 200));
  }
  const url = location.href;
  const confirmed = !!m || /\\/(confirmation|thank[-_]?you|thanks|success|submitted)\\b/i.test(url);
  return { confirmation: m ? m[0] : (confirmed ? "confirmation page" : null), errors: Array.from(new Set(errors)).slice(0, 10),
    blockers: blockers(), closed: (text.match(rx(P.closed)) || [null])[0], url };
}"""

SUBMIT_JS = "() => {" + (_JS_COMMON % _PATTERNS) + """
  const cands = [];
  for (const n of document.querySelectorAll("button, input[type=submit]")) {
    if (isHidden(n)) continue;
    const isBtn = n.tagName === "BUTTON";
    const type = (n.getAttribute("type") || (isBtn ? "submit" : "")).toLowerCase();
    const text = isBtn ? textOf(n, null, true) : (n.getAttribute("value") || "");
    if (type === "submit" || rx(P.submit).test(text)) cands.push(n);
  }
  if (!cands.length) return null;
  const best = cands.find((n) => rx(P.submit).test(n.tagName === "BUTTON" ? textOf(n, null, true) : (n.getAttribute("value") || ""))) || cands[cands.length - 1];
  best.setAttribute("data-jobpilot-submit", "1");
  return true;
}"""


__all__ = ["CONFIRM_TEXT", "EXTRACT_JS", "Node", "OUTCOME_JS", "SUBMIT_JS", "detect_blockers", "detect_closed",
           "extract_fields", "is_hidden", "page_outcome", "parse_html", "submit_buttons"]
