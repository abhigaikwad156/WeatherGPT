import { ApiError, request, streamRequest } from "./client";
import type {
  AlertItem,
  ChatResponse,
  Crop,
  CropHealthAnalysis,
  CropHealthReport,
  CropHealthSymptom,
  CurrentLocation,
  DashboardData,
  Farm,
  FarmLocation,
  FarmWeather,
  FarmerProfile,
  FarmingSchedule,
  FarmingAgentResponse,
  FarmingTaskProposal,
  FarmingTask,
  FarmingTaskList,
  FarmingTaskPriority,
  FarmingTaskStatus,
  GeocodedPlace,
  RecommendationsResponse,
  ResolvedLocation
} from "./types";

export interface AuthTokenResponse {
  access_token: string;
  token_type: string;
  user: {
    id: string;
    email: string;
    display_name: string;
    preferred_language: string;
  };
}

export const weatherGptApi = {
  getDashboard: () => request<DashboardData>("/dashboard"),
  getFarms: () => request<Farm[]>("/farms"),
  getCurrentLocation: () => request<CurrentLocation>("/location/current"),
  saveCurrentLocation: (
    payload: { latitude: number; longitude: number; accuracy_meters?: number },
    requestId?: string
  ) =>
    request<CurrentLocation>("/location/current", {
      method: "POST",
      body: JSON.stringify(payload),
      headers: requestId ? { "X-Request-ID": requestId } : undefined
    }),
  getFarmLocation: (farmId: string) => request<FarmLocation>(`/farms/${farmId}/location`),
  searchLocations: (query: string) =>
    request<GeocodedPlace[]>(`/location/search?query=${encodeURIComponent(query)}`),
  reverseGeocodeLocation: (latitude: number, longitude: number) =>
    request<ResolvedLocation | null>("/location/reverse", {
      method: "POST",
      body: JSON.stringify({ latitude, longitude })
    }),
  updateFarmLocation: (
    farmId: string,
    payload: {
      latitude: number;
      longitude: number;
      accuracy_meters?: number;
      location_name?: string;
    }
  ) =>
    request<FarmLocation>(`/farms/${farmId}/location`, {
      method: "PUT",
      body: JSON.stringify(payload)
    }),
  useCurrentLocationForFarm: (farmId: string) =>
    request<FarmLocation>(`/farms/${farmId}/location/from-current`, { method: "POST" }),
  getFarmWeather: (farmId: string) => request<FarmWeather>(`/farms/${farmId}/weather`),
  getFarmCrops: (farmId: string) => request<Crop[]>(`/farms/${farmId}/crops`),
  getFarmingTasks: (farmId: string) =>
    request<FarmingTaskList>(`/farming-tasks?farm_id=${encodeURIComponent(farmId)}`),
  runFarmingAgent: (farmId: string, farmerRequest: string) =>
    request<FarmingAgentResponse>("/farming-tasks/agent", {
      method: "POST",
      body: JSON.stringify({ farm_id: farmId, request: farmerRequest })
    }),
  approveFarmingAgent: (farmId: string, summary: string, tasks: FarmingTaskProposal[]) =>
    request<FarmingAgentResponse>("/farming-tasks/agent/approve", {
      method: "POST",
      body: JSON.stringify({ farm_id: farmId, summary, tasks })
    }),
  updateFarmingTask: (
    taskId: string,
    payload: {
      name?: string;
      description?: string;
      suggested_date?: string;
      frequency?: string;
      priority?: FarmingTaskPriority;
      status?: FarmingTaskStatus;
    }
  ) =>
    request<FarmingTask>(`/farming-tasks/${taskId}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),
  deleteFarmingTask: (taskId: string) =>
    request<void>(`/farming-tasks/${taskId}`, { method: "DELETE" }),
  getCropHealthReports: () => request<CropHealthReport[]>("/crop-health/reports"),
  analyzeCropHealth: (payload: {
    farm_id: string;
    crop_id: string;
    symptoms: CropHealthSymptom[];
    duration_days: number;
    notes?: string;
  }) =>
    request<CropHealthAnalysis>("/crop-health/analyze", {
      method: "POST",
      body: JSON.stringify(payload)
    }),
  createCropHealthReport: (payload: {
    farm_id: string;
    crop_id: string;
    symptoms: CropHealthSymptom[];
    duration_days: number;
    notes?: string;
  }) =>
    request<CropHealthReport>("/crop-health/reports", {
      method: "POST",
      body: JSON.stringify(payload)
    }),
  createCrop: (farmId: string, payload: {
    name: string;
    variety?: string;
    sowing_date?: string;
    growth_stage?: string;
    last_irrigated_at?: string | null;
  }) =>
    request<Crop>(`/farms/${farmId}/crops`, { method: "POST", body: JSON.stringify(payload) }),
  updateCrop: (
    farmId: string,
    cropId: string,
    payload: {
      sowing_date?: string | null;
      growth_stage?: string | null;
      last_irrigated_at?: string | null;
    }
  ) =>
    request<Crop>(`/farms/${farmId}/crops/${cropId}`, {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),
  createFarm: (payload: {
    name: string;
    latitude: number;
    longitude: number;
    area_hectares?: number;
    soil_type?: string;
    region?: string;
    irrigation_type?: string;
    irrigation_layout?: string;
    irrigation_configuration?: Record<string, number>;
    soil_moisture_percent?: number;
    soil_moisture_measured_at?: string | null;
    location_name?: string;
  }) => request<Farm>("/farms", { method: "POST", body: JSON.stringify(payload) }),
  updateFarm: (
    farmId: string,
    payload: {
      soil_type?: string | null;
      region?: string | null;
      irrigation_type?: string | null;
      irrigation_layout?: string | null;
      irrigation_configuration?: Record<string, number> | null;
      soil_moisture_percent?: number | null;
      soil_moisture_measured_at?: string | null;
    }
  ) => request<Farm>(`/farms/${farmId}`, { method: "PATCH", body: JSON.stringify(payload) }),
  getCrops: () => request<unknown>("/farmer-crops"),
  getWeather: () => request<unknown>("/weather"),
  getRecommendations: () => request<RecommendationsResponse>("/recommendations"),
  getAlerts: () => request<AlertItem[]>("/weather-alerts"),
  getProfile: () => request<FarmerProfile>("/users/me/profile"),
  updateProfile: (payload: {
    preferred_language?: string;
    preferred_units?: "metric" | "imperial";
  }) =>
    request<FarmerProfile>("/users/me/profile", {
      method: "PATCH",
      body: JSON.stringify(payload)
    }),
  login: (payload: { email: string; password: string }) =>
    request<AuthTokenResponse>("/auth/login", { method: "POST", body: JSON.stringify(payload) }),
  register: (payload: { display_name: string; email: string; password: string }) =>
    request<AuthTokenResponse>("/auth/register", { method: "POST", body: JSON.stringify(payload) }),
  sendMessage: (payload: { content: string; language: string; conversationId?: string }) =>
    request<ChatResponse>("/conversations/messages", {
      method: "POST",
      body: JSON.stringify(payload)
    }),
  streamMessage: async (
    payload: { content: string; language: string; conversationId?: string },
    onDelta: (text: string) => void
  ) => {
    let response: ChatResponse | undefined;
    try {
      await streamRequest<
        { type?: string; text?: string; response?: ChatResponse } & Partial<ChatResponse>
      >(
        "/conversations/messages/stream",
        { method: "POST", body: JSON.stringify(payload) },
        (event) => {
          if (event.type === "token" && event.text) onDelta(event.text);
          if (event.type === "complete") {
            if (event.response) response = event.response;
            else if (event.conversationId && event.message) {
              response = { conversationId: event.conversationId, message: event.message };
            }
          }
        }
      );
    } catch (error) {
      if (error instanceof ApiError && (error.status === 404 || error.status === 405)) {
        return weatherGptApi.sendMessage(payload);
      }
      throw error;
    }
    if (!response) throw new Error("The chat stream ended before the response was complete.");
    return response;
  }
};
