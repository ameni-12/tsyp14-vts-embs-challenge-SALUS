import { act, fireEvent, render, screen } from '@testing-library/react-native';

import App from '../App';
import { DmsLink } from '../src/link/DmsLink';
import { markGuideSeen } from '../src/state/guide';
import type { Pairing } from '../src/protocol/pairing';
import { FakeSocket, stateFrame } from './protocol/fakeSocket';

// The camera is native code; the scanner itself is tried on a phone, not here.
jest.mock('expo-camera', () => ({
  CameraView: () => null,
  useCameraPermissions: () => [{ granted: false }, jest.fn()],
}));

// Audio is native code too. No clip is bundled yet, so the voice never reaches the player here.
jest.mock('expo-audio', () => require('./voice/expoAudioMock').expoAudioMock());

const TOKEN = 'AbCdEfGhIjKlMnOpQrStUv';
const PAIRING: Pairing = {
  host: '192.168.1.20',
  port: 8444,
  token: TOKEN,
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};

let sockets: FakeSocket[];
let link: DmsLink;
const last = () => sockets[sockets.length - 1];

async function laptop(run: () => void): Promise<void> {
  await act(async () => {
    run();
  });
}

async function connect(): Promise<FakeSocket> {
  await laptop(() => {
    link.pair(PAIRING);
    last().open();
    last().receive({ type: 'paired' });
  });
  return last();
}

beforeEach(() => {
  markGuideSeen(); // the first-run guide has its own tests (tests/screens.test.tsx)
  jest.useFakeTimers();
  sockets = [];
  link = new DmsLink({
    createSocket: (url, origin) => {
      const socket = new FakeSocket(url, origin);
      sockets.push(socket);
      return socket;
    },
    now: () => jest.now(),
  });
});

afterEach(() => {
  link.unpair();
  jest.useRealTimers();
});

describe('app skeleton', () => {
  test('starts on the home screen and says it is not paired', async () => {
    await render(<App link={link} />);
    expect(screen.getByText('Not paired')).toBeOnTheScreen();
    expect(screen.getByText('DMS state')).toBeOnTheScreen();
  });

  test('has a wheel button that enters driving mode', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Enter driving mode'));
    expect(screen.getByText('Exit driving mode')).toBeOnTheScreen();
  });

  test('driving mode has one area for the voice agent', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Enter driving mode'));
    expect(screen.getAllByTestId('voice-agent-slot')).toHaveLength(1);
  });

  test('leaving driving mode returns to the home screen', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Enter driving mode'));
    await fireEvent.press(screen.getByText('Exit driving mode'));
    expect(screen.getByText('DMS state')).toBeOnTheScreen();
  });
});

describe('home screen', () => {
  test('shows the connection and what the DMS reports', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('MONITORING')));
    expect(screen.getByText('Connected to the laptop (192.168.1.20)')).toBeOnTheScreen();
    expect(screen.getByText('Monitoring')).toBeOnTheScreen();
  });

  test('marks the last report as not live within about a second of silence', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('MONITORING')));
    await laptop(() => jest.advanceTimersByTime(1200));
    expect(screen.getByText('Connection lost')).toBeOnTheScreen();
    expect(screen.getByText('Monitoring (last report, not live)')).toBeOnTheScreen();
  });

  test('says that heart rate and signal quality are not sent on this link', async () => {
    await render(<App link={link} />);
    expect(screen.getAllByText('Not sent by the laptop on this link')).toHaveLength(2);
  });
});

describe('driving mode', () => {
  test('an alert opens driving mode by itself and shows the prompt with its countdown', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('MONITORING')));
    await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 3 })));
    expect(screen.getByText('ARE YOU OK?')).toBeOnTheScreen();
    expect(screen.getByText('1.5 s')).toBeOnTheScreen();
  });

  test('the countdown runs down while the alert lasts', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('MONITORING')));
    await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 3 })));
    for (let step = 0; step < 2; step++) {
      await laptop(() => {
        jest.advanceTimersByTime(250);
        socket.receive({ type: 'hb' });
      });
    }
    expect(screen.getByText('1.0 s')).toBeOnTheScreen();
  });

  test('"I\'m OK" sends the response for the current challenge and confirms it', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('VERIFICATION', { challenge_id: 9 })));
    await fireEvent.press(screen.getByLabelText("I'm OK"));
    expect(socket.sentFrames).toContainEqual({ type: 'response', challenge_id: 9 });
    expect(screen.getByText('Answer sent to the laptop')).toBeOnTheScreen();
    expect(screen.queryByLabelText("I'm OK")).toBeNull();
  });

  test('while the car is stopping there is no button, only the way to cancel', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('DECELERATING')));
    expect(screen.getByText('THE CAR IS STOPPING')).toBeOnTheScreen();
    expect(screen.queryByLabelText("I'm OK")).toBeNull();
  });

  test('once stopped it shows the first-aid card', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('STOPPED', { first_aid: 'C2_SEIZURE' })));
    expect(screen.getByText('Possible seizure')).toBeOnTheScreen();
    expect(screen.getByText(/Do not hold them down/)).toBeOnTheScreen();
  });

  test('a lost link replaces the prompt with a banner and removes the button', async () => {
    await render(<App link={link} />);
    const socket = await connect();
    await laptop(() => socket.receive(stateFrame('ALERT', { challenge_id: 3 })));
    await laptop(() => jest.advanceTimersByTime(1200));
    expect(screen.getByText('CONNECTION LOST. This screen is not live.')).toBeOnTheScreen();
    expect(screen.queryByText('ARE YOU OK?')).toBeNull();
    expect(screen.queryByLabelText("I'm OK")).toBeNull();
  });
});

describe('link screen', () => {
  test('a pasted pairing address starts the connection', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Link'));
    await fireEvent.changeText(
      screen.getByLabelText('Pairing address'),
      `https://192.168.1.20:8444/#${TOKEN}`,
    );
    await fireEvent.press(screen.getByText('Connect'));
    expect(last().url).toBe('wss://192.168.1.20:8444/ws');
  });

  test('an address that is not a pairing address is refused with a reason', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Link'));
    await fireEvent.changeText(screen.getByLabelText('Pairing address'), 'http://example.com');
    await fireEvent.press(screen.getByText('Connect'));
    expect(sockets).toHaveLength(0);
    expect(screen.getByText(/must start with https/)).toBeOnTheScreen();
  });

  test('says what is stored on the phone', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Link'));
    expect(screen.getByText(/Nothing is saved on this phone/)).toBeOnTheScreen();
  });

  test('unpair closes the link', async () => {
    await render(<App link={link} />);
    await connect();
    await fireEvent.press(screen.getByLabelText('Link'));
    await fireEvent.press(screen.getByText('Unpair'));
    expect(link.getSnapshot().status).toBe('unpaired');
  });
});
