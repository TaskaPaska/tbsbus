import { Injectable, inject, signal } from '@angular/core';
import { StopService } from './stop.service';
import { I18nService } from './i18n';
import { Arrival } from './models';

// /predict/<stop> makes a live call to TTC's API on every invocation, so predictions for the
// stops in the list are loaded sparingly: a short cache, a concurrency limit, and duplicate
// requests for the same stop collapsed into one.
const TTL_MS = 30_000;
const MAX_PARALLEL = 3;

export interface ArrivalsState {
  arrivals: Arrival[];
  loading: boolean;
  error: string;
  at: number;
}

const EMPTY: ArrivalsState = { arrivals: [], loading: false, error: '', at: 0 };

@Injectable({ providedIn: 'root' })
export class ArrivalsStore {
  private readonly api = inject(StopService);
  private readonly i18n = inject(I18nService);
  private readonly cache = new Map<string, ArrivalsState>();
  private readonly inflight = new Set<string>();
  private queue: string[] = [];
  private running = 0;

  /** Redraw trigger: on a cache change, templates re-read get(). */
  readonly version = signal(0);

  /** When a prediction last loaded successfully (epoch ms), 0 before the first one. */
  readonly lastSuccess = signal(0);

  get(stopId: string): ArrivalsState {
    return this.cache.get(stopId) ?? EMPTY;
  }

  /** Load on demand; force ignores the cache (the "refresh" action). */
  request(stopId: string, force = false): void {
    const cur = this.cache.get(stopId);
    if (!force && cur && Date.now() - cur.at < TTL_MS && !cur.error) { return; }
    if (this.inflight.has(stopId)) { return; }
    this.inflight.add(stopId);
    this.queue.push(stopId);
    this.pump();
  }

  private pump(): void {
    while (this.running < MAX_PARALLEL && this.queue.length) {
      const id = this.queue.shift()!;
      this.running++;
      this.set(id, { ...this.get(id), loading: true, error: '' });
      this.api.predict(id, this.i18n.lang()).subscribe({
        next: (res) => {
          this.lastSuccess.set(Date.now());
          this.finish(id, { arrivals: res.arrivals ?? [], loading: false, error: '', at: Date.now() });
        },
        error: (e) => this.finish(id, {
          arrivals: [], loading: false, at: Date.now(),
          error: e?.error?.error || 'error',
        }),
      });
    }
  }

  private finish(id: string, state: ArrivalsState): void {
    this.running--;
    this.inflight.delete(id);
    this.set(id, state);
    this.pump();
  }

  /** Drop everything on a language switch: the cached headsigns are in the old language. */
  clear(): void {
    this.cache.clear();
    this.version.update(v => v + 1);
  }

  private set(id: string, state: ArrivalsState): void {
    this.cache.set(id, state);
    this.version.update(v => v + 1);
  }
}
