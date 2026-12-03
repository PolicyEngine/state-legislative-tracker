import fs from 'node:fs';
import path from 'node:path';
import {
  CALLED_SESSION_STATES,
  MAX_ORDINAL_DISTANCE,
  ORDINAL_SESSIONS,
  SESSION_SUFFIX_FROM_YEAR,
  TERM_FROM_ONE_YEAR,
  findBillResearch,
  findProcessedValue,
  indexBillResearch,
  indexProcessedBills,
  parseResearchId,
  processedBillKey,
  researchBillKey,
  researchMatch,
  sessionStartYear,
} from './researchId';

describe('researchBillKey', () => {
  it('keys a pre-2027 research ID by state and bill number', () => {
    expect(researchBillKey('ut-sb60')).toBe('UT:SB60');
  });

  it('keeps the session year that 2027 research IDs carry', () => {
    expect(researchBillKey('ky-hb1-2027')).toBe('KY:HB1:2027');
  });

  it('reads a year before 2027 as part of the bill name', () => {
    expect(researchBillKey('ga-hb463-2026')).toBe('GA:HB4632026');
    expect(researchBillKey('ct-tax-rebate-2026')).toBe('CT:TAXREBATE2026');
  });

  it('joins multi-part bill names', () => {
    expect(researchBillKey('hi-sb3125-hd1')).toBe('HI:SB3125HD1');
    expect(researchBillKey('co-hb26-1062')).toBe('CO:HB261062');
  });

  it('drops leading zeros from the bill number', () => {
    expect(researchBillKey('ct-sb00078')).toBe('CT:SB78');
  });

  it('returns null for an ID with no bill part', () => {
    expect(researchBillKey('ut')).toBeNull();
    expect(researchBillKey('')).toBeNull();
  });
});

describe('parseResearchId', () => {
  it('reports the session year when the ID has one', () => {
    expect(parseResearchId('ky-hb1-2027')).toEqual({
      state: 'KY',
      billParts: ['hb1'],
      sessionYear: 2027,
    });
    expect(parseResearchId('ky-hb1-2099').sessionYear).toBe(2099);
    expect(parseResearchId('va-hb979').sessionYear).toBeNull();
  });

  it('reads a trailing number as a session year only from 2027 to 2099', () => {
    expect(parseResearchId('co-hb26-1062')).toEqual({
      state: 'CO',
      billParts: ['hb26', '1062'],
      sessionYear: null,
    });
    expect(parseResearchId('ga-hb463-2026').sessionYear).toBeNull();
    expect(parseResearchId('ky-hb1-2100').sessionYear).toBeNull();
  });
});

describe('sessionStartYear', () => {
  it.each([
    ['2025-2026 Regular Session', 'GA', 2025],
    ['20252026', 'CA', 2025],
    ['2025_26', 'GA', 2025],
    ['2026rs', 'AL', 2026],
    ['2026S1', 'AR', 2026],
    ['2027RS', 'KY', 2027],
    ['94th Legislature 2025-2026', 'MN', 2025],
    ['Fifty-seventh Legislature - Second Regular Session (2026)', 'AZ', 2026],
    // Single-year labels in states whose bills carry over for the term
    ['2027', 'VA', 2026],
    ['2028', 'VA', 2028],
    ['2026', 'HI', 2025],
    ['2028', 'WI', 2027],
    // Ordinal legislatures
    ['57th-2nd-regular', 'AZ', 2026],
    ['58th-1st-regular', 'AZ', 2027],
    ['58th-2nd-regular', 'AZ', 2028],
    ['103rd Legislature', 'MI', 2025],
    ['104th Legislature', 'MI', 2027],
    ['222', 'NJ', 2026],
    ['120th Congress', 'US', 2027],
    // Texas called sessions: "{legislature}{n}"
    ['89', 'TX', 2025],
    ['891', 'TX', 2025],
    ['901', 'TX', 2027],
    ['890', 'TX', null],
    // An ordinal far from the state's anchor is not a legislature
    ['891', 'MI', null],
    ['119', '', null],
    ['', 'GA', null],
    [null, 'GA', null],
  ])('reads %j in %s as starting in %s', (label, state, year) => {
    expect(sessionStartYear(label, state)).toBe(year);
  });
});

describe('processedBillKey', () => {
  it('adds the session year from the 2027 sessions on', () => {
    expect(processedBillKey({ state: 'KY', bill_number: 'HB 1', session_name: '2026RS' })).toBe('KY:HB1');
    expect(processedBillKey({ state: 'KY', bill_number: 'HB 1', session_name: '2027RS' })).toBe('KY:HB1:2027');
  });

  it('keeps a Virginia bill continued within its 2026-2027 term on its 2026 key', () => {
    expect(processedBillKey({ state: 'VA', bill_number: 'HB 979', session_name: '2027' })).toBe('VA:HB979');
  });

  it('matches the research ID key for Colorado and zero-padded numbers', () => {
    expect(processedBillKey({ state: 'CO', bill_number: 'HB26-1062', session_name: '2026A' }))
      .toBe(researchBillKey('co-hb26-1062'));
    expect(processedBillKey({ state: 'CT', bill_number: 'SB00078', session_name: '2026' }))
      .toBe(researchBillKey('ct-sb78'));
  });

  it('keys a row with no session label as a pre-2027 bill', () => {
    expect(processedBillKey({ state: 'GA', bill_number: 'HB 1', session_name: null })).toBe('GA:HB1');
  });
});

describe('matching processed bills to research across sessions', () => {
  const kyHb1In2026 = { bill_id: 101, state: 'KY', bill_number: 'HB 1', session_name: '2026RS' };
  const kyHb1In2027 = { bill_id: 202, state: 'KY', bill_number: 'HB 1', session_name: '2027RS' };
  const bill = (id, extra = {}) => ({ id, type: 'bill', status: 'published', ...extra });

  it('leaves the 2027 KY HB 1 unanalyzed when only the 2026 bill has research', () => {
    const index = indexBillResearch([bill('ky-hb1')]);
    expect(findBillResearch(index, kyHb1In2026)?.id).toBe('ky-hb1');
    expect(findBillResearch(index, kyHb1In2027)).toBeNull();
  });

  it('routes each session to its own analysis, whatever the row order', () => {
    for (const research of [
      [bill('ky-hb1'), bill('ky-hb1-2027')],
      [bill('ky-hb1-2027'), bill('ky-hb1')],
    ]) {
      const index = indexBillResearch(research);
      expect(researchMatch(findBillResearch(index, kyHb1In2026))).toEqual({ researchId: 'ky-hb1', state: 'KY' });
      expect(researchMatch(findBillResearch(index, kyHb1In2027))).toEqual({ researchId: 'ky-hb1-2027', state: 'KY' });
    }
  });

  it('matches by research.legiscan_bill_id first', () => {
    const gaHb463 = { bill_id: 77, state: 'GA', bill_number: 'HB 463', session_name: '2025-2026 Regular Session' };
    expect(findBillResearch(indexBillResearch([bill('ga-hb463-2026')]), gaHb463)).toBeNull();
    const index = indexBillResearch([bill('ga-hb463-2026', { legiscan_bill_id: 77 })]);
    expect(findBillResearch(index, gaHb463)?.id).toBe('ga-hb463-2026');
  });

  it('ignores research that is not a published bill analysis', () => {
    const index = indexBillResearch([
      bill('ky-hb1', { status: 'in_review' }),
      { id: 'ky-hb1-2027', type: 'blog', status: 'published' },
    ]);
    expect(findBillResearch(index, kyHb1In2026)).toBeNull();
    expect(findBillResearch(index, kyHb1In2027)).toBeNull();
  });

  it("gives each research item its own session's bill metadata", () => {
    for (const rows of [[kyHb1In2026, kyHb1In2027], [kyHb1In2027, kyHb1In2026]]) {
      const meta = indexProcessedBills(rows, (b) => b.session_name);
      expect(findProcessedValue(meta, null, researchBillKey('ky-hb1'))).toBe('2026RS');
      expect(findProcessedValue(meta, null, researchBillKey('ky-hb1-2027'))).toBe('2027RS');
      // The bill the research row names wins over its ID.
      expect(findProcessedValue(meta, 202, researchBillKey('ky-hb1'))).toBe('2027RS');
      expect(findProcessedValue(meta, null, researchBillKey('ky-hb2'))).toBeNull();
    }
  });
});

describe('session tables match scripts/bill_identity.py', () => {
  const python = fs.readFileSync(
    path.resolve(__dirname, '../../scripts/bill_identity.py'),
    'utf8',
  );
  const block = (name) => {
    const match = python.match(new RegExp(`^${name} = (\\{[\\s\\S]*?\\})`, 'm'));
    if (!match) throw new Error(`${name} not found in bill_identity.py`);
    return match[1];
  };
  const number = (name) => Number(python.match(new RegExp(`^${name} = (\\d+)`, 'm'))[1]);

  it('has the same ordinal anchors', () => {
    const anchors = {};
    for (const [, state, ordinal, year, span] of block('ORDINAL_SESSIONS').matchAll(
      /"([A-Z]{2})": \((\d+), (\d+), (\d+)\)/g,
    )) {
      anchors[state] = [Number(ordinal), Number(year), Number(span)];
    }
    expect(ORDINAL_SESSIONS).toEqual(anchors);
  });

  it('has the same carry-over states, called-session states and constants', () => {
    const terms = {};
    for (const [, state, parity] of block('TERM_FROM_ONE_YEAR').matchAll(/"([A-Z]{2})": (\d)/g)) {
      terms[state] = Number(parity);
    }
    expect(TERM_FROM_ONE_YEAR).toEqual(terms);
    const called = [...block('CALLED_SESSION_STATES').matchAll(/"([A-Z]{2})"/g)].map((m) => m[1]);
    expect([...CALLED_SESSION_STATES].sort()).toEqual(called.sort());
    expect(SESSION_SUFFIX_FROM_YEAR).toBe(number('SESSION_SUFFIX_FROM_YEAR'));
    expect(MAX_ORDINAL_DISTANCE).toBe(number('MAX_ORDINAL_DISTANCE'));
  });
});
