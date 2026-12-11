"""Bill identity across legislative sessions.

A bill number such as "HB 1" is reused in every session, so the tracker
identifies a bill by its state, its normalized number and the years of its
session. These helpers are shared by the OpenStates monitor, the status
refresh and auto-triage, so all three agree on when two rows are the same
bill and on the research ID a bill is encoded under.

Session labels come in several shapes, from both the legacy LegiScan import
and OpenStates:

    "2025-2026 Regular Session", "2026rs", "2026S1", "20252026", "2025_26"
    "103rd Legislature", "104th", "222", "57th-2nd-regular", "119th Congress"
    "891" (Texas: the 89th Legislature's first called session)
    "20261E", "2026_ss", "2026SS", "2025E1" (special sessions; see _SPECIAL_RE)

Year labels are read directly, and widened to the whole legislative term in
states where bills carry over between single-year labels (TERM_FROM_ONE_YEAR).
Ordinal labels are converted to years with ORDINAL_SESSIONS, which anchors
each state's numbered legislature to the years it sat. A label that yields no
years is compared as normalized text.

Special sessions number their bills from 1, so a special-session bill gets
its own research ID from the 2027 sessions on: "ky-hb1-2027s1" for the first
special session, beside "ky-hb1-2027" for the regular session (see
session_suffix).

src/lib/researchId.js mirrors the session-year and special-session rules for
the tracker UI, and its tests fail if the tables below change without it.
"""

import re

# Research IDs gained a session suffix with the 2027 sessions. Bills from
# sessions that started earlier keep their original "{state}-{bill}" IDs, so
# existing links and Supabase rows are unchanged.
SESSION_SUFFIX_FROM_YEAR = 2027

# Numbered legislatures, anchored to a known sitting: (ordinal, first year,
# years per legislature). The ordinal for any other sitting is counted from
# the anchor, so "104th Legislature" in Michigan reads as 2027-2028.
ORDINAL_SESSIONS = {
    "AK": (34, 2025, 2),
    "AZ": (57, 2025, 2),
    "DE": (153, 2025, 2),
    "IA": (91, 2025, 2),
    "IL": (104, 2025, 2),
    "MA": (194, 2025, 2),
    "ME": (132, 2025, 2),
    "MI": (103, 2025, 2),
    "MN": (94, 2025, 2),
    "ND": (69, 2025, 2),
    "NE": (109, 2025, 2),
    "NJ": (222, 2026, 2),
    "NV": (83, 2025, 2),
    "OH": (136, 2025, 2),
    "SC": (126, 2025, 2),
    "TN": (114, 2025, 2),
    "TX": (89, 2025, 2),
    "US": (119, 2025, 2),
}

# An ordinal is read as a legislature only within this many legislatures of
# its state's anchor (20 years for two-year legislatures). Anything further is
# another kind of number, such as a Texas called-session label.
MAX_ORDINAL_DISTANCE = 10

# States whose called (special) sessions OpenStates labels "{legislature}{n}":
# Texas "891" and "892" are the 89th Legislature's first and second called
# sessions. Each numbers its bills from 1, so it is a session of its own.
CALLED_SESSION_STATES = {"TX"}

# States whose labels name a single year although bills carry over for the
# whole two-year legislative term, mapped to the parity of the term's first
# year (0 = even). Virginia's term runs 2026-2027: OpenStates files a 2026 bill
# continued to the 2027 session under "2027", and it keeps its number.
TERM_FROM_ONE_YEAR = {"HI": 1, "NC": 1, "VA": 0, "WI": 1}

_YEAR = r"(?:19|20)\d{2}"
_YEAR_PAIR_RE = re.compile(rf"({_YEAR})\s*[-_–/]?\s*({_YEAR}|\d{{2}})(?!\d)")
_YEAR_RE = re.compile(rf"(?<!\d)({_YEAR})(?!\d)")
# A year, a special-session number and E (extraordinary) or S (special):
# Mississippi "20271E" and West Virginia "20271S".
_YEAR_SPECIAL_RE = re.compile(rf"(?<!\d)({_YEAR})(\d)[es]\b", re.IGNORECASE)
_ORDINAL_RE = re.compile(r"^\s*(\d{1,3})(?:st|nd|rd|th)?(?![0-9])", re.IGNORECASE)
_CALLED_SESSION_RE = re.compile(r"^\s*(\d{2,3})(\d)\s*$")
# "57th-2nd-regular": the second regular session of the 57th legislature.
_REGULAR_INDEX_RE = re.compile(r"-(\d)(?:st|nd|rd|th)-regular", re.IGNORECASE)
# Special sessions number their bills separately from the regular session.
# Besides labels that say so ("2027 First Special Session", "58th-1st-special",
# "2027Special37", Texas "1st Called Session"), OpenStates identifies them as
# "2027S1" (most states), "115S1" (Tennessee, Nebraska, Ohio), "2027s"
# (New Mexico, South Dakota), "2027SS" (Kentucky), "2027_ss" (Georgia),
# "2027ss1" (Indiana, Vermont), "2027SS1" (Oklahoma), "2027E1" (North Carolina),
# "20271E" (Mississippi), "20271S" (West Virginia) and "2027spcl" (Idaho).
# Florida ("2027A") and Colorado ("2027B") are not listed: their special-session
# bill numbers carry the session letter ("HB 1A", "HB27B-1001"), so they never
# reuse a regular-session number.
_SPECIAL_RE = re.compile(
    r"special|extraordinary|called|spcl"
    r"|(?<![a-z])s\d\b|\d{4}s\d|\bss\d"
    r"|\d{4}_?ss\d*\b|\d{4}s\b|\d{4}e\d|" + _YEAR_SPECIAL_RE.pattern,
    re.IGNORECASE,
)
# The rule before this widening, still used to compare two sessions before
# 2027. A research ID before 2027 carries no session, so a special-session bill
# admitted as new would take the regular bill's ID ("ky-hb1") and open its
# analysis. Labels only the wider rule finds ("2026SS", "2026_ss", "20261E")
# and specials told apart only by their marker ("2026S1" vs "2026S2") therefore
# keep comparing as they did: as the same session, so the bill drops as a
# duplicate.
_LEGACY_SPECIAL_RE = re.compile(
    r"special|extraordinary|(?<![a-z])s\d\b|\d{4}s\d|\bss\d", re.IGNORECASE
)
_ORDINAL_WORDS = (
    "first",
    "second",
    "third",
    "fourth",
    "fifth",
    "sixth",
    "seventh",
    "eighth",
    "ninth",
    "tenth",
)
_SPECIAL_WORD = r"(?:special|extraordinary|called)"
# Where a special-session label gives its number, tried in order.
_SPECIAL_NUMBER_RES = (
    _YEAR_SPECIAL_RE,  # "20271E": the number is the second group
    # "2027 First Special Session"
    re.compile(rf"\b({'|'.join(_ORDINAL_WORDS)})\W+{_SPECIAL_WORD}", re.IGNORECASE),
    # "2027 1st Special Session", "58th-1st-special", "90th Legislature 1st Called"
    re.compile(rf"(?<!\d)(\d{{1,2}})(?:st|nd|rd|th)\W+{_SPECIAL_WORD}", re.IGNORECASE),
    # "Special Session 1", "Special Session #1", "2027Special37"
    re.compile(
        rf"{_SPECIAL_WORD}(?:\s*session)?\s*#?\s*(\d{{1,2}})(?!\d)", re.IGNORECASE
    ),
    # "2027S1", "115S1", "2027ss1", "2027SS1"
    re.compile(r"(?<![a-z])ss?(\d{1,2})(?!\d)", re.IGNORECASE),
    # "2027E1"
    re.compile(r"\d{4}e(\d{1,2})(?!\d)", re.IGNORECASE),
)


def normalize_bill_number(value):
    """Normalize bill numbers across spacing, dots and leading zeros.

    "A 5661", "A05661" and "a.5661" all become "A5661".
    """
    if not value:
        return None
    value = re.sub(r"\s+", "", value).replace(".", "").upper()
    return re.sub(r"([A-Z]+)0+(\d)", r"\1\2", value)


def session_years(session_name, state=None):
    """Return the set of calendar years a session label covers.

    Returns an empty frozenset when the label carries no year and the state
    has no ordinal anchor.
    """
    label = (session_name or "").strip()
    if not label:
        return frozenset()

    years = set()
    for first, second in _YEAR_PAIR_RE.findall(label):
        start = int(first)
        end = int(second) if len(second) == 4 else (start // 100) * 100 + int(second)
        if start <= end <= start + 4:
            years.update(range(start, end + 1))
    years.update(int(y) for y in _YEAR_RE.findall(label))
    years.update(int(y) for y, _ in _YEAR_SPECIAL_RE.findall(label))
    parity = TERM_FROM_ONE_YEAR.get((state or "").upper())
    # Bills carry over between the term's regular sessions, never into a
    # special session, so Virginia's "2027S1" covers 2027 alone.
    if len(years) == 1 and parity is not None and not _SPECIAL_RE.search(label):
        (year,) = years
        first_year = year if year % 2 == parity else year - 1
        years = {first_year, first_year + 1}
    if years:
        return frozenset(years)

    anchor = ORDINAL_SESSIONS.get((state or "").upper())
    if not anchor:
        return frozenset()
    anchor_ordinal, anchor_year, span = anchor
    called = _called_session(label, state)
    if called:
        # A called session sits within its legislature's years.
        ordinal = called[0]
    else:
        match = _ORDINAL_RE.match(label)
        if not match or not _near_anchor(int(match.group(1)), state):
            return frozenset()
        ordinal = int(match.group(1))
    first_year = anchor_year + (ordinal - anchor_ordinal) * span
    regular = None if called else _REGULAR_INDEX_RE.search(label)
    if regular and 1 <= int(regular.group(1)) <= span:
        return frozenset({first_year + int(regular.group(1)) - 1})
    return frozenset(range(first_year, first_year + span))


def _near_anchor(ordinal, state):
    anchor = ORDINAL_SESSIONS.get((state or "").upper())
    return bool(anchor) and abs(ordinal - anchor[0]) <= MAX_ORDINAL_DISTANCE


def _called_session(session_name, state):
    """(legislature, n) for a called-session label such as Texas "891", the
    89th Legislature's first called session, or None for any other label.

    "891" is read this way only because 891 is not a plausible legislature
    and 89 is; a label that is itself a plausible ordinal stays an ordinal.
    """
    if (state or "").upper() not in CALLED_SESSION_STATES:
        return None
    match = _CALLED_SESSION_RE.match(session_name or "")
    if not match:
        return None
    legislature, number = int(match.group(1)), int(match.group(2))
    whole = int(match.group(1) + match.group(2))
    if (
        number == 0
        or _near_anchor(whole, state)
        or not _near_anchor(legislature, state)
    ):
        return None
    return legislature, number


def special_session(session_name, state=None):
    """Special-session marker for a session label, or None for a regular one.

    "s{n}" for the label's special session n ("2027S1", Texas "901" and
    "2027 First Special Session" are all "s1"), and "s" for a special session
    whose label gives no number ("2027SS", "2027 Special Session"). The plain
    "s" cannot collide with a numbered session's marker, while defaulting such
    a label to "s1" could merge it with a session labeled "S1".
    """
    called = _called_session(session_name, state)
    if called:
        return f"s{called[1]}"
    label = session_name or ""
    if not _SPECIAL_RE.search(label):
        return None
    for pattern in _SPECIAL_NUMBER_RES:
        match = pattern.search(label)
        if match:
            number = match.group(match.lastindex)
            if not number.isdigit():
                number = str(_ORDINAL_WORDS.index(number.lower()) + 1)
            return f"s{int(number)}"
    return "s"


def _session_text(session_name):
    return re.sub(r"[^a-z0-9]", "", (session_name or "").lower())


def same_session(state, session_a, session_b):
    """Whether two session labels for one state can be the same session.

    Labels with years match when their years overlap. When either label has
    no years, the labels must match as normalized text. A special session
    never matches a regular one or a special session with another marker
    ("2027S1" vs "2027S2", or vs the unnumbered "2027 Special Session"), and
    a Texas called session ("891") matches only the same called session.
    Two labels from before 2027 compare with the earlier, narrower rule
    (_LEGACY_SPECIAL_RE), since their bills' research IDs carry no session.
    Unknown or empty labels never match, so an uncertain comparison admits a
    possible duplicate rather than hiding a new bill.
    """
    called_a = _called_session(session_a, state)
    called_b = _called_session(session_b, state)
    if called_a or called_b:
        return called_a == called_b
    if _before_suffix(session_a, state) and _before_suffix(session_b, state):
        if bool(_LEGACY_SPECIAL_RE.search(session_a or "")) != bool(
            _LEGACY_SPECIAL_RE.search(session_b or "")
        ):
            return False
    elif special_session(session_a, state) != special_session(session_b, state):
        return False
    years_a = session_years(session_a, state)
    years_b = session_years(session_b, state)
    if years_a and years_b:
        return bool(years_a & years_b)
    text_a, text_b = _session_text(session_a), _session_text(session_b)
    return bool(text_a) and text_a == text_b


def session_start_year(session_name, state=None):
    """First year of a session, or None when the label carries no year."""
    years = session_years(session_name, state)
    return min(years) if years else None


def session_end_year(session_name, state=None):
    """Last year of a session, or None when the label carries no year.
    Virginia's "2027" session and New Jersey's 2026-2027 session both end in
    2027, though they started in 2026."""
    years = session_years(session_name, state)
    return max(years) if years else None


def _before_suffix(session_name, state=None):
    """Whether a session starts before research IDs carry the session."""
    start = session_start_year(session_name, state)
    return start is not None and start < SESSION_SUFFIX_FROM_YEAR


def session_suffix(session_name, state=None):
    """Session part of a research ID, or None before the 2027 sessions.

    The session's first year, plus the special-session marker for a special
    session: "2027" for the 2027 regular session, "2027s1" for its first
    special session (or Texas "901"), "2027s" for a special session whose
    label gives no number.
    """
    start = session_start_year(session_name, state)
    if start is None or start < SESSION_SUFFIX_FROM_YEAR:
        return None
    return f"{start}{special_session(session_name, state) or ''}"


def research_id(state, bill_number, session_name=None):
    """Research ID a bill is encoded under.

    "{state}-{bill}" for sessions that started before 2027, and
    "{state}-{bill}-{session_suffix}" from the 2027 sessions on, e.g.
    "ky-hb1" for 2026, "ky-hb1-2027" for the 2027 regular session and
    "ky-hb1-2027s1" for the 2027 first special session. A bill carried over
    within its term keeps its ID: Virginia's 2026-2027 bills stay "va-hb979".
    """
    base = f"{state.lower()}-{(bill_number or '').lower().replace(' ', '')}"
    suffix = session_suffix(session_name, state)
    return f"{base}-{suffix}" if suffix else base


def research_id_key(rid):
    """A research ID with leading zeros dropped from the bill number, so
    "ct-sb00078" and "ct-sb78" (or "ut-sb0060" and "ut-sb60") compare equal.
    Processed bills keep the source's padding (LegiScan's "SB00078"), while
    research IDs were written by hand without it."""
    return re.sub(r"(?<=-[a-z])([a-z]*)0+(?=\d)", r"\1", (rid or "").lower())


def is_encoded(bill, encoded_bill_ids, encoded_research_ids):
    """Whether a processed bill already has a research entry.

    A research row that names the bill's ID matches exactly; otherwise the
    bill's session-aware research ID must exist, compared without leading
    zeros in the bill number.
    """
    if bill.get("bill_id") in encoded_bill_ids:
        return True
    rid = research_id(bill["state"], bill["bill_number"], bill.get("session_name"))
    if rid in encoded_research_ids:
        return True
    key = research_id_key(rid)
    return any(research_id_key(r) == key for r in encoded_research_ids)


class ProcessedBills:
    """Index of processed bills for session-aware deduplication."""

    def __init__(self, rows=()):
        self.bill_ids = set()
        self.sessions = {}
        for row in rows:
            self.add(row)

    def add(self, row):
        if row.get("bill_id") is not None:
            self.bill_ids.add(row["bill_id"])
        number = normalize_bill_number(row.get("bill_number"))
        if row.get("state") and number:
            key = (row["state"], number)
            self.sessions.setdefault(key, []).append(row.get("session_name") or "")

    def __len__(self):
        return sum(len(v) for v in self.sessions.values())

    def contains(self, bill):
        """Whether this bill, from this session, is already processed."""
        if bill.get("bill_id") in self.bill_ids:
            return True
        number = normalize_bill_number(bill.get("bill_number"))
        known = self.sessions.get((bill.get("state"), number), [])
        return any(
            same_session(bill["state"], session, bill.get("session_name"))
            for session in known
        )
