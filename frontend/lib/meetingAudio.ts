export class MeetingAudioError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "MeetingAudioError";
  }
}

/** Audio to listen to. `stop` releases everything that was opened to get it. */
export type AudioCapture = {
  stream: MediaStream;
  stop: () => void;
};

export async function captureMic(): Promise<AudioCapture> {
  const mic = await navigator.mediaDevices.getUserMedia({ audio: true });
  return { stream: mic, stop: () => stopTracks(mic) };
}

/** A browser tab's audio mixed with the microphone. */
export async function captureMeetingAudio(): Promise<AudioCapture> {
  if (typeof navigator === "undefined" || !navigator.mediaDevices) {
    throw new MeetingAudioError("MEDIA_DEVICES_UNAVAILABLE");
  }

  const display = await navigator.mediaDevices.getDisplayMedia({
    video: { displaySurface: "browser" },
    audio: { echoCancellation: false, noiseSuppression: false },
  });

  display.getVideoTracks().forEach((track) => {
    track.stop();
    display.removeTrack(track);
  });

  if (display.getAudioTracks().length === 0) {
    throw new MeetingAudioError("TAB_AUDIO_MISSING");
  }

  let mic: MediaStream;
  try {
    mic = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch (error) {
    stopTracks(display);
    throw error;
  }
  const AudioContextCtor = window.AudioContext || window.webkitAudioContext;
  const ctx = new AudioContextCtor();
  const dest = ctx.createMediaStreamDestination();

  ctx.createMediaStreamSource(display).connect(dest);
  ctx.createMediaStreamSource(mic).connect(dest);

  return {
    stream: dest.stream,
    // Stopping the mixed stream alone would leave the tab and the mic recording.
    stop: () => {
      [display, mic, dest.stream].forEach(stopTracks);
      void ctx.close();
    },
  };
}

function stopTracks(stream: MediaStream) {
  stream.getTracks().forEach((track) => track.stop());
}

declare global {
  interface Window {
    webkitAudioContext?: typeof AudioContext;
  }
}
