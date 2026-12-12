/**
 * @jest-environment node
 *
 * Runs the app's link client against the real laptop server, over real TLS, from Node.
 * Skipped unless SALUS_PAIRING_URL is set. To run it:
 *
 *   1. on the laptop:   python -m cabinguard.hmi --demo        (prints the pairing address)
 *   2. in mobile/:      SALUS_PAIRING_URL='https://…/#…' \
 *                       NODE_EXTRA_CA_CERTS=<the laptop's certificate or CA, PEM> npm run test:live
 *
 * NODE_EXTRA_CA_CERTS plays the part of the Android build's trust anchor. Without it the
 * connection must fail, which SALUS_EXPECT=untrusted checks.
 */
import { DmsLink, type LinkSnapshot, type SocketLike } from '../../src/link/DmsLink';
import { parsePairingUrl } from '../../src/protocol/pairing';

const url = process.env.SALUS_PAIRING_URL;
const expectUntrusted = process.env.SALUS_EXPECT === 'untrusted';
const live = url ? describe : describe.skip;

type NodeWebSocket = new (url: string, options: { headers: Record<string, string> }) => SocketLike;
const openSocket = (wsUrl: string, origin: string): SocketLike =>
  new (WebSocket as unknown as NodeWebSocket)(wsUrl, { headers: { Origin: origin } });

function until(link: DmsLink, done: (s: LinkSnapshot) => boolean, ms: number): Promise<LinkSnapshot> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      unsubscribe();
      reject(new Error(`timed out; last snapshot ${JSON.stringify(link.getSnapshot())}`));
    }, ms);
    const check = () => {
      if (!done(link.getSnapshot())) return;
      clearTimeout(timer);
      unsubscribe();
      resolve(link.getSnapshot());
    };
    const unsubscribe = link.subscribe(check);
    check();
  });
}

live('against the real laptop server', () => {
  const parsed = parsePairingUrl(url ?? '');
  if (!parsed.ok) {
    // Reached without a URL only when the suite is skipped; with one, a bad URL must fail.
    test('SALUS_PAIRING_URL is a pairing address', () => expect(parsed).toEqual({ ok: true }));
    return;
  }
  const pairing = parsed.pairing;
  let link: DmsLink;

  beforeEach(() => {
    link = new DmsLink({ createSocket: openSocket });
  });
  afterEach(() => link.unpair());

  if (expectUntrusted) {
    test('never goes live when the certificate is not trusted', async () => {
      link.pair(pairing);
      await new Promise((resolve) => setTimeout(resolve, 2500));
      expect(link.getSnapshot().status).not.toBe('live');
      expect(link.getSnapshot().dms).toBeNull();
    });
    return;
  }

  if (process.env.SALUS_EXPECT === 'drop') {
    // Freeze or stop the laptop program while this runs; prints when the loss was noticed.
    test('notices that the laptop went silent', async () => {
      link.pair(pairing);
      await until(link, (s) => s.status === 'live', 8000);
      const snapshot = await until(link, (s) => s.status !== 'live', 60_000);
      console.log(`link reported ${snapshot.status} at ${Date.now()}`);
      expect(['lost', 'reconnecting']).toContain(snapshot.status);
    }, 70_000);
    return;
  }

  test('pairs over TLS and receives the DMS state', async () => {
    link.pair(pairing);
    const snapshot = await until(link, (s) => s.status === 'live' && s.dms !== null, 8000);
    expect(snapshot.rejectedFrames).toBe(0);
  }, 10_000);

  test('stays live on the laptop heartbeat for three seconds', async () => {
    link.pair(pairing);
    await until(link, (s) => s.status === 'live', 8000);
    const seen: string[] = [];
    const unsubscribe = link.subscribe(() => seen.push(link.getSnapshot().status));
    await new Promise((resolve) => setTimeout(resolve, 3000));
    unsubscribe();
    expect(seen.filter((status) => status !== 'live')).toEqual([]);
  }, 15_000);

  test('a wrong token is refused', async () => {
    link.pair({ ...pairing, token: 'x'.repeat(22) });
    await until(link, (s) => s.status === 'refused', 8000);
  }, 10_000);

  test('answers an alert of the demo cycle (needs --demo)', async () => {
    link.pair(pairing);
    await until(link, (s) => s.dms?.state === 'ALERT' || s.dms?.state === 'VERIFICATION', 60_000);
    expect(link.respond()).toBe(true);
    expect(link.respond()).toBe(false);
  }, 65_000);
});
