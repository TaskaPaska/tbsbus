import { Injectable, signal } from '@angular/core';

// Favourite stops — browser-only (localStorage). There are no server-side accounts, and a
// personal app needs none; it also means the list does not sync between devices.
const STORAGE_KEY = 'tbsbus.favorites';

@Injectable({ providedIn: 'root' })
export class FavoritesService {
  private readonly ids = signal<string[]>(this.load());
  readonly list = this.ids.asReadonly();

  private load(): string[] {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      const parsed = raw ? JSON.parse(raw) : [];
      return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : [];
    } catch {
      return [];   // a corrupt entry or disabled storage — an empty list beats a crash
    }
  }

  private persist(next: string[]): void {
    this.ids.set(next);
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(next)); } catch { /* not critical */ }
  }

  has(id: string): boolean {
    return this.ids().includes(id);
  }

  toggle(id: string): void {
    const cur = this.ids();
    this.persist(cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id]);
  }
}
