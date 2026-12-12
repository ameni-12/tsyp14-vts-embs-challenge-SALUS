import { parsePairingUrl } from '../../src/protocol/pairing';

const TOKEN = 'AbCdEfGhIjKlMnOpQrStUv'; // 22 URL-safe characters, as tls.make_token() produces

describe('parsePairingUrl', () => {
  test('reads the address the laptop shows as a QR code', () => {
    expect(parsePairingUrl(`https://192.168.1.20:8444/#${TOKEN}`)).toEqual({
      ok: true,
      pairing: {
        host: '192.168.1.20',
        port: 8444,
        token: TOKEN,
        wsUrl: 'wss://192.168.1.20:8444/ws',
        origin: 'https://192.168.1.20:8444',
      },
    });
  });

  test('ignores white space around a pasted address', () => {
    expect(parsePairingUrl(`  https://10.0.0.5:8444/#${TOKEN}\n`).ok).toBe(true);
  });

  test('accepts localhost for an emulator on the laptop', () => {
    const result = parsePairingUrl(`https://localhost:8444/#${TOKEN}`);
    expect(result).toMatchObject({ ok: true, pairing: { wsUrl: 'wss://localhost:8444/ws' } });
  });

  test('accepts a bracketed IPv6 address', () => {
    const result = parsePairingUrl(`https://[fe80::1]:8444/#${TOKEN}`);
    expect(result).toMatchObject({
      ok: true,
      pairing: { host: '[fe80::1]', wsUrl: 'wss://[fe80::1]:8444/ws', origin: 'https://[fe80::1]:8444' },
    });
  });

  test.each([
    ['plain http', `http://192.168.1.20:8444/#${TOKEN}`, 'not_https'],
    ['a websocket address', `wss://192.168.1.20:8444/#${TOKEN}`, 'not_https'],
    ['a DNS name (could be rebound to another machine)', `https://laptop.local:8444/#${TOKEN}`, 'bad_host'],
    ['an IPv4 octet above 255', `https://192.168.1.256:8444/#${TOKEN}`, 'bad_host'],
    ['a user name in the address', `https://evil@192.168.1.20:8444/#${TOKEN}`, 'bad_host'],
    ['no port', `https://192.168.1.20/#${TOKEN}`, 'bad_port'],
    ['port 0', `https://192.168.1.20:0/#${TOKEN}`, 'bad_port'],
    ['a port above 65535', `https://192.168.1.20:65536/#${TOKEN}`, 'bad_port'],
    ['an extra path', `https://192.168.1.20:8444/other#${TOKEN}`, 'bad_path'],
    ['a query string', `https://192.168.1.20:8444/?x=1#${TOKEN}`, 'bad_path'],
    ['no token', 'https://192.168.1.20:8444/', 'bad_token'],
    ['a token shorter than 128 bits', 'https://192.168.1.20:8444/#short', 'bad_token'],
    ['a token with other characters', `https://192.168.1.20:8444/#${TOKEN.slice(0, 21)}!`, 'bad_token'],
    ['a token longer than the server accepts', `https://192.168.1.20:8444/#${'a'.repeat(129)}`, 'bad_token'],
    ['an empty string', '', 'not_https'],
  ])('refuses %s', (_name, text, reason) => {
    expect(parsePairingUrl(text)).toEqual({ ok: false, reason });
  });

  test('refuses anything that is not text', () => {
    expect(parsePairingUrl(undefined as unknown as string)).toEqual({ ok: false, reason: 'not_https' });
  });

  test('refuses an over-long input before looking at it', () => {
    expect(parsePairingUrl(`https://192.168.1.20:8444/#${'a'.repeat(400)}`)).toEqual({
      ok: false,
      reason: 'too_long',
    });
  });
});
