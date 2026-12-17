"""Single-column, ATS-friendly HTML resume.

ATS rules followed: one column, real headings (h1/h2/h3) and lists, standard fonts, no tables, images, icons,
columns or text in headers/footers, links written out as text. A Content-Security-Policy blocks any network load
when the file is opened or printed. Each bullet carries `data-fact="<id>"` so checks can map text back to facts.
"""
from __future__ import annotations

from html import escape

from ..rag.profile import Profile
from .select import Bullet, Role, format_period

CSS = """
@page { size: A4; margin: 14mm 16mm; }
body { font-family: Arial, Helvetica, sans-serif; font-size: 10.5pt; line-height: 1.35; color: #111;
       max-width: 178mm; margin: 0 auto; }
h1 { font-size: 18pt; margin: 0 0 2pt; }
p.contact { margin: 0 0 6pt; }
h2 { font-size: 11pt; text-transform: uppercase; letter-spacing: .04em; border-bottom: 1px solid #888;
     margin: 10pt 0 4pt; padding-bottom: 1pt; }
h3 { font-size: 10.5pt; margin: 6pt 0 1pt; }
span.period { font-weight: normal; }
ul { margin: 2pt 0 4pt 14pt; padding: 0; }
li { margin: 0 0 2pt; }
p { margin: 0 0 3pt; }
"""


def summary_text(profile: Profile) -> str:
    """Summary sentence from profile fields only (headline, years, work authorisation); no model involved."""
    bits = []
    if profile.headline:
        bits.append(profile.headline.rstrip(".") + ".")
    years = profile.person.get("years_experience")
    if years is not None:
        bits.append(f"{years} years of experience.")
    if profile.person.get("work_authorization"):
        bits.append(str(profile.person["work_authorization"]).rstrip(".") + ".")
    return " ".join(bits)


def render_html(*, profile: Profile, summary: str, roles: list[Role], projects: list[Bullet],
                skills: list[tuple[str, list[str]]], education: list[str], title: str) -> str:
    e = escape
    contact = [str(profile.person.get("location") or ""), profile.email] + list(profile.links.values())
    parts = [
        "<!doctype html>", '<html lang="en"><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">',
        f"<title>{e(title)}</title><style>{CSS}</style></head><body><main>",
        f"<h1>{e(profile.name)}</h1>",
        f'<p class="contact">{" · ".join(e(c) for c in contact if c)}</p>',
    ]
    if summary:
        parts += ["<h2>Summary</h2>", f"<p>{e(summary)}</p>"]
    if roles:
        parts.append("<h2>Experience</h2>")
        for r in roles:
            head = ", ".join(e(x) for x in (r.role, r.org) if x)
            period = format_period(r.period)
            parts.append(f"<h3>{head}" + (f' <span class="period">({e(period)})</span>' if period else "") + "</h3>")
            parts.append("<ul>" + "".join(f'<li data-fact="{e(b.fact_id)}">{e(b.text)}</li>' for b in r.bullets)
                         + "</ul>")
    if projects:
        parts.append("<h2>Projects</h2><ul>" + "".join(f'<li data-fact="{e(b.fact_id)}">{e(b.text)}</li>'
                                                      for b in projects) + "</ul>")
    if skills:
        parts.append("<h2>Skills</h2>")
        parts += [f"<p><strong>{e(cat)}:</strong> {e(', '.join(values))}</p>" for cat, values in skills]
    if education:
        parts.append("<h2>Education</h2>")
        parts += [f"<p>{e(x)}</p>" for x in education]
    parts.append("</main></body></html>")
    return "\n".join(parts)
