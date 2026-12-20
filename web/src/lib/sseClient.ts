import { apiFetch } from "@/api/client";
import type { StreamEvent } from "@/types/stream";

export interface SseClientOptions {
  /** Target SSE URL (may be dynamic to include latest query params on reconnect). */
  url: string | (() => string);
  /** Extra request headers (e.g. `authHeaders("GET")`). */
  headers?: () => Record<string, string>;
  /** Initial `Last-Event-ID` cursor when resuming an existing stream. */
  initialLastEventId?: string | null;
  /** Idle watchdog timeout in ms (server emits `: keepalive` every 15s). */
  idleTimeoutMs?: number;
  /** Base reconnect delay in ms (exponential backoff up to `reconnectMaxMs`). */
  reconnectBaseMs?: number;
  reconnectMaxMs?: number;
  /** Foreground resync threshold after tab becomes visible again. */
  visibilityResyncMs?: number;
  onOpen?: () => void;
  onEvent: (event: StreamEvent) => void;
  /**
   * Called when the HTTP handshake returns a non-2xx status (e.g. 401/403/404).
   * Return `true` to stop automatic reconnection.
   */
  onStatusError?: (status: number, body: unknown) => boolean | void;
  onReconnecting?: (attempt: number) => void;
  onClose?: () => void;
}

export interface SseClientHandle {
  close: () => void;
  reconnectNow: () => void;
  lastEventId: () => string | null;
  isConnected: () => boolean;
}

const DEFAULT_IDLE_TIMEOUT_MS = 45_000;
const DEFAULT_RECONNECT_BASE_MS = 1_000;
const DEFAULT_RECONNECT_MAX_MS = 30_000;
const DEFAULT_VISIBILITY_RESYNC_MS = 20_000;

/**
 * Fetch-based SSE client (`fetch + ReadableStream`).
 *
 * Preferred over browser `EventSource` so we can pass custom auth headers,
 * inspect exact HTTP 401/403/404 error bodies, send `Last-Event-ID` across
 * reconnects, enforce an idle keepalive watchdog, and resync on tab resume.
 */
export function createSseClient(options: SseClientOptions): SseClientHandle {
  const idleTimeoutMs = options.idleTimeoutMs ?? DEFAULT_IDLE_TIMEOUT_MS;
  const reconnectBaseMs = options.reconnectBaseMs ?? DEFAULT_RECONNECT_BASE_MS;
  const reconnectMaxMs = options.reconnectMaxMs ?? DEFAULT_RECONNECT_MAX_MS;
  const visibilityResyncMs = options.visibilityResyncMs ?? DEFAULT_VISIBILITY_RESYNC_MS;

  let closed = false;
  let connected = false;
  let attempt = 0;
  let lastId: string | null = options.initialLastEventId ?? null;
  let lastActivityAt = 0;
  let hiddenAt: number | null = null;
  let controller: AbortController | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
  let idleTimer: ReturnType<typeof setTimeout> | undefined;

  function clearTimers() {
    if (reconnectTimer !== undefined) {
      clearTimeout(reconnectTimer);
      reconnectTimer = undefined;
    }
    if (idleTimer !== undefined) {
      clearTimeout(idleTimer);
      idleTimer = undefined;
    }
  }

  function armIdleWatchdog() {
    if (idleTimer !== undefined) clearTimeout(idleTimer);
    if (closed || idleTimeoutMs <= 0) return;
    idleTimer = setTimeout(() => {
      idleTimer = undefined;
      if (!closed && controller) {
        controller.abort();
      }
    }, idleTimeoutMs);
  }

  function scheduleReconnect() {
    if (closed) return;
    clearTimers();
    const delay = Math.min(reconnectBaseMs * 2 ** attempt, reconnectMaxMs);
    attempt += 1;
    options.onReconnecting?.(attempt);
    reconnectTimer = setTimeout(() => {
      reconnectTimer = undefined;
      if (!closed) void open();
    }, delay);
  }

  function handleVisibilityChange() {
    if (typeof document === "undefined" || closed) return;
    if (document.visibilityState === "hidden") {
      hiddenAt = Date.now();
      return;
    }
    const awayMs = hiddenAt !== null ? Date.now() - hiddenAt : 0;
    hiddenAt = null;
    if (awayMs >= visibilityResyncMs && Date.now() - lastActivityAt >= visibilityResyncMs) {
      reconnectNow();
    }
  }

  if (typeof document !== "undefined") {
    document.addEventListener("visibilitychange", handleVisibilityChange);
  }

  async function open() {
    if (closed) return;
    clearTimers();
    const ctrl = new AbortController();
    controller = ctrl;

    const targetUrl = typeof options.url === "function" ? options.url() : options.url;
    const extraHeaders = options.headers ? options.headers() : {};
    const headers: Record<string, string> = {
      Accept: "text/event-stream",
      ...extraHeaders,
    };
    if (lastId) {
      headers["Last-Event-ID"] = lastId;
    }

    try {
      const response = await apiFetch(targetUrl, {
        method: "GET",
        auth: false,
        headers,
        credentials: "same-origin",
        cache: "no-store",
        signal: ctrl.signal,
      });
      if (closed || controller !== ctrl) return;

      if (!response.ok) {
        const body = await response.json().catch(() => null);
        const shouldStop = options.onStatusError?.(response.status, body) === true;
        if (shouldStop || closed) {
          close();
          return;
        }
        scheduleReconnect();
        return;
      }

      connected = true;
      attempt = 0;
      lastActivityAt = Date.now();
      armIdleWatchdog();
      options.onOpen?.();

      const reader = response.body?.getReader();
      if (!reader) {
        connected = false;
        if (!closed) scheduleReconnect();
        return;
      }

      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let frameId: string | null = null;
      let dataLines: string[] = [];

      const flushFrame = () => {
        if (!dataLines.length) {
          frameId = null;
          return;
        }
        const raw = dataLines.join("\n");
        const nextId = frameId;
        frameId = null;
        dataLines = [];
        try {
          const parsed = JSON.parse(raw) as StreamEvent;
          if (parsed.type === "stream.snapshot") {
            const snapSeq = (parsed.payload as { snapshot_seq?: unknown })?.snapshot_seq;
            if (nextId && nextId !== "0") {
              lastId = nextId;
            } else if (typeof snapSeq === "number" && snapSeq > 0) {
              lastId = String(snapSeq);
            } else {
              // Snapshot with seq=0 resets cursor epoch (e.g. after server restart).
              lastId = null;
            }
          } else if (nextId && nextId !== "0") {
            lastId = nextId;
          } else if (typeof parsed.seq === "number" && parsed.seq > 0) {
            lastId = String(parsed.seq);
          }
          options.onEvent(parsed);
        } catch {
          // Ignore malformed frame rather than crashing the stream loop.
        }
      };

      try {
        while (!closed && controller === ctrl) {
          const { done, value } = await reader.read();
          if (done) break;
          lastActivityAt = Date.now();
          armIdleWatchdog();
          buffer += decoder.decode(value, { stream: true });
          let newlineIndex = buffer.indexOf("\n");
          while (newlineIndex >= 0) {
            const rawLine = buffer.slice(0, newlineIndex);
            const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
            buffer = buffer.slice(newlineIndex + 1);
            if (line === "") {
              flushFrame();
            } else if (!line.startsWith(":")) {
              if (line.startsWith("id:")) {
                frameId = line.slice(3).trim();
              } else if (line.startsWith("data:")) {
                const payload = line.slice(5);
                dataLines.push(payload.startsWith(" ") ? payload.slice(1) : payload);
              }
            }
            if (closed || controller !== ctrl) break;
            newlineIndex = buffer.indexOf("\n");
          }
        }
        // Flush any trailing complete frame on clean EOF.
        buffer += decoder.decode();
        if (buffer.trim() && !closed && controller === ctrl) {
          for (const rawLine of buffer.split("\n")) {
            const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
            if (line === "") flushFrame();
            else if (line.startsWith("id:")) frameId = line.slice(3).trim();
            else if (line.startsWith("data:")) {
              const payload = line.slice(5);
              dataLines.push(payload.startsWith(" ") ? payload.slice(1) : payload);
            }
          }
          flushFrame();
        }
      } finally {
        reader.releaseLock();
      }
    } catch {
      // Network drop or intentional abort — handled below.
    } finally {
      if (controller === ctrl) {
        controller = null;
        if (idleTimer !== undefined) {
          clearTimeout(idleTimer);
          idleTimer = undefined;
        }
        const wasConnected = connected;
        connected = false;
        if (wasConnected) options.onClose?.();
        if (!closed) {
          scheduleReconnect();
        }
      }
    }
  }

  function reconnectNow() {
    if (closed) return;
    clearTimers();
    attempt = 0;
    const prev = controller;
    controller = null;
    connected = false;
    prev?.abort();
    void open();
  }

  function close() {
    if (closed) return;
    closed = true;
    clearTimers();
    if (typeof document !== "undefined") {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
    }
    const prev = controller;
    controller = null;
    connected = false;
    prev?.abort();
  }

  void open();

  return {
    close,
    reconnectNow,
    lastEventId: () => lastId,
    isConnected: () => connected,
  };
}
