"""Year, recorder and organization of each investigation package, from candidates found by field label.

Model-free first pass for segmenter.py --mode rule. Every date-like string on a package's pages becomes a candidate,
classified by the text before it (its field label, or the label on the line above when the value sits alone):

  record     "Recorded by ... Date", "Date:", "Form completed", "Date of visit"   the investigation's own date
  drawn      "Drawn by ... Date"                                                  map drawn during the work
  photo      "Date of photograph"
  prose      "surveyed in", "in the fall of 1985", "field work took place"
  previous   "originally recorded in 1976", "Previous investigations"             an EARLIER investigation's date
  reference  references, report titles, "et al. 1986", report numbers            a report's year (>= fieldwork)
  excluded   quad map editions, coordinates/datum, period ranges (1890-1945), phone/zip, accession numbers

Two years are kept. form_date_year is the form's own date: record-field dates on the package's form pages.
fieldwork_year weighs all the evidence (record/drawn/photo/prose candidates); a package with no dated evidence of
its own takes a "previous" mention from another package (fieldwork_source "later_form": inferred, not stated).
The package's year is the form date where there is one (year_basis "form_date"), else the fieldwork year
(year_basis "fieldwork"); a form can be completed a year or more after its fieldwork. Packages left ambiguous are flagged for the Clef vote
(segmenter_clef/investigation_metadata_clef.py), which chooses among these same candidates.

Recorder and organization come from "Recorded by", "Form completed by", "Company/Organization", "Contractor/
Organization" and "Affiliation" (not "Cultural affiliation") fields; organizations are normalised with ORG_ALIASES.
"""
from __future__ import annotations

import collections
import re
from datetime import date

THIS_YEAR = date.today().year
MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
DATE_RX = re.compile(
    r"(?P<mdy>\b\d{1,2}\s*[/\-.]\s*\d{1,2}\s*[/\-.]\s*(?P<y1>\d{4}|\d{2})\b)"
    r"|(?P<my>\b\d{1,2}\s*/\s*(?P<y2>\d{2}|\d{4})\b)"
    r"|(?P<dmy>\b\d{1,2}\s+" + MONTHS + r"\s*,?\s*(?P<y3>\d{4})\b)"
    r"|(?P<mdy2>\b" + MONTHS + r"\s+(?:\d{1,2}(?:st|nd|rd|th)?\s*,?\s*)?(?P<y4>\d{4})\b)"
    r"|(?P<year>\b(?P<y5>19[3-9]\d|20[0-4]\d)\b)", re.I)

EXCLUDE = re.compile(
    r"quad|quadrangle|series|usgs|topo|7\.5|photorevis|edition|map\s+created|nad\s*\d*|datum|utm|easting|northing|"
    r"co+rdinates?\s+approximated|aerial|zip|phone|fax|\(\d{3}\)|institutional\s*#|accession|project\s*(no|number|#)|"
    r"cultural\s+affiliation|\(?rev(\.|ised)|photo\s*-?\s*insp|industrial|modern|wwii|ww\s*ii|antebellum|civil\s+war|post-?bellum|reconstruction|"
    r"historic\s+\(|period|\bca\.|circa|census|patent|homestead|deed|plat|land\s+grant|born|aerial\s+date|"
    r"date\s+of\s+aerial|imagery|google|lidar", re.I)
KINDS = [   # first match wins, on the label context before a date
    ("previous", re.compile(r"previous(ly)?\s+(investigation|record|survey|visit|work)|originally\s+\w+|"
                            r"first\s+recorded|initially\s+recorded|previously|prior\s+(investigation|survey|visit)|"
                            r"relocated", re.I)),
    ("reference", re.compile(r"references?|report\s+(title|no|number|#)|et\s+al|annual\s+report|survey\s+report|"
                             r"report\s+of\s+investigations|interim\s+report|draft\s+report|bibliograph|\breport\b", re.I)),
    ("photo", re.compile(r"photo(graph)?", re.I)),
    ("drawn", re.compile(r"drawn|drafted|map\s+date|sketch", re.I)),
    ("record", re.compile(r"recorded\s+by|recorder|form\s+completed|completed\s+by|prepared\s+by|"
                          r"date\s+(of\s+)?(visit|record\w*|survey|field\s*work|investigation|inspection|update)|"
                          r"(visit|survey|record\w*|update)\s+date|\bdate\b", re.I)),
    ("prose", re.compile(r"(record|survey|test|excavat|visit|investigat|identif|locat|found|discover|revisit|"
                         r"inspect|monitor)\w*\s+(\w+\s+){0,4}(in|on|during)\b|in\s+the\s+(spring|summer|fall|autumn|"
                         r"winter)\s+of|field\s*work|fieldwork|field\s+season", re.I)),
]
WEIGHT = {"record": 5.0, "drawn": 3.0, "photo": 3.0, "prose": 3.0, "unlabelled": 0.5}

RECORDER = re.compile(r"(recorded\s+by|recorder|form\s+completed\s+by|completed\s+by|prepared\s+by|investigators?)"
                      r"\s*[:.;]?\s*(?P<v>.*)", re.I)
ORG_FIELD = re.compile(r"((company|contractor)\s*/\s*organi[sz]ation(\s+name)?(\s+and)?(\s+contact\s+info)?|"
                       r"(?<!cultural\s)(?<!cultural\s\s)\baffiliation|\borgani[sz]ation(\s+name)?|\bagency)"
                       r"\s*[:.;]?\s*(?P<v>.*)", re.I)
STOP_VALUE = re.compile(r"\bdate\b|\bcompany\b|\baffiliation\b|\bphone\b|\baddress\b|\be-?mail\b|\btitle\b|"
                        r"\bcontact\b|\s{3,}|\||@|\(\d{3}\)", re.I)
ORG_WORDS = re.compile(r"associates|consult|\binc\b|inc\.|\bllc\b|university|college|survey|forest\s+service|"
                       r"national\s+forest|sciaa|\busl\b|division|department|corps|museum|company|group|"
                       r"institute|archaeolog\w*\s+(services|research)|environmental|engineers", re.I)
# (canonical name, pattern). Built from the strings the fields above return across the KNF corpus, 2026-12-12.
ORG_ALIASES = [
    ("PanAmerican Consultants", r"pan\s*-?\s*american|\bpci\b"),
    ("Cultural Resource Analysts", r"cultural\s+resource\s+analysts|\bcra\b"),
    ("Heartfield Price and Greene", r"heartfield"),
    ("Archaeological Assessments", r"archaeological\s+assess?ments"),
    ("engineering-environmental Management (e2M)", r"engineering-?\s*environmental|\be2m\b"),
    ("Prentice Thomas and Associates", r"prentice\s+thomas|\bpta\b"),
    ("New South Associates", r"new\s+south"),
    ("Earth Search", r"earth\s*search"),
    ("Coastal Environments", r"coastal\s+environments"),
    ("R. Christopher Goodwin & Associates", r"goodwin"),
    ("Gulf South Research", r"gulf\s+south"),
    ("TRC", r"\btrc\b"),
    ("Brockington and Associates", r"brockington"),
    ("Southern Research", r"southern\s+research"),
    ("Hunter Research", r"hunter\s+research"),
    ("SCIAA (University of South Carolina)", r"sciaa|south\s+carolina|s\.\s*c\.\s+institute"),
    ("USL Fort Polk Archaeological Survey", r"u\.?\s*s\.?\s*l\.?\b.*(fort|ft)\.?\s*polk|southwestern\s+louisiana|"
                                             r"univ\w*\s+of\s+southwestern"),
    ("Fort Polk (U.S. Army)", r"(fort|ft)\.?\s*polk|u\.?\s*s\.?\s*army|department\s+of\s+the\s+army"),
    ("Northwestern State University", r"northwestern\s+state|\bnsu\b"),
    ("Louisiana State University", r"louisiana\s+state\s+univ|\blsu\b"),
    ("Louisiana Division of Archaeology", r"division\s+of\s+archaeology"),
    ("Kisatchie National Forest (USDA Forest Service)", r"kisatchie|forest\s+service|usda|\busfs\b|national\s+forest|"
                                                         r"forest\s+archa?eolog|district\s+archa?eolog|\bknf\b"),
]
_ALIAS_RX = [(name, re.compile(rx, re.I)) for name, rx in ORG_ALIASES]


def normalise_org(s: str) -> str | None:
    s = (s or "").strip(" .,:;_-/()")
    if not s:
        return None
    for name, rx in _ALIAS_RX:
        if rx.search(s):
            return name
    return s if ORG_WORDS.search(s) and len(s) <= 80 else None


def _year(m: re.Match) -> int | None:
    y = next(m.group(g) for g in ("y1", "y2", "y3", "y4", "y5") if m.group(g))
    y = int(y)
    if y < 100:
        y += 1900 if y > (THIS_YEAR % 100) else 2000
    return y if 1930 <= y <= THIS_YEAR else None


def _clean_value(v: str) -> str:
    v = re.sub(r"<[^>]+>|[_*#]+", " ", v)
    m = STOP_VALUE.search(v)
    if m:
        v = v[:m.start()]
    return re.sub(r"\s+", " ", v).strip(" .,:;-/")


def page_candidates(page: int, text: str, ptype: str) -> dict:
    """Dates, recorders and organizations on one page, each with its label kind and a snippet."""
    dates, people, orgs = [], [], []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        prev = lines[i - 1] if i else ""
        for m in DATE_RX.finditer(line):
            y = _year(m)
            if y is None:
                continue
            before = line[max(0, m.start() - 70):m.start()]
            if len(re.sub(r"[^a-z]", "", before.lower())) < 4:   # value alone on its line: the label is above
                before = prev[-70:] + " | " + before
            after = line[m.end():m.end() + 12]
            if EXCLUDE.search(before[-70:]) or re.match(r"\s*[-–]\s*(\d{4}|present|\s*$)", after) and m.group("year"):
                kind = "excluded"
            elif ptype == "table" and not re.search(r"date", before[-30:], re.I):
                kind = "reference"
            else:
                # "previous" may be a field label at the start of a long line ("Previous Investigations: ... in 1976")
                prev_rx = KINDS[0][1]
                kind = "previous" if prev_rx.search(line[:m.start()]) or prev_rx.search(before) else \
                    next((k for k, rx in KINDS if rx.search(before[-60:])), "unlabelled")
            dates.append({"year": y, "kind": kind, "page": page, "text": m.group(0).strip(),
                          "context": re.sub(r"\s+", " ", (before + m.group(0) + after))[-110:].strip()})
        r = RECORDER.search(line)
        if r and not re.search(r"cultural", line[:r.start()], re.I):
            v = _clean_value(r.group("v")) or (_clean_value(lines[i + 1]) if i + 1 < len(lines) and len(lines[i + 1]) < 80
                                               and not re.search(r":\s*$", lines[i + 1]) else "")
            org_in = re.search(r"\(([^)]{4,})\)", r.group("v"))
            if org_in and normalise_org(org_in.group(1)):
                orgs.append({"value": normalise_org(org_in.group(1)), "raw": org_in.group(1), "page": page, "field": "recorded by"})
                v = _clean_value(r.group("v")[:org_in.start()])
            if v and "," in v and normalise_org(v.split(",", 1)[1]) in {n for n, _ in ORG_ALIASES}:
                orgs.append({"value": normalise_org(v.split(",", 1)[1]), "raw": v, "page": page, "field": "recorded by"})
            if v:
                if normalise_org(v) and ORG_WORDS.search(v):
                    orgs.append({"value": normalise_org(v), "raw": v, "page": page, "field": "recorded by"})
                elif 3 <= len(v) <= 60 and re.search(r"[A-Za-z]{2}", v):
                    people.append({"value": v, "page": page, "field": r.group(1).lower(),
                                   "drawn": False})
        d = re.search(r"drawn\s+by\s*[:.]?\s*(?P<v>.*)", line, re.I)
        if d and _clean_value(d.group("v")):
            people.append({"value": _clean_value(d.group("v")), "page": page, "field": "drawn by", "drawn": True})
        o = ORG_FIELD.search(line)
        if o:
            v = _clean_value(o.group("v")) or (_clean_value(lines[i + 1]) if i + 1 < len(lines) else "")
            n = normalise_org(v)
            if n:
                orgs.append({"value": n, "raw": v, "page": page, "field": "organization"})
    return {"dates": dates, "people": people, "orgs": orgs}


FIELDWORK_WEIGHT = {**WEIGHT, "record": 0.0}   # fieldwork evidence proper: map-drawn, photograph, narrative dates


def _resolve_year(dates: list[dict], weight: dict | None = None) -> tuple[int | None, str, str, list]:
    """(year, source, confidence, ranked [(year, score)]) from a package's own candidates."""
    weight = weight or WEIGHT
    score, best_kind = collections.Counter(), {}
    for d in dates:
        w = weight.get(d["kind"], 0.0)
        if w:
            score[d["year"]] += w
            if w >= weight.get(best_kind.get(d["year"], ""), 0):
                best_kind[d["year"]] = d["kind"]
    ranked = score.most_common()
    if not ranked or ranked[0][1] < 3:
        return None, "none", "none", ranked
    top, s1 = ranked[0]
    s2 = ranked[1][1] if len(ranked) > 1 else 0
    src = {"record": "form", "drawn": "map", "photo": "photo", "prose": "narrative"}.get(best_kind[top], "form")
    if s1 >= 2 * s2:
        return top, src, "high" if best_kind[top] == "record" and s2 == 0 else "medium", ranked
    return top, src, "ambiguous", ranked


def _form_date(dates: list[dict], types: list[str]) -> tuple[int | None, str]:
    """(year, confidence) of the form's own date: record-field dates ("Recorded by ... Date", "Date:", "Form
    completed") on the package's form pages. "high" if all agree, "medium" if one year has at least twice the
    others' count, else "ambiguous" (the leading year, for the vote to settle)."""
    c = collections.Counter(d["year"] for d in dates
                            if d["kind"] == "record" and d["page"] < len(types) and types[d["page"]] == "form")
    if not c:
        return None, "none"
    (top, n1), n2 = c.most_common(1)[0], (c.most_common(2)[1][1] if len(c) > 1 else 0)
    return top, "high" if n2 == 0 else "medium" if n1 >= 2 * n2 else "ambiguous"


def _mode(values: list[str]) -> str | None:
    if not values:
        return None
    c = collections.Counter(v.lower() for v in values)
    top = c.most_common(1)[0][0]
    return next(v for v in values if v.lower() == top)


def investigation_metadata(packages: list[dict], text: dict[int, str], types: list[str]) -> list[dict]:
    """One dict per package: year (+ source, confidence), recorded_by, organization, candidates, needs_vote."""
    per = []
    for pkg in packages:
        c = {"dates": [], "people": [], "orgs": []}
        for p in pkg["pages"]:
            pc = page_candidates(p, text.get(p, ""), types[p])
            for k in c:
                c[k] += pc[k]
        per.append(c)
    out = []
    for i, (pkg, c) in enumerate(zip(packages, per)):
        # The fieldwork year rests on map-drawn, photograph and narrative dates; form dates count only when those
        # are silent, since a form is often completed months after the work.
        year, src, conf, ranked = _resolve_year(c["dates"], FIELDWORK_WEIGHT)
        if year is None:
            year, src, conf, ranked = _resolve_year(c["dates"])
        out.append({"year": year, "year_source": src, "year_confidence": conf, "year_ranked": ranked[:6]})
    # A package with no dated evidence of its own: an earlier investigation mentioned in another package.
    for i, m in enumerate(out):
        if m["year"] is not None:
            continue
        dup = packages[i].get("duplicate_of")
        if dup is not None and out[dup]["year"] is not None:
            m.update(year=out[dup]["year"], year_source="duplicate", year_confidence=out[dup]["year_confidence"])
            continue
        known = {o["year"] for o in out if o["year"] is not None}
        # PDFs stack packages in either order, so any other package may mention this one as an earlier investigation
        later = [d for j in range(len(packages)) if j != i for d in per[j]["dates"]
                 if d["kind"] == "previous" and (out[j]["year"] is None or d["year"] < out[j]["year"])
                 and all(abs(d["year"] - k) > 1 for k in known)]
        ys = collections.Counter(d["year"] for d in later)
        if ys:
            y, n = ys.most_common(1)[0]
            m.update(year=y, year_source="later_form", year_confidence="medium" if len(ys) == 1 else "ambiguous")
    for i, (m, c) in enumerate(zip(out, per)):
        if m["year"] is None:   # last resort: a report's year bounds the fieldwork from above
            refs = sorted({d["year"] for d in c["dates"] if d["kind"] == "reference"})
            if refs:
                m.update(year=refs[0], year_source="report", year_confidence="low")
        # The year of record is the form's own date; the fieldwork year (all evidence, inference across packages)
        # is kept beside it and used only when the form carries no clear date.
        m["fieldwork_year"], m["fieldwork_source"], m["fieldwork_confidence"] = m["year"], m["year_source"], m["year_confidence"]
        fd, fd_conf = _form_date(c["dates"], types)
        m["form_date_year"], m["form_date_confidence"] = fd, fd_conf
        if fd is not None:
            m.update(year=fd, year_source="form date", year_confidence=fd_conf, year_basis="form_date")
        else:
            m["year_basis"] = "fieldwork" if m["year"] is not None else "none"
        year_unclear = fd_conf == "ambiguous" or (fd is None and m["fieldwork_confidence"] in ("ambiguous", "low", "none"))
        rec = [p["value"] for p in c["people"] if not p["drawn"]] or [p["value"] for p in c["people"] if p["drawn"]]
        orgs = [o["value"] for o in c["orgs"]]
        m["recorded_by"] = _mode(rec)
        m["organization"] = _mode(orgs)
        m["needs_vote"] = [f for f, bad in (("year", year_unclear),
                                            ("recorded_by", len({r.lower() for r in rec}) > 1),
                                            ("organization", len(set(orgs)) > 1)) if bad]
        m["candidates"] = {"dates": [d for d in c["dates"] if d["kind"] != "excluded"],
                           "people": c["people"], "orgs": c["orgs"]}
        m["label"] = package_label(m["year"], packages[i].get("kind", "form"), packages[i]["pages"])
    return out


def package_label(year, kind: str, pages: list[int]) -> str:
    """Unique within a document, since packages never share pages: coders key results on (trinomial, label), and a
    PDF can hold two packages of one year and kind (copies, or a form and its update)."""
    pp = f"p {pages[0]}" if len(pages) == 1 else f"pp {pages[0]}-{pages[-1]}"
    return f"{year or 'undated'} {kind} {pp}"   # no commas or periods: the map is read as CSV in R


def person_key(name: str | None) -> str | None:
    """A loose key for one recorder across spellings: "Jane Q. Doe", "J. Doe" -> "j doe"."""
    if not name:
        return None
    name = re.split(r"[,(;&]|\band\b", name)[0]
    w = re.findall(r"[A-Za-z]+", name)
    w = [x for x in w if x.lower() not in {"jr", "sr", "rpa", "dr", "mr", "ms", "iii", "ii"}]
    if len(w) < 2:
        return None
    return f"{w[0][0].lower()} {w[-1].lower()}"


def fill_org_from_recorders(metas: list[dict], min_n: int = 2, min_share: float = 0.7) -> int:
    """Corpus-wide: a package with a recorder but no organization takes the organization that recorder's other
    packages name, if at least min_n of them do and min_share agree. Sets organization_source; returns the count."""
    by = collections.defaultdict(collections.Counter)
    for m in metas:
        k = person_key(m.get("recorded_by"))
        if k and m.get("organization"):
            by[k][m["organization"]] += 1
    n = 0
    for m in metas:
        if m.get("organization"):
            m.setdefault("organization_source", "form")
            continue
        k = person_key(m.get("recorded_by"))
        c = by.get(k)
        if c:
            org, cnt = c.most_common(1)[0]
            if cnt >= min_n and cnt / sum(c.values()) >= min_share:
                m["organization"], m["organization_source"] = org, "recorder_history"
                n += 1
                continue
        m["organization_source"] = "none"
    return n
