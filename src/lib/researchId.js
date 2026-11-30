/**
 * Bill lookup keys from tracker research IDs.
 *
 * Research IDs are "{state}-{bill}" for bills from sessions that started
 * before 2027 ("ut-sb60") and "{state}-{bill}-{year}" from the 2027 sessions
 * on ("ky-hb1-2027"), because bill numbers repeat across sessions. See
 * scripts/bill_identity.py, which assigns them.
 */

/** Splits a research ID into its state, bill parts and session year. */
export function parseResearchId(id) {
  const parts = String(id ?? '').split('-');
  if (parts.length < 2 || !parts[0]) return null;
  let billParts = parts.slice(1);
  let sessionYear = null;
  if (billParts.length >= 2 && /^\d{4}$/.test(billParts[billParts.length - 1])) {
    sessionYear = Number(billParts[billParts.length - 1]);
    billParts = billParts.slice(0, -1);
  }
  return { state: parts[0].toUpperCase(), billParts, sessionYear };
}

/** "STATE:BILLNUM" key for a research ID, without its session year. */
export function researchBillKey(id) {
  const parsed = parseResearchId(id);
  if (!parsed) return null;
  return `${parsed.state}:${parsed.billParts.join('').toUpperCase()}`;
}
