/**
 * Bill identity for the tracker UI: research IDs, session years, and the join
 * from processed_bills rows to research rows.
 *
 * Research IDs are "{state}-{bill}" for bills from sessions that started
 * before 2027 ("ut-sb60") and "{state}-{bill}-{year}" from the 2027 sessions
 * on ("ky-hb1-2027"), because bill numbers repeat across sessions. A special
 * session adds its marker to the year ("ky-hb1-2027s1"), since it numbers its
 * bills from 1 too. This file mirrors the session-year and special-session
 * rules in scripts/bill_identity.py, which assigns the IDs; researchId.test.js
 * fails if the tables below drift from it.
 */

// Tables copied from scripts/bill_identity.py (see its comments).
export const SESSION_SUFFIX_FROM_YEAR = 2027;
export const MAX_ORDINAL_DISTANCE = 10;
export const ORDINAL_SESSIONS = {
  AK: [34, 2025, 2],
  AZ: [57, 2025, 2],
  DE: [153, 2025, 2],
  IA: [91, 2025, 2],
  IL: [104, 2025, 2],
  MA: [194, 2025, 2],
  ME: [132, 2025, 2],
  MI: [103, 2025, 2],
  MN: [94, 2025, 2],
  ND: [69, 2025, 2],
  NE: [109, 2025, 2],
  NJ: [222, 2026, 2],
  NV: [83, 2025, 2],
  OH: [136, 2025, 2],
  SC: [126, 2025, 2],
  TN: [114, 2025, 2],
  TX: [89, 2025, 2],
  US: [119, 2025, 2],
};
export const TERM_FROM_ONE_YEAR = { HI: 1, NC: 1, VA: 0, WI: 1 };
export const CALLED_SESSION_STATES = ['TX'];

// bill_identity reads years 1900-2099, so a session suffix is 2027-2099.
const LAST_SUFFIX_YEAR = 2099;

const YEAR = '(?:19|20)\\d{2}';
const YEAR_PAIR_RE = new RegExp(`(${YEAR})\\s*[-_–/]?\\s*(${YEAR}|\\d{2})(?!\\d)`, 'g');
// (^|\D) stands in for bill_identity's (?<!\d), and (^|[^a-z]) for its
// (?<![a-z]), to avoid a lookbehind.
const YEAR_RE = new RegExp(`(^|\\D)(${YEAR})(?!\\d)`, 'g');
const ORDINAL_RE = /^\s*(\d{1,3})(?:st|nd|rd|th)?(?!\d)/i;
const REGULAR_INDEX_RE = /-(\d)(?:st|nd|rd|th)-regular/i;
const CALLED_SESSION_RE = /^\s*(\d{2,3})(\d)\s*$/;
// Special sessions: see _SPECIAL_RE and _SPECIAL_NUMBER_RES in bill_identity.py.
const YEAR_SPECIAL = `(^|\\D)(${YEAR})(\\d)[es]\\b`;
const YEAR_SPECIAL_RE = new RegExp(YEAR_SPECIAL, 'gi');
const SPECIAL_RE = new RegExp(
  'special|extraordinary|called|spcl' +
    '|(?:^|[^a-z])s\\d\\b|\\d{4}s\\d|\\bss\\d' +
    `|\\d{4}_?ss\\d*\\b|\\d{4}s\\b|\\d{4}e\\d|${YEAR_SPECIAL}`,
  'i',
);
const ORDINAL_WORDS = ['first', 'second', 'third', 'fourth', 'fifth', 'sixth', 'seventh', 'eighth', 'ninth', 'tenth'];
const SPECIAL_WORD = '(?:special|extraordinary|called)';
// Where a special-session label gives its number, tried in order; the number
// is each pattern's last group.
const SPECIAL_NUMBER_RES = [
  new RegExp(YEAR_SPECIAL, 'i'),
  new RegExp(`\\b(${ORDINAL_WORDS.join('|')})\\W+${SPECIAL_WORD}`, 'i'),
  new RegExp(`(?:^|\\D)(\\d{1,2})(?:st|nd|rd|th)\\W+${SPECIAL_WORD}`, 'i'),
  new RegExp(`${SPECIAL_WORD}(?:\\s*session)?\\s*#?\\s*(\\d{1,2})(?!\\d)`, 'i'),
  /(?:^|[^a-z])ss?(\d{1,2})(?!\d)/i,
  /\d{4}e(\d{1,2})(?!\d)/i,
];
// The session part of a research ID: "2027", "2027s1" or "2027s".
const SESSION_SUFFIX_RE = /^(\d{4})(s\d*)?$/i;

function nearAnchor(ordinal, state) {
  const anchor = ORDINAL_SESSIONS[state];
  return Boolean(anchor) && Math.abs(ordinal - anchor[0]) <= MAX_ORDINAL_DISTANCE;
}

/** [legislature, n] for a Texas called-session label ("891" -> [89, 1]), else null. */
function calledSession(label, state) {
  if (!CALLED_SESSION_STATES.includes(state)) return null;
  const match = CALLED_SESSION_RE.exec(label);
  if (!match) return null;
  const legislature = Number(match[1]);
  const whole = Number(match[1] + match[2]);
  if (match[2] === '0' || nearAnchor(whole, state) || !nearAnchor(legislature, state)) return null;
  return [legislature, Number(match[2])];
}

/**
 * Special-session marker for a session label, as bill_identity.special_session:
 * "s1" for "2027S1", Texas "901" or "2027 First Special Session", "s" for a
 * special session whose label gives no number, null for a regular session.
 */
export function specialSession(sessionName, state) {
  const label = String(sessionName ?? '');
  const called = calledSession(label, String(state ?? '').toUpperCase());
  if (called) return `s${called[1]}`;
  if (!SPECIAL_RE.test(label)) return null;
  for (const pattern of SPECIAL_NUMBER_RES) {
    const match = pattern.exec(label);
    if (match) {
      const number = match[match.length - 1];
      return /^\d+$/.test(number)
        ? `s${Number(number)}`
        : `s${ORDINAL_WORDS.indexOf(number.toLowerCase()) + 1}`;
    }
  }
  return 's';
}

/** Calendar years a session label covers, as bill_identity.session_years. */
export function sessionYears(sessionName, state) {
  const label = String(sessionName ?? '').trim();
  const st = String(state ?? '').toUpperCase();
  if (!label) return [];

  const years = new Set();
  for (const [, first, second] of label.matchAll(YEAR_PAIR_RE)) {
    const start = Number(first);
    const end = second.length === 4 ? Number(second) : Math.floor(start / 100) * 100 + Number(second);
    if (start <= end && end <= start + 4) {
      for (let y = start; y <= end; y += 1) years.add(y);
    }
  }
  for (const [, , year] of label.matchAll(YEAR_RE)) years.add(Number(year));
  for (const [, , year] of label.matchAll(YEAR_SPECIAL_RE)) years.add(Number(year));
  const parity = TERM_FROM_ONE_YEAR[st];
  // Bills carry over between the term's regular sessions, never into a
  // special session, so Virginia's "2027S1" covers 2027 alone.
  if (years.size === 1 && parity !== undefined && !SPECIAL_RE.test(label)) {
    const [year] = years;
    const firstYear = year % 2 === parity ? year : year - 1;
    return [firstYear, firstYear + 1];
  }
  if (years.size) return [...years].sort((a, b) => a - b);

  const anchor = ORDINAL_SESSIONS[st];
  if (!anchor) return [];
  const [anchorOrdinal, anchorYear, span] = anchor;
  const called = calledSession(label, st)?.[0] ?? null;
  let ordinal = called;
  if (called === null) {
    const match = ORDINAL_RE.exec(label);
    if (!match || !nearAnchor(Number(match[1]), st)) return [];
    ordinal = Number(match[1]);
  }
  const firstYear = anchorYear + (ordinal - anchorOrdinal) * span;
  const regular = called === null ? REGULAR_INDEX_RE.exec(label) : null;
  if (regular && Number(regular[1]) >= 1 && Number(regular[1]) <= span) {
    return [firstYear + Number(regular[1]) - 1];
  }
  return Array.from({ length: span }, (_, i) => firstYear + i);
}

/** First year of a session, or null when the label carries no year. */
export function sessionStartYear(sessionName, state) {
  const years = sessionYears(sessionName, state);
  return years.length ? Math.min(...years) : null;
}

/**
 * Session part of a research ID, as bill_identity.session_suffix: "2027" for
 * the 2027 regular session, "2027s1" for its first special session, "2027s"
 * for a special session whose label gives no number, null before 2027.
 */
export function sessionSuffix(sessionName, state) {
  const start = sessionStartYear(sessionName, state);
  if (start === null || start < SESSION_SUFFIX_FROM_YEAR) return null;
  return `${start}${specialSession(sessionName, state) ?? ''}`;
}

/**
 * Splits a research ID into its state, bill parts and session: sessionYear is
 * the session's first year and sessionSuffix the whole session part
 * ("ky-hb1-2027s1" -> 2027 and "2027s1"), both null before 2027.
 */
export function parseResearchId(id) {
  const parts = String(id ?? '').split('-');
  if (parts.length < 2 || !parts[0]) return null;
  let billParts = parts.slice(1);
  let sessionYear = null;
  let suffix = null;
  const match = billParts.length >= 2 ? SESSION_SUFFIX_RE.exec(billParts[billParts.length - 1]) : null;
  // Only a year from 2027 on is a session suffix: "co-hb26-1062" is Colorado
  // bill HB26-1062, and "ga-hb463-2026" keeps the 2026 its author wrote.
  if (match) {
    const year = Number(match[1]);
    if (year >= SESSION_SUFFIX_FROM_YEAR && year <= LAST_SUFFIX_YEAR) {
      sessionYear = year;
      suffix = `${year}${(match[2] ?? '').toLowerCase()}`;
      billParts = billParts.slice(0, -1);
    }
  }
  return { state: parts[0].toUpperCase(), billParts, sessionYear, sessionSuffix: suffix };
}

/**
 * Lookup key for one bill in one session: "KY:HB1" for a session that started
 * before 2027, "KY:HB1:2027" from the 2027 sessions on and "KY:HB1:2027S1"
 * for a special session. `session` is a sessionSuffix ("2027s1") or a year.
 * Spaces, dots, dashes and leading zeros in the number are dropped
 * ("HB26-1062" = "HB261062", "SB00078" = "SB78").
 */
export function billKey(state, billNumber, session = null) {
  if (!state || !billNumber) return null;
  const number = String(billNumber)
    .replace(/[\s.-]+/g, '')
    .toUpperCase()
    .replace(/([A-Z]+)0+(\d)/g, '$1$2');
  const match = SESSION_SUFFIX_RE.exec(String(session ?? ''));
  const suffix = match && Number(match[1]) >= SESSION_SUFFIX_FROM_YEAR
    ? `:${match[1]}${(match[2] ?? '').toUpperCase()}`
    : '';
  return `${String(state).toUpperCase()}:${number}${suffix}`;
}

/** Session-aware key for a research ID ("ky-hb1-2027s1" -> "KY:HB1:2027S1"). */
export function researchBillKey(id) {
  const parsed = parseResearchId(id);
  if (!parsed) return null;
  return billKey(parsed.state, parsed.billParts.join(''), parsed.sessionSuffix);
}

/** Session-aware key for a processed_bills row, from its session label. */
export function processedBillKey(bill) {
  if (!bill) return null;
  return billKey(bill.state, bill.bill_number, sessionSuffix(bill.session_name, bill.state));
}

/** Published bill analyses: what the tracker UI links processed bills to. */
function isPublishedBill(row) {
  return row?.type === 'bill' && row.status !== 'in_review';
}

/**
 * Index published bill research rows by the processed bill they name
 * (research.legiscan_bill_id = processed_bills.bill_id) and by session-aware
 * key, for findBillResearch.
 */
export function indexBillResearch(research) {
  const byBillId = new Map();
  const byKey = new Map();
  for (const row of research ?? []) {
    if (!isPublishedBill(row)) continue;
    if (row.legiscan_bill_id != null) byBillId.set(String(row.legiscan_bill_id), row);
    const key = researchBillKey(row.id);
    if (key) byKey.set(key, row);
  }
  return { byBillId, byKey };
}

/**
 * The research row analyzing a processed bill, or null. A research row that
 * names the bill's ID wins; otherwise the research ID must name the same bill
 * number in the same session, so a 2026 analysis never covers the 2027 bill
 * and a regular-session analysis never covers a special-session bill.
 */
export function findBillResearch(index, bill) {
  if (!bill) return null;
  if (bill.bill_id != null) {
    const named = index.byBillId.get(String(bill.bill_id));
    if (named) return named;
  }
  return index.byKey.get(processedBillKey(bill)) ?? null;
}

/** { researchId, state } for routing a processed bill to its analysis. */
export function researchMatch(row) {
  if (!row) return null;
  return { researchId: row.id, state: String(row.id).split('-')[0].toUpperCase() };
}

/**
 * Index processed bills by bill_id and session-aware key, mapping each to
 * valueOf(bill), for findProcessedValue.
 */
export function indexProcessedBills(bills, valueOf = (bill) => bill) {
  const byBillId = new Map();
  const byKey = new Map();
  for (const bill of bills ?? []) {
    const key = processedBillKey(bill);
    if (!key) continue;
    const value = valueOf(bill);
    byKey.set(key, value);
    if (bill.bill_id != null) byBillId.set(String(bill.bill_id), value);
  }
  return { byBillId, byKey };
}

/**
 * The indexed value for a research row's processed bill, or null: by the
 * bill_id the row names (research.legiscan_bill_id) first, then by a
 * session-aware key, usually researchBillKey(research.id).
 */
export function findProcessedValue(index, legiscanBillId, key) {
  if (legiscanBillId != null) {
    const named = index.byBillId.get(String(legiscanBillId));
    if (named !== undefined) return named;
  }
  return (key && index.byKey.get(key)) ?? null;
}
