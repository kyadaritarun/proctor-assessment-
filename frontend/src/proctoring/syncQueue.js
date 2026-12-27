const KEY_PREFIX = "pa-pending-events-";

function readStorage(key) {
  if (typeof localStorage === "undefined") return [];
  try {
    const raw = localStorage.getItem(key);
    return raw ? (JSON.parse(raw)) : [];
  } catch {
    return [];
  }
}

function writeStorage(key, items) {
  if (typeof localStorage === "undefined") return;
  try {
    if (items.length === 0) localStorage.removeItem(key);
    else localStorage.setItem(key, JSON.stringify(items.slice(-40)));
  } catch {
    // Ignore storage quota errors while keeping in-memory retry.
  }
}

export class EventSyncQueue {
  items = [];

  constructor(attemptId) {
    this.attemptId = attemptId;
    this.items = readStorage(`${KEY_PREFIX}${attemptId}`);
  }

  enqueue(event) {
    if (this.items.some((item) => item.id === event.id)) return;
    this.items.push(event);
    writeStorage(`${KEY_PREFIX}${this.attemptId}`, this.items);
  }

  pendingCount() {
    return this.items.length;
  }

  clear() {
    this.items = [];
    writeStorage(`${KEY_PREFIX}${this.attemptId}`, []);
  }

  async flush(sender) {
    if (this.items.length === 0) return 0;
    const remaining = [];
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
