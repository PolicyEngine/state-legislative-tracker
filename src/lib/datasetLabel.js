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

// A year with a dataset name but no recorded version (a year from before the
// tracker recorded versions) is labeled by its name alone.
function namedLabel(name, version) {
  return (
    datasetLabel(name, version) ||
    (name === ACS_LOCAL_NAME
      ? {
          text: '-microcosm:acs-local',
          href: `https://huggingface.co/datasets/policyengine/populace-us/tree/main/releases/${ACS_LOCAL_NAME}`,
        }
      : { text: '-us-data', href: 'https://github.com/PolicyEngine/policyengine-us-data' })
  );
}

// The dataset labels the analysis footer shows: one per year when the years of
// a multi-year analysis ran on different datasets (each year records its own;
// an explicit --state-dataset can split them), otherwise the stored row's.
// Years differ when their dataset names differ, or when every year has a
// version and the versions differ.
export function datasetLabels(impacts) {
  const years = Object.keys(impacts?.impactsByYear || {}).sort();
  const entries = years.map((year) => impacts.impactsByYear[year] || {});
  const named = entries.every((e) => e.datasetName);
  const names = new Set(entries.map((e) => e.datasetName));
  const versions = new Set(entries.map((e) => `${e.datasetName}|${e.datasetVersion}`));
  const split =
    names.size > 1 || (entries.every((e) => e.datasetVersion) && versions.size > 1);
  if (years.length > 1 && named && split) {
    return entries.map((entry, i) => {
      const label = namedLabel(entry.datasetName, entry.datasetVersion);
      return { ...label, text: `${years[i]}: ${label.text}` };
    });
  }
  const root = datasetLabel(impacts?.datasetName, impacts?.datasetVersion);
  return root ? [root] : [];
}
