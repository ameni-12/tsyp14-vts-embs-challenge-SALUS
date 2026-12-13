import { type FetchLike, parseAnswer, sendTurn, shownText } from '../../src/voice/assistant';

const BASE = 'https://192.168.1.20:8445';
const AUDIO = '/assistant/audio/AbCdEfGhIjKlMnOpQrStUv';

describe('parseAnswer', () => {
  test('a spoken answer gets a full audio address on the laptop', () => {
    expect(parseAnswer(200, { kind: 'say', heard: 'ahla', say: 'Ahla bik', audio: AUDIO }, BASE))
      .toEqual({ kind: 'say', heard: 'ahla', say: 'Ahla bik', audioUrl: `${BASE}${AUDIO}` });
  });

  test('the voice service failed: the written answer is kept, with no audio', () => {
    expect(parseAnswer(200, { kind: 'say', heard: 'ahla', say: 'Ahla bik', audio: null }, BASE))
      .toEqual({ kind: 'say', heard: 'ahla', say: 'Ahla bik', audioUrl: null });
  });

  test('a recorded line', () => {
    expect(parseAnswer(200, { kind: 'line', heard: 'mridh', line: 'L50' }, BASE))
      .toEqual({ kind: 'line', heard: 'mridh', line: 'L50' });
  });

  test.each([
    [409, { kind: 'closed' }, 'closed'],
    [429, { kind: 'busy' }, 'busy'],
    [401, null, 'refused'],
    [403, null, 'refused'],
    [503, { kind: 'unavailable' }, 'unavailable'],
    [500, null, 'unavailable'],
  ])('status %i -> %s', (status, body, kind) => {
    expect(parseAnswer(status, body, BASE).kind).toBe(kind);
  });

  test.each([
    { kind: 'say', say: 'x', audio: 'https://evil.example/a.mp3' },
    { kind: 'say', say: 'x', audio: '/assistant/audio/../../etc' },
    { kind: 'say', say: 'x'.repeat(401), audio: AUDIO },
    { kind: 'say', say: 5, audio: AUDIO },
    { kind: 'line', line: 'javascript:alert(1)' },
    { kind: 'other' },
    'text',
  ])('anything unexpected is unavailable: %p', (body) => {
    expect(parseAnswer(200, body, BASE).kind).toBe('unavailable');
  });
});

test('voice tags are hidden on screen', () => {
  expect(shownText('Ahla [pause] bik [laugh] ya sadi9')).toBe('Ahla bik ya sadi9');
});

describe('sendTurn', () => {
  const endpoint = { url: BASE, token: 'AbCdEfGhIjKlMnOpQrStUv' };

  test('posts the recording with the token and the language', async () => {
    const calls: { url: string; init: Parameters<FetchLike>[1] }[] = [];
    const fake: FetchLike = async (url, init) => {
      calls.push({ url, init });
      if (url.startsWith('file:')) return { status: 200, json: async () => null, blob: async () => 'BLOB' };
      return { status: 200, json: async () => ({ kind: 'line', heard: '', line: 'L57' }), blob: async () => null };
    };
    const answer = await sendTurn(endpoint, 'file:///cache/talk.m4a', 'tn', fake);
    expect(answer).toEqual({ kind: 'line', heard: '', line: 'L57' });
    expect(calls[1].url).toBe(`${BASE}/assistant/turn`);
    expect(calls[1].init.headers).toEqual({
      Authorization: `Bearer ${endpoint.token}`,
      'Content-Type': 'audio/mp4',
      'X-Salus-Lang': 'tn',
    });
    expect(calls[1].init.body).toBe('BLOB');
  });

  test('a network error is unavailable, an abort is closed; neither throws', async () => {
    const failing: FetchLike = async () => {
      throw new Error('network');
    };
    expect(await sendTurn(endpoint, 'file:///a', 'en', failing)).toEqual({ kind: 'unavailable' });
    const controller = new AbortController();
    controller.abort();
    expect(await sendTurn(endpoint, 'file:///a', 'en', failing, controller.signal))
      .toEqual({ kind: 'closed' });
  });
});
