import { act, fireEvent, render, screen } from '@testing-library/react-native';

import App from '../App';
import { DmsLink } from '../src/link/DmsLink';
import { FIRST_AID } from '../src/state/firstAid';
import { forgetGuideSeen, GUIDE, guideSeen, markGuideSeen } from '../src/state/guide';
import { PREVIEW_END_MS } from '../src/state/preview';
import { FakeSocket, stateFrame } from './protocol/fakeSocket';

jest.mock('expo-camera', () => ({
  CameraView: () => null,
  useCameraPermissions: () => [{ granted: false }, jest.fn()],
}));
jest.mock('expo-audio', () => require('./voice/expoAudioMock').expoAudioMock());

const PAIRING = {
  host: '192.168.1.20',
  port: 8444,
  token: 'AbCdEfGhIjKlMnOpQrStUv',
  wsUrl: 'wss://192.168.1.20:8444/ws',
  origin: 'https://192.168.1.20:8444',
};

let sockets: FakeSocket[];
let link: DmsLink;

async function later(run: () => void): Promise<void> {
  await act(async () => {
    run();
  });
}

beforeEach(() => {
  markGuideSeen();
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

describe('first-run guide', () => {
  test('opens by itself on the first start and walks through every card', async () => {
    forgetGuideSeen();
    await render(<App link={link} />);
    for (const [index, card] of GUIDE.entries()) {
      expect(screen.getByText(card.title)).toBeOnTheScreen();
      expect(screen.getByLabelText(`Step ${index + 1} of ${GUIDE.length}`)).toBeOnTheScreen();
      if (index < GUIDE.length - 1) await fireEvent.press(screen.getByText('Next'));
    }
    await fireEvent.press(screen.getByText('Back'));
    expect(screen.getByText(GUIDE[GUIDE.length - 2].title)).toBeOnTheScreen();
    await fireEvent.press(screen.getByText('Next'));
    await fireEvent.press(screen.getByText('Start using SALUS'));
    expect(screen.queryByText(GUIDE[0].title)).toBeNull();
    expect(guideSeen()).toBe(true);
  });

  test('skip closes it and it stays closed; "How it works" opens it again', async () => {
    forgetGuideSeen();
    await render(<App link={link} />);
    await fireEvent.press(screen.getByLabelText('Skip the guide'));
    expect(screen.queryByText(GUIDE[0].title)).toBeNull();
    await fireEvent.press(screen.getByText('How it works'));
    expect(screen.getByText(GUIDE[0].title)).toBeOnTheScreen();
  });

  test('is not shown again once seen', async () => {
    await render(<App link={link} />);
    expect(screen.queryByText(GUIDE[0].title)).toBeNull();
  });

  test('explains privacy: only the answer leaves the phone in an alert', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByText('How it works'));
    for (let step = 1; step < GUIDE.length; step++) await fireEvent.press(screen.getByText('Next'));
    expect(screen.getByText(/nothing leaves the phone except your answer/)).toBeOnTheScreen();
    expect(screen.getByText(/emergency centre only/)).toBeOnTheScreen();
  });
});

describe('home screen', () => {
  test('lists what SALUS watches and the quick actions', async () => {
    await render(<App link={link} />);
    for (const name of ['Grip pulse', 'Wheel motion', 'Seat-belt ECG & breathing', 'Driver camera', 'Car controls']) {
      expect(screen.getByText(name)).toBeOnTheScreen();
    }
    expect(screen.getByLabelText('Link status OFF')).toBeOnTheScreen();
    await fireEvent.press(screen.getByText('Open driving mode'));
    expect(screen.getByText('Exit driving mode')).toBeOnTheScreen();
  });

  test('shows the link as live with its host once paired', async () => {
    await render(<App link={link} />);
    await later(() => {
      link.pair(PAIRING);
      sockets[0].open();
      sockets[0].receive({ type: 'paired' });
      sockets[0].receive(stateFrame('MONITORING'));
    });
    expect(screen.getByLabelText('Link status LIVE')).toBeOnTheScreen();
    expect(screen.getByText('Connected to the laptop (192.168.1.20)')).toBeOnTheScreen();
  });
});

describe('first-aid library', () => {
  test('shows every class card with its code, without any alert', async () => {
    await render(<App link={link} />);
    await fireEvent.press(screen.getByText('First-aid cards'));
    for (const code of ['C1 · CARDIAC', 'C2 · SEIZURE', 'C3 · UNCERTAIN']) expect(screen.getByText(code)).toBeOnTheScreen();
    for (const card of Object.values(FIRST_AID)) {
      expect(screen.getByText(card.title)).toBeOnTheScreen();
      for (const step of card.steps) expect(screen.getAllByText(step).length).toBeGreaterThan(0);
    }
    await fireEvent.press(screen.getByLabelText('Back to Home'));
    expect(screen.getByText('DMS state')).toBeOnTheScreen();
  });
});

describe('preview the alert', () => {
  async function openPreview() {
    await fireEvent.press(screen.getByText('Preview the alert'));
    expect(screen.getByText('PREVIEW — not connected')).toBeOnTheScreen();
  }

  test('plays the whole timeline to the cardiac card without opening a connection', async () => {
    const respond = jest.spyOn(link, 'respond');
    await render(<App link={link} />);
    await openPreview();
    await later(() => jest.advanceTimersByTime(5100));
    expect(screen.getByText('ARE YOU OK?')).toBeOnTheScreen();
    await later(() => jest.advanceTimersByTime(PREVIEW_END_MS));
    expect(screen.getByText('THE CAR HAS STOPPED')).toBeOnTheScreen();
    expect(screen.getByText('Possible heart problem')).toBeOnTheScreen();
    expect(screen.getByText('Replay')).toBeOnTheScreen();
    expect(sockets).toHaveLength(0);
    expect(respond).not.toHaveBeenCalled();
    expect(link.getSnapshot().status).toBe('unpaired');
  });

  test('"I\'m OK" in the preview sends nothing, even while paired', async () => {
    const respond = jest.spyOn(link, 'respond');
    const respondByVoice = jest.spyOn(link, 'respondByVoice');
    await render(<App link={link} />);
    await later(() => {
      link.pair(PAIRING);
      sockets[0].open();
      sockets[0].receive({ type: 'paired' });
      sockets[0].receive(stateFrame('MONITORING'));
    });
    const sentBefore = sockets[0].sent.length;
    await openPreview();
    for (let tick = 0; tick < 51; tick++) {
      await later(() => {
        jest.advanceTimersByTime(100);
        sockets[0].receive({ type: 'hb' });
      });
    }
    await fireEvent.press(screen.getByLabelText("I'm OK"));
    expect(screen.getByText('Answer noted (preview: nothing sent)')).toBeOnTheScreen();
    expect(respond).not.toHaveBeenCalled();
    expect(respondByVoice).not.toHaveBeenCalled();
    const sent = sockets[0].sent.slice(sentBefore).map((frame) => JSON.parse(frame).type);
    expect(sent.every((type) => type === 'ping')).toBe(true);
  });

  test('a real alert closes the preview and opens driving mode', async () => {
    await render(<App link={link} />);
    await later(() => {
      link.pair(PAIRING);
      sockets[0].open();
      sockets[0].receive({ type: 'paired' });
      sockets[0].receive(stateFrame('MONITORING'));
    });
    await openPreview();
    await later(() => sockets[0].receive(stateFrame('ALERT', { challenge_id: 4 })));
    expect(screen.queryByText('PREVIEW — not connected')).toBeNull();
    expect(screen.getByText('Exit driving mode')).toBeOnTheScreen();
    expect(screen.getByText('ARE YOU OK?')).toBeOnTheScreen();
  });

  test('close preview returns to Home', async () => {
    await render(<App link={link} />);
    await openPreview();
    await fireEvent.press(screen.getByText('Close preview'));
    expect(screen.queryByText('PREVIEW — not connected')).toBeNull();
    expect(screen.getByText('DMS state')).toBeOnTheScreen();
  });
});
