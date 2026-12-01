import { datasetLabel } from './datasetLabel';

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
