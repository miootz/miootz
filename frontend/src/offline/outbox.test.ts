import { beforeEach, expect, it, vi } from 'vitest';
import { processOutbox } from './outbox';
import { apiFetch } from '../api/client';
import { getOfflineDb } from './db';

vi.mock('../api/client', () => ({ apiFetch: vi.fn() }));
vi.mock('./db', () => ({ getOfflineDb: vi.fn() }));

beforeEach(() => vi.clearAllMocks());

it('replays only the signed-in player’s queued actions and identifies their owner', async () => {
  const remove = vi.fn().mockResolvedValue(undefined);
  vi.mocked(getOfflineDb).mockResolvedValue({
    getAll: vi.fn().mockResolvedValue([
      { id: 'alice', userId: 1, type: 'chat', meetupId: '4', message: 'Hello' },
      { id: 'bob', userId: 2, type: 'chat', meetupId: '4', message: 'Other player' },
      { id: 'legacy', type: 'chat', meetupId: '4', message: 'Unknown owner' },
    ]),
    delete: remove,
  } as never);
  vi.mocked(apiFetch).mockResolvedValue(new Response(null, { status: 204 }));

  expect(await processOutbox(1)).toEqual({ sent: 1, failed: 0 });
  expect(apiFetch).toHaveBeenCalledOnce();
  expect(apiFetch).toHaveBeenCalledWith('/meetups/4/chat', expect.objectContaining({
    headers: { 'X-Miootz-User': '1' },
    body: JSON.stringify({ message: 'Hello' }),
  }));
  expect(remove).toHaveBeenCalledWith('outbox', 'alice');
});
