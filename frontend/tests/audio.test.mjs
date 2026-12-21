// Stopping the listener must release the microphone and the shared tab.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";
import { captureMeetingAudio } from "../lib/meetingAudio.ts";
import { connectRealtime } from "../lib/voiceSession.ts";

let live, contextsOpen, micAllowed;

function stream(kinds) {
  let tracks = kinds.map((kind) => {
    const track = { kind, stop: () => live.delete(track) };
    live.add(track);
    return track;
  });
  return {
    getTracks: () => tracks,
    getAudioTracks: () => tracks.filter((t) => t.kind === "audio"),
    getVideoTracks: () => tracks.filter((t) => t.kind === "video"),
    removeTrack: (t) => void (tracks = tracks.filter((x) => x !== t)),
  };
}

beforeEach(() => {
  live = new Set();
  contextsOpen = 0;
  micAllowed = true;
  const mediaDevices = {
    getDisplayMedia: async () => stream(["video", "audio"]),
    getUserMedia: async () => {
      if (!micAllowed) throw new Error("denied");
      return stream(["audio"]);
    },
  };
  Object.defineProperty(globalThis, "navigator", { value: { mediaDevices }, configurable: true });
  globalThis.window = {
    AudioContext: class {
      constructor() { contextsOpen++; }
      createMediaStreamDestination() { return { stream: stream(["audio"]) }; }
      createMediaStreamSource() { return { connect() {} }; }
      async close() { contextsOpen--; }
    },
  };
  globalThis.RTCPeerConnection = class {
    channel = { sent: [], on: {}, addEventListener(t, f) { this.on[t] = f; }, send(m) { this.sent.push(JSON.parse(m)); } };
    constructor() { globalThis.peer = this; }
    createDataChannel() { return this.channel; }
    addTrack() {}
    addEventListener() {}
    async createOffer() { return { sdp: "offer" }; }
    async setLocalDescription() {}
    async setRemoteDescription() {}
    close() { this.closed = true; }
  };
  globalThis.fetch = async () => new Response("answer");
});

const options = (audio, extra = {}) => ({
  audio, token: "t", briefingPrompt: "", queryContext: async () => [],
  onTranscript() {}, onContextItems() {}, onError() {}, ...extra,
});

test("closing releases the tab, the mic and the mixer", async () => {
  const connection = await connectRealtime(options(await captureMeetingAudio()));
  assert.equal(live.size, 3); // tab, mic, mixed
  connection.close();
  assert.equal(live.size, 0);
  assert.equal(contextsOpen, 0);
  assert.ok(globalThis.peer.closed);
});

test("a failed connection releases them too", async () => {
  globalThis.fetch = async () => new Response("no", { status: 500 });
  await assert.rejects(connectRealtime(options(await captureMeetingAudio())), /500/);
  assert.equal(live.size, 0);
});

test("refusing the mic releases the tab", async () => {
  micAllowed = false;
  await assert.rejects(captureMeetingAudio(), /denied/);
  assert.equal(live.size, 0);
});

test("the model is told when a search fails", async () => {
  const errors = [];
  await connectRealtime(options(await captureMeetingAudio(), {
    queryContext: async () => { throw new Error("503"); },
    onError: (e) => errors.push(e.message),
  }));
  await globalThis.peer.channel.on.message({ data: JSON.stringify({
    type: "response.function_call_arguments.done", name: "search_project_context",
    call_id: "c", arguments: '{"query":"auth"}',
  }) });
  assert.deepEqual(errors, ["503"]);
  assert.match(globalThis.peer.channel.sent[0].item.output, /search failed/);
});
