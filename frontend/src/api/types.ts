export type AlertSeverity = "low" | "medium" | "high" | "critical";

export interface WeatherSummary {
  temperatureCelsius: number | null;
  condition: string | null;
  rainfallMm: number | null;
  humidityPercent: number | null;
  windSpeedKph: number | null;
  pressureHpa: number | null;
  observedAt: string | null;
}

export interface ForecastItem {
  forecastFor: string;
  temperatureMinCelsius: number | null;
  temperatureMaxCelsius: number | null;
  precipitationMm: number | null;
  rainProbabilityPercent: number | null;
}

export interface AlertItem {
  id: string;
  title: string;
  body: string;
  severity: AlertSeverity;
  startsAt: string;
}

export interface RecommendationItem {
  id: string;
  recommendationType: string;
  status: "available" | "needs_input" | "not_available";
  summary: string;
  decisionVersion: string;
  decision?: string;
  reasons?: string[];
  applicableCropStage?: string | null;
  cropAgeDays?: number | null;
  source?: DecisionSource | null;
  evidence?: DecisionEvidence[];
  explanations?: Record<string, string>;
  dataBasis?: string | null;
  weatherLimitations?: string[];
  scheduleIntervalDays?: number | null;
  missingInputs?: string[];
}

export interface DecisionSource {
  publisher: string | null;
  documentTitle: string | null;
  sourceUri: string | null;
  pageOrSection?: string | null;
  sourceRegion?: string | null;
  reviewStatus?: string | null;
  reviewedBy?: string | null;
  effectiveFrom?: string | null;
  effectiveUntil?: string | null;
}

export interface DecisionEvidence {
  claim: string;
  applicableCropStage?: string | null;
  irrigationType?: string | null;
  source: DecisionSource;
}

export interface DecisionRecommendation {
  id: string;
  recommendationType: string;
  cropId: string | null;
  cropName: string | null;
  decision: string;
  riskLevel: string;
  confidence: number;
  status: "available" | "needs_input";
  reasons: string[];
  applicableCropStage?: string | null;
  cropAgeDays?: number | null;
  source?: DecisionSource | null;
  evidence?: DecisionEvidence[];
  explanations?: Record<string, string>;
  dataBasis?: string | null;
  weatherLimitations?: string[];
  scheduleIntervalDays?: number | null;
  missingInputs?: string[];
}

export interface FarmRecommendations {
  farmId: string;
  farmName: string;
  weatherProvider: string;
  weatherFetchedAt: string;
  status: "available" | "insufficient_data";
  recommendations: DecisionRecommendation[];
}

export interface RecommendationsResponse {
  status: "available" | "insufficient_data";
  message: string | null;
  farms: FarmRecommendations[];
}

export interface FarmerProfile {
  id: string;
  email: string;
  display_name: string;
  preferred_language: string;
  location: string | null;
  preferred_units: string;
}

export interface DashboardData {
  currentWeather: WeatherSummary | null;
  forecast: ForecastItem[];
  activeAlerts: AlertItem[];
  currentCrop: { name: string; growthStage: string | null } | null;
  recommendedActions: RecommendationItem[];
  upcomingRisks: AlertItem[];
}

export interface Farm {
  id: string;
  name: string;
  latitude: number;
  longitude: number;
  area_hectares: number | null;
  soil_type: string | null;
  region: string | null;
  irrigation_type: string | null;
  irrigation_layout: string | null;
  irrigation_configuration: Record<string, number> | null;
  soil_moisture_percent: number | null;
  soil_moisture_measured_at: string | null;
}

export interface CurrentLocation {
  latitude: number | string;
  longitude: number | string;
  accuracy_meters: number | string | null;
  updated_at: string;
  location_name: string | null;
  city: string | null;
  district: string | null;
  state: string | null;
  country: string | null;
  country_code: string | null;
}

export interface FarmLocation {
  latitude: number | string;
  longitude: number | string;
  accuracy_meters: number | string | null;
  location_name: string | null;
  created_at: string;
  updated_at: string;
}

export interface GeocodedPlace {
  latitude: number | string;
  longitude: number | string;
  location_name: string;
  city: string | null;
  district: string | null;
}

export interface ResolvedLocation {
  location_name: string | null;
  city: string | null;
  district: string | null;
  state: string | null;
  country: string | null;
  country_code: string | null;
}

export interface Crop {
  id: string;
  farm_id: string;
  name: string;
  variety: string | null;
  sowing_date: string | null;
  growth_stage: string | null;
  last_irrigated_at: string | null;
  is_active: boolean;
}

export const CROP_HEALTH_SYMPTOMS = [
  "leaf_spots",
  "yellowing",
  "wilting",
  "white_powder",
  "leaf_curling",
  "leaf_holes",
  "stem_damage",
  "fruit_damage",
  "root_rot",
  "stunted_growth",
  "other"
] as const;

export type CropHealthSymptom = (typeof CROP_HEALTH_SYMPTOMS)[number];

export interface CropHealthReport {
  id: string;
  owner_id: string;
  farm_id: string;
  farm_name: string;
  crop_id: string;
  crop_name: string;
  symptoms: CropHealthSymptom[];
  duration_days: number;
  notes: string | null;
  created_at: string;
}

export interface CropHealthAnalysis {
  status: "analysis" | "insufficient_information";
  analysis: string | null;
  follow_up: string | null;
  sources: Array<{
    source_id: string;
    title: string;
    publisher: string;
    source_uri: string | null;
  }>;
}

export interface FarmWeather {
  farm_id: string;
  provider: string;
  fetched_at: string;
  current: {
    observed_at: string;
    temperature_celsius: number | null;
    humidity_percent: number | null;
    rainfall_mm: number | null;
    wind_speed_kph: number | null;
    condition: string | null;
    pressure_hpa: number | null;
  } | null;
  hourly: Array<{
    observed_at: string;
    temperature_celsius: number | null;
    humidity_percent: number | null;
    rainfall_mm: number | null;
    wind_speed_kph: number | null;
    condition: string | null;
    pressure_hpa: number | null;
  }>;
  daily: Array<{
    forecast_for: string;
    temperature_min_celsius: number | null;
    temperature_max_celsius: number | null;
    precipitation_mm: number | null;
    rain_probability_percent: number | null;
    condition: string | null;
  }>;
  severe: Array<{
    title: string;
    description: string;
    severity: string;
    starts_at: string;
    ends_at: string | null;
  }>;
}

export type FarmingTaskPriority = "low" | "medium" | "high";
export type FarmingTaskStatus = "pending" | "completed";

export interface FarmingTask {
  id: string;
  scheduleId: string;
  farmId: string;
  farmerCropId: string | null;
  name: string;
  description: string;
  suggestedDate: string;
  frequency: string;
  priority: FarmingTaskPriority;
  status: FarmingTaskStatus;
  sourceSupported: boolean;
  sourceIds: string[];
  completedAt: string | null;
  createdAt: string;
  updatedAt: string;
}

export interface FarmingSchedule {
  id: string;
  farmId: string;
  farmName: string;
  farmerCropId: string | null;
  cropName: string | null;
  generationModel: string;
  summary: string;
  sourceDocuments: Array<{
    source_id: string;
    title: string;
    publisher: string;
    source_uri: string | null;
  }>;
  generatedAt: string;
  tasks: FarmingTask[];
}

export interface FarmingTaskList {
  schedule: FarmingSchedule | null;
  tasks: FarmingTask[];
}

export interface FarmingTaskProposal {
  name: string;
  description: string;
  reason: string;
  suggested_date: string;
  frequency: string;
  priority: FarmingTaskPriority;
  source_supported: boolean;
  source_ids: string[];
}

export interface FarmingAgentEvent {
  type: "tool_call" | "tool_result" | "status";
  name: string;
  detail: string;
}

export interface FarmingAgentResponse {
  status: "awaiting_approval" | "completed";
  summary: string;
  tasks: FarmingTaskProposal[];
  events: FarmingAgentEvent[];
  iterations: number;
  schedule: FarmingSchedule | null;
}

export interface ChatCard {
  type: "recommendation" | "weather" | "alert";
  recommendation?: RecommendationItem;
  weather?: WeatherSummary;
  alert?: AlertItem;
}

export interface ChatMessage {
  id: string;
  role: "user" | "assistant" | "system";
  content: string;
  createdAt: string;
  cards?: ChatCard[];
  metadata?: {
    intent: string;
    agricultural?: {
      decisionType: string;
      decision: string;
      riskLevel: string;
      confidence: number;
      reasons: string[];
      deterministic: boolean;
      citations: ChatSource[];
      source?: DecisionSource | null;
      applicableCropStage?: string | null;
      cropAgeDays?: number | null;
      missingInputs?: string[];
    };
    knowledgeSources?: ChatSource[];
  };
}

export interface ChatSource {
  source_id?: string;
  title?: string;
  publisher?: string;
  source_institution?: string;
  publication_date?: string | null;
  page_number?: number;
  page_numbers?: number[];
  source_uri?: string | null;
}

export interface ChatResponse {
  conversationId: string;
  message: ChatMessage;
}
