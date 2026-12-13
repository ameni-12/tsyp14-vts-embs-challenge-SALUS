// Plays the bundled clips. Nothing is fetched, synthesised or recorded on the phone: every clip
// was made once on a computer (scripts/voice_clips.py) and ships inside the app.

import { type AudioMode, type AudioPlayer, type AudioSource, createAudioPlayer, setAudioModeAsync } from 'expo-audio';

import { CLIPS } from './clips.generated';
import type { VoiceLang } from './lines';

export interface VoiceOut {
  /** Plays the clip, cutting off any clip still playing. False when there is no clip yet. */
  say(line: string, lang: VoiceLang): boolean;
  /** Plays the assistant's reply from the laptop. Any later say() cuts it off. */
  playUrl(url: string, headers: Record<string, string>): boolean;
  stop(): void;
  /** True while a clip or a reply is playing (hands-free talk does not listen meanwhile). */
  isPlaying?(): boolean;
  release(): void;
}

/**
 * The whole audio mode, always sent in full: iOS treats every missing field as false, and
 * recording or ducking without playsInSilentMode is refused there (and silent mode would mute
 * the alerts). Recording is allowed only while the driver is talking to the assistant.
 */
export function voiceAudioMode(recording: boolean): AudioMode {
  return {
    playsInSilentMode: true,
    interruptionMode: 'duckOthers',
    interruptionModeAndroid: 'duckOthers',
    allowsRecording: recording,
    shouldPlayInBackground: false,
    shouldRouteThroughEarpiece: false,
  };
}

type ClipMap = Readonly<Record<string, Readonly<Record<string, number>>>>;

export function createVoiceOut(clips: ClipMap = CLIPS): VoiceOut {
  let player: AudioPlayer | null = null;
  let modeSet = false;

  const start = (source: AudioSource): boolean => {
    try {
      const p = ensurePlayer();
      p.pause();
      p.replace(source);
      p.seekTo(0).catch(() => undefined);
      p.play();
      return true;
    } catch {
      return false; // the screen, the vibration and the button do not depend on the voice
    }
  };

  const ensurePlayer = (): AudioPlayer => {
    if (!modeSet) {
      modeSet = true;
      // Speak even with the ringer off, lower other apps' sound meanwhile, never record.
      setAudioModeAsync(voiceAudioMode(false)).catch(() => undefined); // a phone that refuses still plays at its own settings
    }
    player ??= createAudioPlayer(null);
    return player;
  };

  return {
    say(line, lang) {
      const source = clips[line]?.[lang];
      return source === undefined ? false : start(source);
    },
    playUrl(url, headers) {
      return start({ uri: url, headers });
    },
    isPlaying() {
      try {
        return player?.playing === true;
      } catch {
        return false;
      }
    },
    stop() {
      try {
        player?.pause();
      } catch {
        // nothing to stop
      }
    },
    release() {
      try {
        player?.remove();
      } catch {
        // already gone
      }
      player = null;
    },
  };
}
