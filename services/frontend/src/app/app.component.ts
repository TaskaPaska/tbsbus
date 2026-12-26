import { Component, OnDestroy, OnInit, ViewChild, inject } from '@angular/core';
import { CommonModule } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { MapComponent, UserPos } from './map.component';
import { ArrivalRowsComponent } from './arrival-rows.component';
import { StopService, distanceMeters } from './stop.service';
import { ArrivalsStore } from './arrivals.store';
import { FavoritesService } from './favorites.service';
import { I18nService, Lang } from './i18n';
import { stopName } from './format';
import { Stop } from './models';

type Tab = 'nearby' | 'fav';

// How many cards to render in the list at once. The city has 2,710 stops, showing them all
// slows the UI for no reason, especially on a phone.
const MAX_CARDS = 30;
// How many stops we request predictions for automatically. Each request is a live TTC call,
// so only the head of the list is loaded (the rest on selection).
const PREFETCH = 4;
const REFRESH_MS = 30_000;

@Component({
  selector: 'app-root',
  standalone: true,
  imports: [CommonModule, FormsModule, MapComponent, ArrivalRowsComponent],
  templateUrl: './app.component.html',
  styleUrl: './app.component.css',
})
export class AppComponent implements OnInit, OnDestroy {
  readonly i18n = inject(I18nService);
  readonly favorites = inject(FavoritesService);
  readonly store = inject(ArrivalsStore);
  private readonly api = inject(StopService);

  @ViewChild(MapComponent) mapCmp?: MapComponent;

  stops: Stop[] = [];
  visible: Stop[] = [];
  selected: Stop | null = null;

  query = '';
  tab: Tab = 'nearby';
  userPos: UserPos | null = null;
  locating = false;
  geoError = '';
  loadError = '';
  showNote = true;

  private timer?: number;

  ngOnInit(): void {
    this.api.getStops().subscribe({
      next: (res) => { this.stops = res.stops ?? []; this.refresh(); },
      error: () => { this.loadError = this.i18n.t().loadStopsError; },
    });
    this.timer = window.setInterval(() => {
      // A background tab would only spend TTC calls on times nobody is reading.
      if (!document.hidden) { this.refreshShown(true); }
    }, REFRESH_MS);
    document.addEventListener('visibilitychange', this.onVisibility);
  }

  ngOnDestroy(): void {
    if (this.timer) { clearInterval(this.timer); }
    document.removeEventListener('visibilitychange', this.onVisibility);
  }

  private readonly onVisibility = (): void => {
    if (!document.hidden) { this.refreshShown(); }
  };

  /** Reload every stop whose times are on screen: the selected one and the loaded cards. */
  private refreshShown(force = false): void {
    if (this.selected) { this.store.request(this.selected.id, force); }
    this.visible.forEach((s, i) => {
      if (i < PREFETCH || this.store.get(s.id).at) { this.store.request(s.id, force); }
    });
  }

  /** The time of the last successful load, not the current time. */
  get updatedAt(): string {
    const at = this.store.lastSuccess();
    if (!at) { return ''; }
    // hour12 is forced off: ka-GE resolves to a 12-hour clock, and Georgia uses 24-hour.
    return new Date(at).toLocaleTimeString(this.i18n.lang() === 'ka' ? 'ka-GE' : 'en-GB',
      { hour: '2-digit', minute: '2-digit', hour12: false });
  }

  setLang(l: Lang): void {
    this.i18n.set(l);
    // Headsigns are translated by TTC, so the cached ones are in the old language now.
    this.store.clear();
    this.refresh();
  }

  setTab(t: Tab): void {
    this.tab = t;
    this.refresh();
  }

  onQuery(): void { this.refresh(); }

  /** Recompute the list: filter, sort, and prefetch predictions for the first few cards. */
  refresh(): void {
    const q = this.query.trim().toLowerCase();
    let list = this.stops;

    if (this.tab === 'fav') {
      list = list.filter(s => this.favorites.has(s.id));
    }
    if (q) {
      // Search matches either language and the stop code, so typing "vake", "ვაკე" or the
      // number off the sign all find the stop regardless of the UI language.
      list = list.filter(s =>
        s.name.toLowerCase().includes(q) ||
        (s.name_en ?? '').toLowerCase().includes(q) ||
        (s.code ?? '').toLowerCase().startsWith(q) ||
        (s.routes ?? []).some(r => r.toLowerCase().startsWith(q)));
    }

    // When the location is known, nearest first. That is the entire point of the "nearby" tab;
    // previously the list kept its original order and only one stop was selected.
    if (this.userPos) {
      const { lat, lon } = this.userPos;
      list = [...list].sort((a, b) =>
        distanceMeters(lat, lon, a.lat, a.lon) - distanceMeters(lat, lon, b.lat, b.lon));
    } else if (q) {
      list = [...list].sort((a, b) => this.name(a).localeCompare(this.name(b)));
    }

    this.visible = list.slice(0, MAX_CARDS);
    for (const s of this.visible.slice(0, PREFETCH)) { this.store.request(s.id); }
  }

  select(s: Stop): void {
    this.selected = s;
    this.store.request(s.id);
  }

  closeDetail(): void { this.selected = null; }

  toggleFav(s: Stop, ev: Event): void {
    ev.stopPropagation();
    this.favorites.toggle(s.id);
    if (this.tab === 'fav') { this.refresh(); }
  }

  refreshSelected(): void {
    if (this.selected) { this.store.request(this.selected.id, true); }
  }

  trackStop = (_: number, s: Stop) => s.id;

  distanceLabel(s: Stop): string {
    if (!this.userPos) { return ''; }
    return this.i18n.distance(distanceMeters(this.userPos.lat, this.userPos.lon, s.lat, s.lon));
  }

  /** The stop name in the active language, with the Georgian name as the fallback. */
  name(s: Stop): string {
    return stopName(s, this.i18n.lang());
  }

  meta(s: Stop): string {
    const t = this.i18n.t();
    const parts: string[] = [];
    // The code is the number printed on the sign at the stop, so it leads: it is what you
    // read out to someone, and it is the same in both languages.
    if (s.code) { parts.push(`#${s.code}`); }
    const d = this.distanceLabel(s);
    if (d) { parts.push(d); }
    if (s.routes?.length) { parts.push(`${s.routes.length} ${t.routes}`); }
    return parts.join(' · ');
  }

  locate(): void {
    const t = this.i18n.t();
    if (!navigator.geolocation) { this.geoError = t.geoUnsupported; return; }
    this.locating = true;
    this.geoError = '';
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        this.locating = false;
        this.userPos = {
          lat: pos.coords.latitude,
          lon: pos.coords.longitude,
          accuracy: pos.coords.accuracy ?? 50,
        };
        this.tab = 'nearby';
        this.refresh();
        this.mapCmp?.flyToUser();
      },
      (err) => {
        this.locating = false;
        // The specific reason: previously every failure showed one generic message and
        // "permission denied" could not be told apart from "could not determine".
        this.geoError =
          err.code === err.PERMISSION_DENIED ? t.geoDenied :
          err.code === err.TIMEOUT ? t.geoTimeout : t.geoUnavailable;
      },
      // enableHighAccuracy=false answers faster and more reliably on desktop (Wi-Fi/IP),
      // with a 15s limit and a cached position up to a minute old accepted.
      { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 },
    );
  }
}
