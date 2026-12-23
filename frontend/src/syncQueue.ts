export interface QueuedEvent {
  id: string;
  signal: string;
  level: string;
  message: string;
  detail: string;
  at: number;
  wall: number;
  shot?: string;
}

const KEY_PREFIX = "pa-pending-events-";

function readStorage(key: string): QueuedEvent[] {
  if (typeof localStorage === "undefined") return [];
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw) as QueuedEvent[]) : [];
  } catch {
    return [];
  }
}

function writeStorage(key: string, items: QueuedEvent[]): void {
  if (typeof localStorage === "undefined") return;
  try {
    if (items.length === 0) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(items.slice(-40)));
  } catch {
    // Ignore storage quota errors while keeping in-memory retry.
  }
}

export class EventSyncQueue {
  private items: QueuedEvent[] = [];

  constructor(private readonly attemptId: string) {
    this.items = readStorage(`${KEY_PREFIX}${attemptId}`);
  }

  enqueue(event: QueuedEvent): void {
    if (this.items.some((item) => item.id === event.id)) return;
    this.items.push(event);
    writeStorage(`${KEY_PREFIX}${this.attemptId}`, this.items);
  }

  pendingCount(): number {
    return this.items.length;
  }

  clear(): void {
    this.items = [];
    writeStorage(`${KEY_PREFIX}${this.attemptId}`, []);
  }

  async flush(sender: (event: QueuedEvent) => Promise<unknown>): Promise<number> {
    if (this.items.length === 0) return 0;
    const remaining: QueuedEvent[] = [];
    let sent = 0;
    for (let i = 0; i < this.items.length; i += 1) {
      const current = this.items[i];
      try {
        await sender(current);
        sent += 1;
      } catch {
        remaining.push(current, ...this.items.slice(i + 1));
        break;
      }
    }
    this.items = remaining;
    writeStorage(`${KEY_PREFIX}${this.attemptId}`, this.items);
    return sent;
  }
}
