// Server-Sent Events (/api/events) subscription for live invalidation and session fencing.

export interface HubEvent {
  type: string;
  data: Record<string, unknown>;
}

type Listener = (ev: HubEvent) => void;

class EventBus {
  private source: EventSource | null = null;
  private listeners = new Set<Listener>();
  private active = false;

  start() {
    if (this.active) return;
    this.active = true;
    this.connect();
  }

  stop() {
    this.active = false;
    if (this.source) {
      this.source.close();
      this.source = null;
    }
  }

  subscribe(fn: Listener): () => void {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  private emit(type: string, data: Record<string, unknown>) {
    for (const fn of this.listeners) {
      try {
        fn({ type, data });
      } catch {
        // isolate subscriber failures
      }
    }
  }

  private connect() {
    if (!this.active || typeof EventSource === 'undefined') return;
    if (this.source) {
      this.source.close();
      this.source = null;
    }
    const es = new EventSource('/api/events', { withCredentials: true });
    this.source = es;

    const types = [
      'device',
      'project',
      'operation',
      'iam',
      'vps',
      'access_changed',
      'panel_update',
    ];
    for (const kind of types) {
      es.addEventListener(kind, (raw) => {
        let data: Record<string, unknown> = {};
        try {
          data = JSON.parse((raw as MessageEvent).data || '{}');
        } catch {
          data = {};
        }
        this.emit(kind, data);
      });
    }

    es.onmessage = (raw) => {
      try {
        const parsed = JSON.parse(raw.data || '{}');
        if (parsed && typeof parsed.type === 'string') {
          this.emit(parsed.type, parsed.data || {});
        }
      } catch {
        // ignore ping
      }
    };
  }
}

export const eventBus = new EventBus();
