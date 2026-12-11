// API types (see services/api/app.py and predict.py).

export interface Stop {
  id: string;
  name: string;
  lat: number;
  lon: number;
  // Empty for stops from the full city list (the route-density scan runs only for the
  // tracked subset — see list_all_stops.py vs. select_stops.py).
  routes?: string[];
}

export interface Arrival {
  route: string;
  headsign: string;
  pattern: string;
  operator_min: number;      // baseline: the operator's realtimeArrivalMinutes
  scheduled_min: number | null;
  predicted_min: number;     // our model's corrected prediction
}

export interface PredictResponse {
  stop_id: string;
  arrivals: Arrival[];
}
