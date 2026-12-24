/// <reference types="node" />

import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { describe, expect, it, vi } from 'vitest';

describe('service worker API requests', () => {
  it.each(['/', '/squad/', '/matchday/'])('does not cache API responses in worker scope %s', (scope) => {
    const listeners: Record<string, (event: unknown) => void> = {};
    runInNewContext(readFileSync('public/sw.js', 'utf8'), {
      URL,
      self: {
        location: { origin: 'https://miootz.test' },
        registration: { scope: `https://miootz.test${scope}` },
        addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
      },
    });
    expect(listeners.fetch).toBeUndefined();
    if (scope !== '/') {
      const waitUntil = vi.fn();
      listeners.sync({ tag: 'miootz-outbox', waitUntil });
      expect(waitUntil).not.toHaveBeenCalled();
    }
  });

  it('removes previously cached API data on activation', async () => {
    const listeners: Record<string, (event: unknown) => void> = {};
    const remove = vi.fn().mockResolvedValue(true);
    const claim = vi.fn().mockResolvedValue(undefined);
    runInNewContext(readFileSync('public/sw.js', 'utf8'), {
      URL, caches: { delete: remove },
      self: {
        location: { origin: 'https://miootz.test' },
        clients: { claim },
        addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
      },
    });
    const waitUntil = vi.fn();
    listeners.activate({ waitUntil });
    await waitUntil.mock.calls[0][0];
    expect(remove).toHaveBeenCalledWith('miootz-api-swr-v1');
    expect(claim).toHaveBeenCalled();
  });

  it('does not handle push events in a hosted room', () => {
    const listeners: Record<string, (event: unknown) => void> = {};
    runInNewContext(readFileSync('public/sw.js', 'utf8'), {
      URL,
      self: {
        location: { origin: 'https://miootz.test' },
        registration: { scope: 'https://miootz.test/matchday/' },
        addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
      },
    });
    const waitUntil = vi.fn();
    listeners.push({ waitUntil });
    listeners.notificationclick({ waitUntil });
    expect(waitUntil).not.toHaveBeenCalled();
  });

  it.each(['', 'action-0'])('reserves a signup immediately for notification action %s', async (action) => {
    const listeners: Record<string, (event: unknown) => void> = {};
    const openWindow = vi.fn();
    const fetch = vi.fn().mockResolvedValue({ ok: true });
    runInNewContext(readFileSync('public/sw.js', 'utf8'), {
      URL, URLSearchParams, fetch,
      self: {
        location: { origin: 'https://miootz.test' },
        clients: { matchAll: async () => [], openWindow },
        addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
      },
    });
    const waitUntil = vi.fn();
    listeners.notificationclick({
      action, waitUntil,
      notification: {
        close: vi.fn(), data: {
          url: '/meetup-reservation#hold=abc',
          actionMap: { 'action-0': 'https://miootz.test/meetup-reservation#hold=abc' },
        },
      },
    });
    await waitUntil.mock.calls[0][0];
    expect(fetch).toHaveBeenCalledWith('/api/meetups/signup-hold', expect.objectContaining({
      method: 'POST', credentials: 'omit', body: '{"token":"abc"}',
    }));
    expect(openWindow).toHaveBeenCalledWith('/meetup-reservation#hold=abc');
  });
});

it('groups meetup chat pushes and opens the exact chat from the alert', async () => {
  const listeners: Record<string, (event: unknown) => void> = {};
  const showNotification = vi.fn();
  const openWindow = vi.fn();
  runInNewContext(readFileSync('public/sw.js', 'utf8'), {
    URL,
    self: {
      location: { origin: 'https://miootz.test' },
      registration: { showNotification },
      clients: { matchAll: async () => [], openWindow },
      addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
    },
  });
  const waitUntil = vi.fn();
  listeners.push({
    waitUntil,
    data: { json: () => ({ title: 'Meetup chat', tag: 'meetup-chat-42', message_id: 81, url: '/meetups/42/chat' }) },
  });
  const options = showNotification.mock.calls[0][1];
  expect(options).toMatchObject({ tag: 'meetup-chat-42', data: { messageId: 81 } });
  listeners.notificationclick({ waitUntil, notification: { close: vi.fn(), data: options.data } });
  await waitUntil.mock.calls[1][0];
  expect(openWindow).toHaveBeenCalledWith('/meetups/42/chat');
});

it('opens a fresh full-screen window for chat even when a window is open', async () => {
  const listeners: Record<string, (event: unknown) => void> = {};
  const openWindow = vi.fn();
  const navigate = vi.fn();
  runInNewContext(readFileSync('public/sw.js', 'utf8'), {
    URL,
    self: {
      location: { origin: 'https://miootz.test' },
      clients: {
        matchAll: async () => [{ url: 'https://miootz.test/', navigate, focus: vi.fn() }],
        openWindow,
      },
      addEventListener: (name: string, listener: (event: unknown) => void) => { listeners[name] = listener; },
    },
  });
  const waitUntil = vi.fn();
  listeners.notificationclick({ waitUntil, notification: { close: vi.fn(), data: { url: '/meetups/42/chat' } } });
  await waitUntil.mock.calls[0][0];
  expect(openWindow).toHaveBeenCalledWith('/meetups/42/chat');
  expect(navigate).not.toHaveBeenCalled();
});
