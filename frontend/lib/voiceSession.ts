/**
 * The meeting's voice session: a WebRTC connection to OpenAI's Realtime API that
 * transcribes the call and lets the model search the project mid-meeting.
 * (Not Supabase Realtime, which keeps the tabs' rows live: see useProjectRows.)
 */
import type { ContextItem } from "./contextQuery";
import type { AudioCapture } from "./meetingAudio";

export type RealtimeTranscriptEvent =
  | { type: "delta"; text: string }
  | { type: "completed"; text: string };

export type RealtimeConnection = {
  close: () => void;
};

export type ConnectRealtimeOptions = {
  audio: AudioCapture;
  token: string;
  briefingPrompt: string;
  queryContext: (query: string) => Promise<ContextItem[]>;
  onTranscript: (event: RealtimeTranscriptEvent) => void;
  onContextItems: (query: string, items: ContextItem[]) => void;
  onError: (error: Error) => void;
};

/** Takes over `options.audio`: it is released by `close()`, or if connecting fails. */
export async function connectRealtime(
  options: ConnectRealtimeOptions,
): Promise<RealtimeConnection> {
  const pc = new RTCPeerConnection();
  const close = () => {
    pc.close();
    options.audio.stop();
  };
  try {
    await connect(pc, options);
  } catch (error) {
    close();
    throw error;
  }
  return { close };
}

async function connect(pc: RTCPeerConnection, options: ConnectRealtimeOptions) {
  const dc = pc.createDataChannel("oai-events");

  for (const track of options.audio.stream.getAudioTracks()) {
    pc.addTrack(track, options.audio.stream);
  }

  pc.addEventListener("connectionstatechange", () => {
    if (pc.connectionState === "failed") {
      options.onError(new Error("Realtime peer connection failed"));
    }
  });

  dc.addEventListener("open", () => {
    dc.send(
      JSON.stringify({
        type: "session.update",
        session: {
          type: "realtime",
          model: "gpt-realtime",
          instructions: options.briefingPrompt,
          audio: {
            input: {
              transcription: {
                model: "gpt-4o-mini-transcribe",
                language: "en",
                prompt:
                  "Engineering meeting about frontend code, React Flow, repositories, Supabase, FastAPI, and Google Meet.",
              },
              turn_detection: {
                type: "server_vad",
                threshold: 0.5,
                prefix_padding_ms: 300,
                silence_duration_ms: 800,
              },
            },
          },
          tools: [
            {
              type: "function",
              name: "search_project_context",
              description:
                "Search this project's knowledge base for files, decisions, or threads relevant to the engineering topic currently being discussed.",
              parameters: {
                type: "object",
                properties: {
                  query: {
                    type: "string",
                    description:
                      "A concise search query for the current engineering topic.",
                  },
                },
                required: ["query"],
              },
            },
          ],
          tool_choice: "auto",
        },
      }),
    );
  });

  dc.addEventListener("message", async (event) => {
    try {
      const payload = JSON.parse(event.data as string) as {
        type?: string;
        delta?: string;
        transcript?: string;
        name?: string;
        arguments?: string;
        call_id?: string;
        error?: { message?: string; type?: string; code?: string };
      };

      if (payload.type === "error") {
        const errorMessage =
          payload.error?.message ?? payload.error?.type ?? "Realtime session error.";
        options.onError(new Error(errorMessage));
        return;
      }

      if (payload.type === "conversation.item.input_audio_transcription.delta") {
        options.onTranscript({ type: "delta", text: payload.delta ?? "" });
        return;
      }

      if (payload.type === "conversation.item.input_audio_transcription.completed") {
        options.onTranscript({ type: "completed", text: payload.transcript ?? "" });
        return;
      }

      if (
        payload.type === "response.function_call_arguments.done" &&
        payload.name === "search_project_context" &&
        payload.call_id
      ) {
        const args = JSON.parse(payload.arguments ?? "{}") as { query?: string };
        const query = args.query?.trim();
        if (!query) return;

        // "The search failed" and "nothing was found" must not look the same.
        let output: unknown;
        try {
          const items = await options.queryContext(query);
          options.onContextItems(query, items);
          output = items;
        } catch (error) {
          options.onError(error instanceof Error ? error : new Error(String(error)));
          output = { error: "The search failed. Don't conclude that nothing exists." };
        }

        dc.send(
          JSON.stringify({
            type: "conversation.item.create",
            item: {
              type: "function_call_output",
              call_id: payload.call_id,
              output: JSON.stringify(output),
            },
          }),
        );
        dc.send(JSON.stringify({ type: "response.create" }));
      }
    } catch (error) {
      options.onError(error instanceof Error ? error : new Error(String(error)));
    }
  });

  const offer = await pc.createOffer();
  await pc.setLocalDescription(offer);

  const sdpResponse = await fetch("https://api.openai.com/v1/realtime/calls", {
    method: "POST",
    headers: {
      authorization: `Bearer ${options.token}`,
      "content-type": "application/sdp",
    },
    body: offer.sdp,
  });

  if (!sdpResponse.ok) {
    throw new Error(
      `Realtime SDP exchange failed: ${sdpResponse.status} ${await sdpResponse.text()}`,
    );
  }

  const answer = await sdpResponse.text();
  await pc.setRemoteDescription({ type: "answer", sdp: answer });
}
