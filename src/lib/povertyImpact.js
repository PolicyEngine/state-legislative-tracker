export function getPovertyChangeInPoints(impact) {
  const { change, baselineRate, reformRate } = impact ?? {};
  if (Number.isFinite(change)) return change * 100;
  if (Number.isFinite(baselineRate) && Number.isFinite(reformRate)) {
    return (reformRate - baselineRate) * 100;
  }
  return null;
}

export function formatPercentagePoints(value, { showPlus = false } = {}) {
  if (value == null) return "N/A";
  const sign = showPlus && value > 0 ? "+" : "";
  const formatted = Math.abs(value) < 0.1
    ? value.toLocaleString("en-US", { maximumSignificantDigits: 2 })
    : value.toFixed(1);
  return `${sign}${formatted} pp`;
}
