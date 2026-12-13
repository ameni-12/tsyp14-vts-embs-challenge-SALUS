// The first-run guide: its cards, and whether it was seen. "Seen" is kept in memory only (this
// app saves nothing on the phone), so the guide shows again after the app is closed.

export interface GuideCard {
  key: string;
  title: string;
  body: readonly string[];
}

export const GUIDE: readonly GuideCard[] = [
  {
    key: 'what',
    title: 'What SALUS does',
    body: [
      'SALUS watches for a medical emergency at the wheel: a heart problem, a seizure, or the driver no longer responding.',
      'The laptop in the car runs the driver monitoring system. This phone is its screen and its voice on the dashboard.',
    ],
  },
  {
    key: 'pair',
    title: 'Pairing with the laptop',
    body: [
      'Put the phone and the laptop on the same Wi-Fi.',
      'Open the Link tab and scan the QR code shown on the laptop. The Home screen then says "Connected".',
    ],
  },
  {
    key: 'place',
    title: 'Where to put the phone',
    body: [
      'In a dashboard holder, screen towards the driver, within easy reach and not blocking the view of the road.',
      'Keep it charging, sound on. Tap the wheel button to open driving mode.',
      'In driving mode just talk: SALUS hears when you start and answers when you stop. Tap the circle to interrupt it; "Mic on" turns listening off.',
    ],
  },
  {
    key: 'alert',
    title: 'If SALUS raises an alert',
    body: [
      'The phone buzzes and asks "ARE YOU OK?". Tap I\'M OK, or brake or steer.',
      'With no answer there is one last call. Then the car slows down and stops by itself, and the phone shows first-aid steps for the people who help.',
      'The phone cannot start or cancel a stop. Only the button on the console cancels it.',
    ],
  },
  {
    key: 'privacy',
    title: 'Your privacy',
    body: [
      'Nothing is saved on this phone. In an alert nothing leaves the phone except your answer.',
      'The laptop seals the event report for the emergency centre only.',
    ],
  },
];

let seen = false;

export const guideSeen = (): boolean => seen;
export const markGuideSeen = (): void => {
  seen = true;
};
/** For tests: as if the app had just been opened for the first time. */
export const forgetGuideSeen = (): void => {
  seen = false;
};
