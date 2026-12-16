import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";

import ReformAnalyzer from "./ReformAnalyzer";

// The footer needs none of the tabs, the reform's stored impacts or
// analytics: the same mocks as ReformAnalyzer.rateLimit.test.jsx.
vi.mock("../../context/DataContext", () => ({ useData: () => ({ getImpact: () => null }) }));
vi.mock("../../lib/analytics", () => ({ track: () => undefined }));
vi.mock("./BillOverview", () => ({ default: () => null }));
vi.mock("./AggregateImpacts", () => ({ default: () => null }));
vi.mock("./DistrictMap", () => ({ default: () => null }));

// App v3's reforms page: in the US it opens "Tracked bills", the list a
// reader of the tracker came from.
const APP_V3_REFORMS_PAGE_URL = "https://app.policyengine.org/us/reforms";

const REFORM_CONFIG = {
  id: "ut-example",
  label: "Utah example reform",
  reform: { "gov.states.ut.tax.income.rate": { 2026: 0.04 } },
};

beforeEach(() => {
  // No request leaves the test. For this reform, which needs no structural
  // code, the analyzer makes none when it is shown.
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input) => {
      throw new TypeError(`Failed to fetch ${String(input)}`);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ReformAnalyzer's links to PolicyEngine", () => {
  it("given a reform when the analyzer is shown then both links to PolicyEngine open the reforms page", () => {
    // Given
    const reformConfig = REFORM_CONFIG;

    // When
    render(<ReformAnalyzer reformConfig={reformConfig} stateAbbr="UT" bill={null} />);

    // Then
    expect(screen.getByRole("link", { name: "PolicyEngine" })).toHaveAttribute(
      "href",
      APP_V3_REFORMS_PAGE_URL,
    );
    expect(screen.getByRole("link", { name: "Full calculator →" })).toHaveAttribute(
      "href",
      APP_V3_REFORMS_PAGE_URL,
    );
  });
});
