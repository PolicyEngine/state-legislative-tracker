import { parseResearchId, researchBillKey } from './researchId';

describe('researchBillKey', () => {
  it('keys a pre-2027 research ID by state and bill number', () => {
    expect(researchBillKey('ut-sb60')).toBe('UT:SB60');
  });

  it('drops the session year that 2027 research IDs carry', () => {
    expect(researchBillKey('ky-hb1-2027')).toBe('KY:HB1');
    expect(researchBillKey('ga-hb463-2026')).toBe('GA:HB463');
  });

  it('joins multi-part bill names', () => {
    expect(researchBillKey('ct-tax-rebate-2026')).toBe('CT:TAXREBATE');
    expect(researchBillKey('hi-sb3125-hd1')).toBe('HI:SB3125HD1');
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
    expect(parseResearchId('va-hb979').sessionYear).toBeNull();
  });
});
