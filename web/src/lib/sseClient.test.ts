import { afterEach, describe, expect, it, vi } from "vitest";
import { createSseClient } from "@/lib/sseClient";
import type { StreamEvent } from "@/types/stream";

afterEach(() => {
  vi.restoreAllMocks();
});

describe("createSseClient", () => {
  it("handles CRLF boundaries split across consecutive chunks without dropping frames", async () => {
    const encoder = new TextEncoder();
    const chunks = [
      "id: 7\r",
      '\ndata: {"type":"stream.event","seq":7,"payload":{"text":"hello"}}\r',
      "\n\r",
      "\n",
      "id: 8\r\n",
      'data: {"type":"stream.event","seq":8,"payload":{"text":"world"}}\r\n\r\n',
    ];
    let index = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        if (index < chunks.length) {
          controller.enqueue(encoder.encode(chunks[index++]));
        } else {
          controller.close();
        }
      },
    });

    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      new Response(stream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    const events: StreamEvent[] = [];
    let resolveDone!: () => void;
    const done = new Promise<void>((resolve) => {
      resolveDone = resolve;
    });

    const client = createSseClient({
      url: "/api/sessions/s1/stream",
      reconnectBaseMs: 60_000,
      onEvent(ev) {
        events.push(ev);
        if (events.length === 2) resolveDone();
      },
    });

    await done;
    expect(events).toHaveLength(2);
    expect(events[0].seq).toBe(7);
    expect(events[1].seq).toBe(8);
    expect(client.lastEventId()).toBe("8");
    client.close();
  });
});
