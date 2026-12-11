// API types (see services/api/app.py and predict.py).

export interface Stop {
  id: string;
  name: string;
  lat: number;
  lon: number;
  // The public stop number on the sign at the stop. Absent in the older tracked_stops.json
  // fallback, so optional.
  code?: string | null;
  // The English name, straight from TTC (list_all_stops.py asks for each locale). Absent for
  // stops the English pass could not cover, in which case the Georgian name is shown instead.
  name_en?: string | null;
  // Empty for stops from the full city list (the route-density scan runs only for the
  // tracked subset: see list_all_stops.py vs. select_stops.py).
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
