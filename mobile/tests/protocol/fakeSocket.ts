import type { SocketLike } from '../../src/link/DmsLink';

/** Stands in for the WebSocket: records what the link sends and lets a test play the laptop. */
export class FakeSocket implements SocketLike {
  sent: string[] = [];
  closedWith: number | undefined | null = null; // null: not closed by the link
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code?: number }) => void) | null = null;
  onerror: ((event: { message?: string }) => void) | null = null;

  constructor(
    readonly url: string,
    readonly origin: string,
  ) {}

  send(data: string): void {
    if (this.closedWith !== null) throw new Error('socket is closed');
    this.sent.push(data);
  }

  close(code?: number): void {
    this.closedWith = code;
  }

  // The laptop's side of the conversation.
  open(): void {
    this.onopen?.();
  }

  receive(frame: unknown): void {
    this.onmessage?.({ data: typeof frame === 'string' ? frame : JSON.stringify(frame) });
  }

  receiveRaw(data: unknown): void {
    this.onmessage?.({ data });
  }

  drop(code = 1006): void {
    this.onclose?.({ code });
  }

  fail(message: string): void {
    this.onerror?.({ message });
  }

  get sentFrames(): unknown[] {
    return this.sent.map((text) => JSON.parse(text));
  }
}

export const stateFrame = (state: string, extra: object = {}) => ({
  type: 'state',
  state,
  challenge_id: null,
  first_aid: null,
  lost_sensor: null,
  ...extra,
});
