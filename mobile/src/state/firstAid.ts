// First-aid cards shown once the car has stopped. Same wording as the laptop's phone page
// (src/cabinguard/hmi/static/app.js), shortened from St John Ambulance (UK) first-aid advice:
//   CPR:               https://www.sja.org.uk/first-aid-advice/cpr/
//   Seizures:          https://www.sja.org.uk/first-aid-advice/seizure/
//   Recovery position: https://www.sja.org.uk/first-aid-advice/recovery-position/
// Emergency number for Tunisia (190 SAMU) as on that page.
// NEEDS REVIEW BY A CLINICIAN before any use beyond the prototype demonstration.

import type { FirstAidKind } from '../protocol/messages';

export interface FirstAidCard {
  title: string;
  steps: readonly string[];
}

export const FIRST_AID: Record<Exclude<FirstAidKind, 'C0_NORMAL'>, FirstAidCard> = {
  C1_CARDIAC: {
    title: 'Possible heart problem',
    steps: [
      'Call 190 now. Put the phone on speaker.',
      'If they are not breathing normally, lay them on their back on a firm surface.',
      'Push hard and fast in the centre of the chest: 5 to 6 cm deep, 100 to 120 a minute.',
      'Do not stop until help arrives or they start breathing normally.',
    ],
  },
  C2_SEIZURE: {
    title: 'Possible seizure',
    steps: [
      'Protect the head: put something soft under it. Loosen tight clothing at the neck.',
      'Do not hold them down. Do not put anything in their mouth.',
      'When the jerking stops, check breathing. If breathing, put them in the recovery position.',
      'Call 190. Note how long the seizure lasted.',
    ],
  },
  C3_UNCERTAIN: {
    title: 'Driver unwell',
    steps: [
      'Call 190 now. Put the phone on speaker.',
      'Check breathing: look, listen and feel for up to 10 seconds.',
      'Not breathing normally: push hard and fast in the centre of the chest, 100 to 120 a minute.',
      'Breathing: put them in the recovery position and keep checking until help arrives.',
    ],
  },
};

export const AID_SOURCE =
  'Adapted from St John Ambulance first-aid advice. Not reviewed by a clinician.';

/** The card for a class; the general card when the class is absent or not a medical one. */
export function firstAidCard(kind: FirstAidKind | null): FirstAidCard {
  return kind !== null && kind !== 'C0_NORMAL' ? FIRST_AID[kind] : FIRST_AID.C3_UNCERTAIN;
}
