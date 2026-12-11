import {
  AfterViewInit, Component, ElementRef, EventEmitter, Input, OnChanges, OnDestroy,
  Output, SimpleChanges, ViewChild, inject,
} from '@angular/core';
import * as LeafletNS from 'leaflet';
import 'leaflet.markercluster';
import { stopName } from './format';
import { I18nService } from './i18n';
import { Stop } from './models';

// leaflet.markercluster is a UMD plugin: it adds markerClusterGroup to the *global* `L`.
// `import * as L from 'leaflet'` returns the ES module namespace, which is frozen — so the
// plugin never lands on it and `L.markerClusterGroup is not a function` throws inside
// ngAfterViewInit. The result was that *no* stop appeared on the map (tiles showed, markers did not).
// So the constructors are taken from the global object, where the plugin actually landed.
type LeafletWithCluster = typeof LeafletNS & {
  markerClusterGroup(options?: LeafletNS.MarkerClusterGroupOptions): LeafletNS.MarkerClusterGroup;
};
const L = ((window as unknown as { L?: LeafletWithCluster }).L ?? LeafletNS) as LeafletWithCluster;

export interface UserPos { lat: number; lon: number; accuracy: number; }

// The Leaflet map. Map/GPS used to misbehave; three specific causes are fixed in this
// component:
//   1. The container often has no size yet when the map is created (flex/grid layout,
//      switching tabs on mobile) — Leaflet then remembers the wrong size and tiles get "cut".
//      ResizeObserver + invalidateSize solves that.
//   2. On selection, zoomToShowLayer's animation and setView ran at once — two animations
//      fighting each other left the map at a random place. Now there is one path.
//   3. Markers were redrawn on every ngOnChanges (2,710 of them) — now only when the list
//      itself has changed.
@Component({
  selector: 'app-map',
  standalone: true,
  template: `<div #host class="host"></div>`,
  styles: [`
    :host { display: block; position: relative; width: 100%; height: 100%; }
    .host { position: absolute; inset: 0; }
  `],
})
export class MapComponent implements AfterViewInit, OnChanges, OnDestroy {
  @Input() stops: Stop[] = [];
  @Input() selectedId: string | null = null;
  @Input() userPos: UserPos | null = null;
  @Output() stopPicked = new EventEmitter<Stop>();

  @ViewChild('host', { static: true }) host!: ElementRef<HTMLElement>;

  private readonly i18n = inject(I18nService);

  private map?: LeafletNS.Map;
  private cluster?: LeafletNS.MarkerClusterGroup;
  private plain?: LeafletNS.LayerGroup;
  private markers = new Map<string, LeafletNS.CircleMarker>();
  private userMarker?: LeafletNS.CircleMarker;
  private userCircle?: LeafletNS.Circle;
  private ro?: ResizeObserver;
  private drawnFor: Stop[] | null = null;

  ngAfterViewInit(): void {
    this.map = L.map(this.host.nativeElement, {
      center: [41.7151, 44.8271],           // the centre of Tbilisi
      zoom: 13,
      zoomControl: true,
      preferCanvas: true,                    // 2,710 circle markers are far slower as SVG
    });

    // Standard OSM tiles — no key needed. CARTO's dark basemap now demands an API key
    // (tiles come back stamped "API KEY REQUIRED"), so we take the light tiles and turn them
    // dark in CSS (the .leaflet-tile-pane filter in styles.css). Attribution is required.
    L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', {
      maxZoom: 19,
      attribution: '© OpenStreetMap',
    }).addTo(this.map);

    if (typeof L.markerClusterGroup === 'function') {
      this.cluster = L.markerClusterGroup({
        maxClusterRadius: 60,
        disableClusteringAtZoom: 17,
        showCoverageOnHover: false,
        chunkedLoading: true,                // so adding 2,710 markers does not freeze the UI
      } as LeafletNS.MarkerClusterGroupOptions);
      this.map.addLayer(this.cluster);
    } else {
      // The map must work even without clustering — an empty map is the worst outcome.
      console.warn('leaflet.markercluster unavailable — falling back to unclustered markers');
      this.plain = L.layerGroup().addTo(this.map);
    }

    // Any change in container size (layout, tab, orientation) -> re-measure.
    this.ro = new ResizeObserver(() => this.map?.invalidateSize());
    this.ro.observe(this.host.nativeElement);

    this.draw();
    this.syncUser();
    this.focusSelected(false);
  }

  ngOnChanges(ch: SimpleChanges): void {
    if (!this.map) { return; }
    if (ch['stops']) { this.draw(); }
    if (ch['userPos']) { this.syncUser(); }
    if (ch['selectedId']) { this.focusSelected(true); }
  }

  ngOnDestroy(): void {
    this.ro?.disconnect();
    this.map?.remove();
  }

  private draw(): void {
    const group = this.cluster ?? this.plain;
    if (!group || this.drawnFor === this.stops) { return; }
    this.drawnFor = this.stops;
    group.clearLayers();
    this.markers.clear();
    const layers: LeafletNS.CircleMarker[] = [];
    for (const s of this.stops) {
      if (s.lat == null || s.lon == null) { continue; }
      const m = L.circleMarker([s.lat, s.lon], this.style(s.id === this.selectedId));
      // A function, not a string: markers are rebuilt only when the stop list changes, so a
      // baked-in name would keep the old language after the user switches.
      m.bindTooltip(() => stopName(s, this.i18n.lang()), { direction: 'top', offset: [0, -6] });
      m.on('click', () => this.stopPicked.emit(s));
      this.markers.set(s.id, m);
      layers.push(m);
    }
    if (this.cluster) { this.cluster.addLayers(layers); }
    else { layers.forEach(m => this.plain!.addLayer(m)); }
  }

  private style(active: boolean): LeafletNS.CircleMarkerOptions {
    return active
      ? { radius: 8, color: '#e9e9ed', weight: 2, fillColor: '#9184d9', fillOpacity: 1 }
      : { radius: 5, color: '#161826', weight: 1.5, fillColor: '#75798c', fillOpacity: 1 };
  }

  private syncUser(): void {
    if (!this.map) { return; }
    if (!this.userPos) {
      this.userMarker?.remove(); this.userCircle?.remove();
      this.userMarker = this.userCircle = undefined;
      return;
    }
    const { lat, lon, accuracy } = this.userPos;
    // The accuracy radius is a separate circle — with weak GPS the user can see the point is approximate.
    if (!this.userCircle) {
      this.userCircle = L.circle([lat, lon], {
        radius: accuracy, color: '#9184d9', weight: 1,
        fillColor: '#9184d9', fillOpacity: 0.12,
      }).addTo(this.map);
    } else {
      this.userCircle.setLatLng([lat, lon]).setRadius(accuracy);
    }
    if (!this.userMarker) {
      this.userMarker = L.circleMarker([lat, lon], {
        radius: 6, color: '#ffffff', weight: 2.5, fillColor: '#9184d9', fillOpacity: 1,
      }).addTo(this.map);
    } else {
      this.userMarker.setLatLng([lat, lon]);
    }
    this.userMarker.bringToFront();
  }

  /** Jump to the user's position — from the "locate" button. */
  flyToUser(): void {
    if (this.map && this.userPos) {
      this.map.setView([this.userPos.lat, this.userPos.lon], 16, { animate: true });
    }
  }

  private focusSelected(animate: boolean): void {
    if (!this.map) { return; }
    this.markers.forEach((m, id) => m.setStyle(this.style(id === this.selectedId)));
    if (!this.selectedId) { return; }
    const marker = this.markers.get(this.selectedId);
    const stop = this.stops.find(s => s.id === this.selectedId);
    if (!stop) { return; }

    const target: LeafletNS.LatLngExpression = [stop.lat, stop.lon];
    const zoom = Math.max(this.map.getZoom(), 16);
    if (marker && this.cluster?.hasLayer(marker)) {
    // zoomToShowLayer moves the map itself; we do *not* run setView alongside it.
      this.cluster.zoomToShowLayer(marker, () => marker.bringToFront());
    } else {
      this.map.setView(target, zoom, { animate });
    }
  }
}
