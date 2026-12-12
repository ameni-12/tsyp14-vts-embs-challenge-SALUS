// Gives the screens the one link to the laptop and its current snapshot.

import { createContext, type ReactNode, useContext, useEffect, useState, useSyncExternalStore } from 'react';

import { DmsLink, type LinkSnapshot, type SocketLike } from './DmsLink';

// React Native's WebSocket checks the laptop's TLS certificate against the trust anchors of
// the Android build (see the certificate notes in the final report); nothing here relaxes that.
// The Origin header is set to the laptop's own https address, which is what it accepts.
// (The third constructor argument is React Native's own; the browser typings do not know it.)
type NativeWebSocket = new (
  url: string,
  protocols: undefined,
  options: { headers: Record<string, string> },
) => SocketLike;

function openSocket(url: string, origin: string): SocketLike {
  const Socket = WebSocket as unknown as NativeWebSocket;
  return new Socket(url, undefined, { headers: { Origin: origin } });
}

let appLink: DmsLink | null = null;
function defaultLink(): DmsLink {
  appLink ??= new DmsLink({ createSocket: openSocket });
  return appLink;
}

const LinkContext = createContext<DmsLink | null>(null);

export function LinkProvider({ link, children }: { link?: DmsLink; children: ReactNode }) {
  return <LinkContext.Provider value={link ?? defaultLink()}>{children}</LinkContext.Provider>;
}

export function useLink(): DmsLink {
  const link = useContext(LinkContext);
  if (link === null) throw new Error('useLink needs a LinkProvider above it');
  return link;
}

export function useLinkSnapshot(): LinkSnapshot {
  const link = useLink();
  return useSyncExternalStore(link.subscribe, link.getSnapshot, link.getSnapshot);
}

/** The link's clock, re-read every `everyMs` while `running` (for the countdown). */
export function useLinkClock(running: boolean, everyMs = 100): number {
  const link = useLink();
  const [, setTick] = useState(0);
  useEffect(() => {
    if (!running) return undefined;
    const timer = setInterval(() => setTick((tick) => tick + 1), everyMs);
    return () => clearInterval(timer);
  }, [running, everyMs]);
  return link.now();
}
