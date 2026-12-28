import { ServiceUnavailableException } from '@nestjs/common';
import axios from 'axios';
import { MarketsService } from './markets.service';

jest.mock('axios');

const mockedAxios = jest.mocked(axios);

describe('MarketsService analysis endpoints', () => {
  let service: MarketsService;
  const originalAnalysisUrl = process.env.ANALYSIS_ENGINE_URL;

  beforeEach(() => {
    jest.clearAllMocks();
    process.env.ANALYSIS_ENGINE_URL = 'http://analysis-engine:8000/';
    service = new MarketsService();
  });

  afterAll(() => {
    if (originalAnalysisUrl === undefined) {
      delete process.env.ANALYSIS_ENGINE_URL;
    } else {
      process.env.ANALYSIS_ENGINE_URL = originalAnalysisUrl;
    }
  });

  it.each([
    ['listMarkets', '/markets', () => service.listMarkets()],
    ['getScores', '/scores', () => service.getScores()],
    ['getDataStatus', '/data-status', () => service.getDataStatus()],
    ['getBacktest', '/backtest?top_n=3&transaction_cost_bps=10', () => service.getBacktest()],
  ] as const)('forwards %s to the matching analysis endpoint', async (_method, path, invoke) => {
    const response = { data: { endpoint: path, verified: false } };
    mockedAxios.get.mockResolvedValue(response as never);

    const result = await invoke();

    expect(result).toEqual(response.data);
    expect(mockedAxios.get).toHaveBeenCalledWith(
      `http://analysis-engine:8000${path}`,
      expect.objectContaining({
        timeout: 45_000,
        headers: { Accept: 'application/json' },
      }),
    );
  });

  it('encodes backtest query parameters', async () => {
    mockedAxios.get.mockResolvedValue({ data: { ok: true } } as never);

    await service.getBacktest('5', '12.5');

    expect(mockedAxios.get).toHaveBeenCalledWith(
      'http://analysis-engine:8000/backtest?top_n=5&transaction_cost_bps=12.5',
      expect.any(Object),
    );
  });

  it('returns a bounded service-unavailable error when the analysis engine is unreachable', async () => {
    mockedAxios.get.mockRejectedValue(new Error('internal network detail'));

    await expect(service.listMarkets()).rejects.toBeInstanceOf(ServiceUnavailableException);
    await expect(service.getScores()).rejects.toBeInstanceOf(ServiceUnavailableException);
    await expect(service.getDataStatus()).rejects.toBeInstanceOf(ServiceUnavailableException);
    await expect(service.getBacktest()).rejects.toBeInstanceOf(ServiceUnavailableException);
  });
});
