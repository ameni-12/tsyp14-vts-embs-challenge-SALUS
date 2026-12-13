// The phone microphone for hands-free talk: one recording per turn, with its level (metering)
// read every 100 ms by the turn detector. expo-audio works in Expo Go, so no native build is
// needed. Recording is allowed only while listening; playback switches it off again, so the
// iPhone speaker (not the earpiece) plays SALUS and silent mode never mutes an alert.

import {
  RecordingPresets,
  requestRecordingPermissionsAsync,
  setAudioModeAsync,
  useAudioRecorder,
} from 'expo-audio';
import { useMemo } from 'react';

import { voiceAudioMode } from './player';

export type MicStart = 'ok' | 'denied' | 'failed';

export interface Mic {
  start(): Promise<MicStart>;
  /** Stops and returns the file of what was recorded (null if nothing was). */
  stop(): Promise<string | null>;
  /** The current level in dBFS, or null when there is none. */
  level(): number | null;
}

const OPTIONS = { ...RecordingPresets.HIGH_QUALITY, isMeteringEnabled: true };

export function useExpoMic(): Mic {
  const recorder = useAudioRecorder(OPTIONS);
  return useMemo<Mic>(() => {
    let on = false;
    return {
      async start() {
        const permission = await requestRecordingPermissionsAsync().catch(() => ({ granted: false }));
        if (!permission.granted) return 'denied';
        try {
          await setAudioModeAsync(voiceAudioMode(true));
          await recorder.prepareToRecordAsync();
          recorder.record();
          on = true;
          return 'ok';
        } catch {
          setAudioModeAsync(voiceAudioMode(false)).catch(() => undefined);
          return 'failed';
        }
      },
      async stop() {
        const was = on;
        on = false;
        try {
          await recorder.stop();
        } catch {
          // was not recording
        }
        setAudioModeAsync(voiceAudioMode(false)).catch(() => undefined);
        return was ? recorder.uri : null;
      },
      level() {
        if (!on) return null;
        try {
          const metering = recorder.getStatus().metering;
          return typeof metering === 'number' && Number.isFinite(metering) ? metering : null;
        } catch {
          return null;
        }
      },
    };
  }, [recorder]);
}
