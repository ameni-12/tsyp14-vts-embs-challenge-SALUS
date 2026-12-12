// Pairing address, as printed by the laptop (hmi/tls.py pairing_url):
//   https://<ip address>:<port>/#<token>
// The token is a 128-bit secret made at each start of the laptop program. It is kept in memory
// only (see link/DmsLink.ts): closing the app forgets it and the QR code must be scanned again.

export interface Pairing {
  host: string; // IPv4 literal, bracketed IPv6 literal, or "localhost"
  port: number;
  token: string;
  wsUrl: string;
  origin: string; // the laptop only accepts sockets whose Origin is its own https address
}

export type PairingError =
  | 'too_long'
  | 'not_https'
  | 'bad_host'
  | 'bad_port'
  | 'bad_path'
  | 'bad_token';

export type PairingResult = { ok: true; pairing: Pairing } | { ok: false; reason: PairingError };

const MAX_URL_CHARS = 256;
const TOKEN_RE = /^[A-Za-z0-9_-]{22,128}$/; // same rule as the web page and schema.py
const IPV4_RE = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})$/;
const IPV6_RE = /^\[[0-9A-Fa-f:.]{2,45}\]$/;
const PORT_RE = /^\d{1,5}$/;

// DNS names are refused, as the laptop does for the Origin header: a name could be pointed at
// another machine, an address literal cannot.
function hostAllowed(host: string): boolean {
  if (host === 'localhost') return true;
  if (IPV6_RE.test(host)) return host.includes(':');
  const v4 = IPV4_RE.exec(host);
  return v4 !== null && v4.slice(1).every((octet) => Number(octet) <= 255);
}

const fail = (reason: PairingError): PairingResult => ({ ok: false, reason });

export function parsePairingUrl(text: string): PairingResult {
  if (typeof text !== 'string') return fail('not_https');
  const url = text.trim();
  if (url.length > MAX_URL_CHARS) return fail('too_long');
  if (!url.startsWith('https://')) return fail('not_https');

  const rest = url.slice('https://'.length);
  const hashAt = rest.indexOf('#');
  const beforeHash = hashAt === -1 ? rest : rest.slice(0, hashAt);
  const token = hashAt === -1 ? '' : rest.slice(hashAt + 1);
  const slashAt = beforeHash.indexOf('/');
  const authority = slashAt === -1 ? beforeHash : beforeHash.slice(0, slashAt);
  const path = slashAt === -1 ? '' : beforeHash.slice(slashAt);

  const portAt = authority.startsWith('[') ? authority.indexOf(']:') + 1 : authority.lastIndexOf(':');
  const host = portAt > 0 ? authority.slice(0, portAt) : authority;
  const portText = portAt > 0 ? authority.slice(portAt + 1) : '';
  if (!hostAllowed(host)) return fail('bad_host');
  const port = PORT_RE.test(portText) ? Number(portText) : 0;
  if (port < 1 || port > 65535) return fail('bad_port');
  if (path !== '/') return fail('bad_path');
  if (!TOKEN_RE.test(token)) return fail('bad_token');

  return {
    ok: true,
    pairing: {
      host,
      port,
      token,
      wsUrl: `wss://${host}:${port}/ws`,
      origin: `https://${host}:${port}`,
    },
  };
}
