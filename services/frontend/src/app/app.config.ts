import { ApplicationConfig, provideZoneChangeDetection } from '@angular/core';
import { provideHttpClient } from '@angular/common/http';

export const appConfig: ApplicationConfig = {
  // provideHttpClient — we call the Flask API's /predict; in dev via proxy.conf.json.
  providers: [provideZoneChangeDetection({ eventCoalescing: true }), provideHttpClient()]
};
