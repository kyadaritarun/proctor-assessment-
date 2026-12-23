import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { EventSyncQueue, type QueuedEvent } from "./syncQueue";

function makeEvent(id: string): QueuedEvent {
  return {
    id,
    signal: "look_away",
    level: "flag",
    message: "Look at screen",
    detail: `Event ${id}`,
    at: 100,
    wall: 1_700_000_000_000,
  };
}

describe("offline event sync queue", () => {
  const originalDesc = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const store = new Map<string, string>();

  beforeEach(() => {
    store.clear();
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      value: {
        getItem: (key: string) => store.get(key) ?? null,
        setItem: (key: string, value: string) => {
          store.set(key, value);
        },
        removeItem: (key: string) => {
          store.delete(key);
        },
      },
    });
  });

  afterEach(() => {
    if (originalDesc) {
      Object.defineProperty(globalThis, "localStorage", originalDesc);
    }
  });

  it("deduplicates queued events, persists across instances, and retries failed flushes", async () => {
    const q1 = new EventSyncQueue("PA-TEST01");
    q1.enqueue(makeEvent("e1"));
    q1.enqueue(makeEvent("e1"));
    q1.enqueue(makeEvent("e2"));
    q1.enqueue(makeEvent("e3"));
    expect(q1.pendingCount()).toBe(3);

    const reloaded = new EventSyncQueue("PA-TEST01");
    expect(reloaded.pendingCount()).toBe(3);

    const delivered: string[] = [];
    const sentFirst = await reloaded.flush(async (ev) => {
      if (ev.id === "e2") throw new Error("network down");
      delivered.push(ev.id);
    });
    expect(sentFirst).toBe(1);
    expect(delivered).toEqual(["e1"]);
    expect(reloaded.pendingCount()).toBe(2);

    const sentRetry = await reloaded.flush(async (ev) => {
      delivered.push(ev.id);
    });
    expect(sentRetry).toBe(2);
    expect(delivered).toEqual(["e1", "e2", "e3"]);
    expect(reloaded.pendingCount()).toBe(0);
    expect(store.size).toBe(0);
  });
});
