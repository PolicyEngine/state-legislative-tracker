import { datasetLabel, datasetLabels } from './datasetLabel';

describe('datasetLabel', () => {
  it('names the ACS local-area build a new score ran on', () => {
    expect(
      datasetLabel(
        'microcosm-us-2024-local',
        'populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z'
      )
    ).toEqual({
      text: '-microcosm:acs-local-766b7c7',
      href: 'https://huggingface.co/datasets/policyengine/populace-us/tree/main/releases/microcosm-us-2024-local/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z',
    });
  });

  it('keeps the policyengine-us-data label for earlier scores', () => {
    expect(datasetLabel('policyengine-us-data', '1.67.0')).toEqual({
      text: '-us-data:v1.67.0',
      href: 'https://github.com/PolicyEngine/policyengine-us-data',
    });
    expect(datasetLabel(undefined, '1.48.0').text).toBe('-us-data:v1.48.0');
  });

  it('names nothing without a version', () => {
    expect(datasetLabel('microcosm-us-2024-local', null)).toBeNull();
    expect(datasetLabel('policyengine-us-data', '')).toBeNull();
  });
});

const ACS_VERSION = 'populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z';

describe('datasetLabels', () => {
  it('names each year when the years ran on different datasets', () => {
    const impacts = {
      datasetName: 'microcosm-us-2024-local',
      datasetVersion: ACS_VERSION,
      impactsByYear: {
        2027: { datasetName: 'microcosm-us-2024-local', datasetVersion: ACS_VERSION },
        2026: { datasetName: 'policyengine-us-data', datasetVersion: '1.67.0' },
      },
    };
    expect(datasetLabels(impacts).map((label) => label.text)).toEqual([
      '2026: -us-data:v1.67.0',
      '2027: -microcosm:acs-local-766b7c7',
    ]);
  });

  it('names the stored dataset once when every year shares it', () => {
    const impacts = {
      datasetName: 'policyengine-us-data',
      datasetVersion: '1.67.0',
      impactsByYear: {
        2026: { datasetName: 'policyengine-us-data', datasetVersion: '1.67.0' },
        2027: { datasetName: 'policyengine-us-data', datasetVersion: '1.67.0' },
      },
    };
    expect(datasetLabels(impacts).map((label) => label.text)).toEqual(['-us-data:v1.67.0']);
  });

  it('names each year when an old year has a name but no version', () => {
    const impacts = {
      datasetName: 'microcosm-us-2024-local',
      datasetVersion: 'populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z',
      impactsByYear: {
        2026: { datasetName: 'policyengine-us-data', datasetVersion: null },
        2027: {
          datasetName: 'microcosm-us-2024-local',
          datasetVersion: 'populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z',
        },
      },
    };
    expect(datasetLabels(impacts).map((label) => label.text)).toEqual([
      '2026: -us-data',
      '2027: -microcosm:acs-local-766b7c7',
    ]);
  });

  it('names the stored dataset once when an unversioned year shares its name', () => {
    const impacts = {
      datasetName: 'policyengine-us-data',
      datasetVersion: '1.67.0',
      impactsByYear: {
        2026: { datasetName: 'policyengine-us-data', datasetVersion: null },
        2027: { datasetName: 'policyengine-us-data', datasetVersion: '1.67.0' },
      },
    };
    expect(datasetLabels(impacts).map((label) => label.text)).toEqual(['-us-data:v1.67.0']);
  });

  it('falls back to the stored dataset when years record none', () => {
    const impacts = {
      datasetName: 'policyengine-us-data',
      datasetVersion: '1.48.0',
      impactsByYear: { 2026: {}, 2027: {} },
    };
    expect(datasetLabels(impacts).map((label) => label.text)).toEqual(['-us-data:v1.48.0']);
    expect(datasetLabels({ datasetVersion: '1.48.0' })).toHaveLength(1);
    expect(datasetLabels(null)).toEqual([]);
  });
});
