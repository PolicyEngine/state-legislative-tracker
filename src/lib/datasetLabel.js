// The dataset a stored score ran on, as the analysis footer names and links
// it. New scores use the Microcosm ACS local-area release
// (scripts/compute_impacts.py); the 2026 scores keep the
// policyengine-us-data label they always had.
const ACS_LOCAL_NAME = 'microcosm-us-2024-local';

export function datasetLabel(name, version) {
  if (!version) {
    return null;
  }
  if (name === ACS_LOCAL_NAME) {
    const build = /acs-local-([0-9a-f]+)/.exec(version);
    return {
      text: `-microcosm:acs-local-${build ? build[1] : version}`,
      href: `https://huggingface.co/datasets/policyengine/populace-us/tree/main/releases/${ACS_LOCAL_NAME}/${version}`,
    };
  }
  return {
    text: `-us-data:v${version}`,
    href: 'https://github.com/PolicyEngine/policyengine-us-data',
  };
}

// The dataset labels the analysis footer shows: one per year when the years of
// a multi-year analysis ran on different datasets (each year records its own;
// an explicit --state-dataset can split them), otherwise the stored row's.
export function datasetLabels(impacts) {
  const years = Object.keys(impacts?.impactsByYear || {}).sort();
  const entries = years.map((year) => impacts.impactsByYear[year] || {});
  const distinct = new Set(entries.map((e) => `${e.datasetName}|${e.datasetVersion}`));
  if (years.length > 1 && entries.every((e) => e.datasetVersion) && distinct.size > 1) {
    return entries.map((entry, i) => {
      const label = datasetLabel(entry.datasetName, entry.datasetVersion);
      return { ...label, text: `${years[i]}: ${label.text}` };
    });
  }
  const root = datasetLabel(impacts?.datasetName, impacts?.datasetVersion);
  return root ? [root] : [];
}
