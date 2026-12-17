"""Place-name vocabulary for location strings.

Used by the eligibility rules (screen) and by the HN header parser ("is this `|` segment a location?").
Patterns come from real board data (Dec 2026), including the traps found there:
"Indianapolis, IN" and "Indiana" are US, "Georgia, USA" is the US state, "CA-Toronto" is Canada while ", CA" is
California, and the pronoun "us" must not read as the country (so "US" is matched case-sensitively).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_INDIA = (r"india|bharat|bengaluru|bangalore|hyderabad|secunderabad|mumbai|bombay|pune|delhi|new delhi|ncr|"
          r"delhi[\s-]ncr|gurugram|gurgaon|noida|greater noida|chennai|madras|kolkata|calcutta|ahmedabad|jaipur|"
          r"kochi|cochin|coimbatore|indore|chandigarh|thiruvananthapuram|trivandrum|mysore|mysuru|vadodara|nagpur|"
          r"bhubaneswar|goa|lucknow|visakhapatnam|vizag|surat|mohali|karnataka|maharashtra|telangana|haryana|"
          r"tamil nadu|uttar pradesh|kerala|gujarat|rajasthan|west bengal|andhra pradesh|odisha")
RE_INDIA = re.compile(r"\b(" + _INDIA + r")\b", re.I)
# India's time zone. "IST" is case-sensitive so words like "list" or "assist" can't match.
RE_IST = re.compile(r"\bIST\b|\b(?i:utc|gmt)\s*\+\s*0?5(:30|\.5)\b|(?i:asia/kolkata|india standard time)")

RE_APAC = re.compile(r"\b(apac|apj|asia[\s-]*pacific|asia|south[\s-]?east asia|south asia)\b", re.I)
RE_GLOBAL = re.compile(r"\b(anywhere|worldwide|world[\s-]wide|global(ly)?|international(ly)?|"
                       r"any (country|location|time\s?zone)|all (countries|locations|time\s?zones)|"
                       r"location[\s-]independent|work from anywhere|wfa)\b", re.I)

_US_STATES = (r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|"
              r"idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|"
              r"minnesota|mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|"
              r"new york|north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|"
              r"south carolina|south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|"
              r"wisconsin|wyoming|district of columbia")
_US_CITIES = (r"san francisco|south san francisco|sf|bay area|silicon valley|new york city|new york|nyc|seattle|austin|"
              r"boston|chicago|denver|los angeles|palo alto|mountain view|menlo park|sunnyvale|san jose|san mateo|"
              r"redwood city|bellevue|kirkland|redmond|atlanta|miami|philadelphia|pittsburgh|raleigh|durham|dallas|"
              r"houston|phoenix|salt lake city|lehi|portland|san diego|arlington|reston|mclean|ann arbor|detroit|"
              r"columbus|cincinnati|cleveland|minneapolis|st\.? louis|kansas city|nashville|charlotte|orlando|"
              r"tampa|boulder|irvine|costa mesa|santa monica|oakland|berkeley|emeryville|cupertino|santa clara|"
              r"fremont|sacramento|las vegas|baltimore|newark|hoboken|jersey city|princeton|stamford|new haven|"
              r"providence|madison|milwaukee|indianapolis|louisville|richmond|honolulu|el segundo|hawthorne|"
              r"long beach|pasadena|burbank|playa vista|culver city|somerville|brooklyn|manhattan|scottsdale|"
              r"west lafayette|herndon|chantilly")
_US_ABBR = (r"AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|"
            r"ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC")
RE_US = re.compile(
    r"\b(?i:" + _US_STATES + r"|" + _US_CITIES + r"|united states( of america)?|usa|u\.s\.a\.?|washington,? d\.?c\.?"
    r"|us[\s-]remote|remote[\s-]us|us[\s-]based|us only|west coast|east coast|(?<!asia )(?<!asia-)pacific time|"
    r"eastern time|central time|mountain time)\b"
    r"|\bU\.S\.(?=\W|$)|\bUS\b|\bUSA\b|,\s*(?:" + _US_ABBR + r")\b(?!-)")
RE_CANADA = re.compile(r"\b(?i:canada|canadian|toronto|vancouver|montreal|montréal|ottawa|calgary|edmonton|waterloo|"
                       r"kitchener|ontario|quebec|québec|british columbia|alberta|manitoba|nova scotia)\b"
                       r"|\bCAN\b|\bCA-(?=[A-Z])|,\s*(?:ON|BC|QC|AB|MB|NS)\b")
RE_AMERICAS = re.compile(r"\b(north america|americas|amer|n\.? america)\b", re.I)
RE_LATAM = re.compile(r"\b(latam|latin america|south america|central america|brazil|brasil|mexico|méxico|argentina|"
                      r"colombia|chile|peru|uruguay|costa rica|guatemala|ecuador|bolivia|paraguay|venezuela|"
                      r"são paulo|sao paulo|mexico city|buenos aires|bogotá|bogota|santiago|lima|medellín|medellin|"
                      r"montevideo)\b", re.I)
RE_EUROPE = re.compile(
    r"\b(?i:europe|european union|european|eea|emea|united kingdom|great britain|england|scotland|wales|"
    r"northern ireland|ireland|germany|deutschland|france|spain|portugal|italy|netherlands|the netherlands|belgium|"
    r"luxembourg|switzerland|austria|poland|czech republic|czechia|romania|bulgaria|greece|croatia|serbia|hungary|"
    r"slovakia|slovenia|estonia|latvia|lithuania|finland|sweden|norway|denmark|iceland|ukraine|cyprus|malta|"
    r"london|dublin|paris|berlin|munich|münchen|hamburg|frankfurt|cologne|amsterdam|rotterdam|utrecht|zurich|"
    r"zürich|geneva|basel|stockholm|gothenburg|copenhagen|oslo|helsinki|madrid|barcelona|valencia|lisbon|porto|"
    r"milan|rome|turin|warsaw|krakow|kraków|wroclaw|prague|vienna|brussels|antwerp|budapest|bucharest|sofia|"
    r"athens|edinburgh|glasgow|manchester|bristol|oxford|belfast|tallinn|riga|vilnius|kyiv|kiev|cet|cest|"
    r"central european|belgrade|novi sad|marseille|lyon|toulouse|bordeaux|nantes|lille|lausanne|bern|"
    r"düsseldorf|dusseldorf|stuttgart|leipzig|dresden|nuremberg|nürnberg|eindhoven|the hague|ghent|gdansk|"
    r"gdańsk|poznan|poznań|lodz|łódź|cluj|cluj-napoca|zagreb|ljubljana|bratislava|cork|galway|leeds)\b"
    r"|\bEU\b|\bUK\b|\bU\.K\.")
RE_OTHER = re.compile(r"\b(singapore|japan|tokyo|osaka|australia|sydney|melbourne|brisbane|perth|new zealand|"
                      r"auckland|wellington|south korea|korea|seoul|china|beijing|shanghai|shenzhen|hangzhou|"
                      r"hong kong|taiwan|taipei|indonesia|jakarta|philippines|manila|vietnam|ho chi minh|hanoi|"
                      r"thailand|bangkok|malaysia|kuala lumpur|israel|tel aviv|jerusalem|haifa|uae|"
                      r"united arab emirates|dubai|abu dhabi|saudi arabia|riyadh|qatar|doha|bahrain|turkey|"
                      r"türkiye|istanbul|egypt|cairo|south africa|cape town|johannesburg|nigeria|lagos|kenya|"
                      r"nairobi|ghana|morocco|pakistan|karachi|lahore|islamabad|bangladesh|dhaka|sri lanka|"
                      r"colombo|nepal|kathmandu|kuwait|kuwait city|oman|muscat|jordan|amman|lebanon|beirut|iraq|"
                      r"rwanda|kigali|ethiopia|addis ababa|tanzania|dar es salaam|uganda|kampala|senegal|dakar|"
                      r"tunisia|tunis|algeria|algiers)\b", re.I)

RE_REMOTE = re.compile(r"\b(remote(ly)?|remote[\s-](first|friendly|ok)|work from home|wfh|distributed|"
                       r"telecommut\w*|home[\s-]based|anywhere|location[\s-]independent)\b", re.I)
RE_ONSITE = re.compile(r"\b(on-?site|onsite|in[\s-]office|in[\s-]person|hybrid|office[\s-]based|"
                       r"oniste)\b", re.I)
# "anywhere in the US", "worldwide except the EU" ...: the global word is really a restriction.
RE_RESTRICTED_ANYWHERE = re.compile(
    r"\b(anywhere|worldwide|global(ly)?)\s+(in|within|across|inside)\s+(the\s+)?"
    r"(?=(us\b|u\.s\.|usa|united states|north america|americas|canada|europe|eu\b|emea|uk\b|united kingdom|latam|"
    r"latin america|germany|france|spain|brazil|mexico))", re.I)

# "REMOTE (3h overlap with CET)", "3+ hours of overlap with US Eastern time", "overlap with EST": hours, not
# a place of residence, so the time-zone words inside it must not read as a region (Dec 2026 board data).
RE_TZ_OVERLAP = re.compile(
    r"\b\d{1,2}(?:\.\d)?\s*\+?\s*(?:h|hrs?|hours?)\b[^|;()\n]{0,40}?\boverlap(?:ping)?\b"
    r"(?:\s+(?:with|into)\b[^|;()\n]{0,30})?"
    r"|\boverlap(?:ping)?\s+(?:with|into)\s+[^|;()\n]{1,40}", re.I)

# Restricted regions, in the order reasons list them.
REGION_LABELS = {"us": "US", "canada": "Canada", "americas": "the Americas", "latam": "Latin America",
                 "europe": "Europe/UK", "other": "another country"}
_RESTRICTED = (("us", RE_US), ("canada", RE_CANADA), ("americas", RE_AMERICAS), ("latam", RE_LATAM),
               ("europe", RE_EUROPE), ("other", RE_OTHER))

_PART_SPLIT = re.compile(r"\s*(?:\||;|\n|\s/\s|\bor\b)\s*", re.I)


@dataclass
class LocationScan:
    """What a location string says: which regions it names, whether it mentions remote/on-site work."""
    text: str
    india: list[str] = field(default_factory=list)
    apac: list[str] = field(default_factory=list)
    global_: list[str] = field(default_factory=list)
    restricted: dict[str, list[str]] = field(default_factory=dict)   # region -> matched names, in first-seen order
    remote: bool = False
    onsite: bool = False
    bare_remote: bool = False      # a part that just says "Remote" with no region
    overlap: list[str] = field(default_factory=list)   # time-zone overlap requirements ("3h overlap with CET")

    @property
    def has_region(self) -> bool:
        return bool(self.india or self.apac or self.global_ or self.restricted)

    def first_restricted(self) -> str | None:
        """Region named first in the text (used to label mixed lists such as "Remote - US; Remote - UK")."""
        best: tuple[int, str] | None = None
        for region, names in self.restricted.items():
            pos = self.text.lower().find(names[0].lower())
            pos = pos if pos >= 0 else 10**6
            if best is None or pos < best[0]:
                best = (pos, region)
        return best[1] if best else None


def _found(rx: re.Pattern[str], text: str) -> list[str]:
    return list(dict.fromkeys(m.group(0).strip(" ,-") for m in rx.finditer(text)))


def _drop_lone_state_codes(scan: LocationScan) -> None:
    """', IL' / ', DE' are US state codes only when nothing else names a country ('Tel Aviv, IL', 'Berlin, DE')."""
    us = scan.restricted.get("us")
    others = scan.india or scan.apac or scan.global_ or any(r != "us" for r in scan.restricted)
    if us and others and all(len(n) == 2 and n.isupper() and n != "US" for n in us):
        del scan.restricted["us"]


def scan_location(text: str | None) -> LocationScan:
    """Scan a location string ("Bengaluru, India | Remote", "Remote - US", "HYBRID (Berlin) or REMOTE (CET)")."""
    loc = re.sub(r"[–—]", "-", text or "").strip()
    overlap = [m.group(0).strip(" ,") for m in RE_TZ_OVERLAP.finditer(loc)]
    places = RE_TZ_OVERLAP.sub(" ", loc) if overlap else loc       # overlap windows name hours, not places
    scan = LocationScan(loc, india=_found(RE_INDIA, places) + _found(RE_IST, places),
                        apac=_found(RE_APAC, places), overlap=overlap)
    unrestricted = RE_RESTRICTED_ANYWHERE.sub(" ", places)
    scan.global_ = _found(RE_GLOBAL, unrestricted)
    for region, rx in _RESTRICTED:
        names = _found(rx, places)
        if names:
            scan.restricted[region] = names
    _drop_lone_state_codes(scan)
    scan.remote = bool(RE_REMOTE.search(loc))
    scan.onsite = bool(RE_ONSITE.search(loc))
    scan.bare_remote = any(RE_REMOTE.search(p) and not region_in_part(p) for p in _PART_SPLIT.split(places) if p)
    return scan


def region_in_part(part: str) -> bool:
    """True when a fragment names any place or region."""
    return bool(RE_INDIA.search(part) or RE_IST.search(part) or RE_APAC.search(part)
                or RE_GLOBAL.search(RE_RESTRICTED_ANYWHERE.sub(" ", part))
                or any(rx.search(part) for _, rx in _RESTRICTED))


def looks_like_location(part: str) -> bool:
    """HN header segments: is this `|` part a location / work-mode statement rather than a role or a salary?"""
    return bool(region_in_part(part) or RE_REMOTE.search(part) or RE_ONSITE.search(part)
                or re.search(r"\b(utc|gmt|time\s?zones?|relocat\w*)\b", part, re.I))
