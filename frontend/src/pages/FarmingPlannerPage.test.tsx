import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";

import type {
  FarmingAgentResponse,
  FarmingSchedule,
  FarmingTask,
  FarmingTaskProposal
} from "../api/types";
import { weatherGptApi } from "../api/weatherGpt";
import { FarmingPlannerPage } from "./FarmingPlannerPage";

vi.mock("../api/weatherGpt", () => ({
  weatherGptApi: {
    getFarms: vi.fn(),
    getFarmingTasks: vi.fn(),
    runFarmingAgent: vi.fn(),
    approveFarmingAgent: vi.fn(),
    updateFarmingTask: vi.fn(),
    deleteFarmingTask: vi.fn()
  }
}));

const task: FarmingTask = {
  id: "task-1",
  scheduleId: "schedule-1",
  farmId: "farm-1",
  farmerCropId: "crop-1",
  name: "Inspect the field",
  description: "Check the crop and soil before deciding the next field activity.",
  suggestedDate: "2026-12-15",
  frequency: "once",
  priority: "medium",
  status: "pending",
  sourceSupported: false,
  sourceIds: [],
  completedAt: null,
  createdAt: "2026-12-13T00:00:00Z",
  updatedAt: "2026-12-13T00:00:00Z"
};

const schedule: FarmingSchedule = {
  id: "schedule-1",
  farmId: "farm-1",
  farmName: "My farm",
  farmerCropId: "crop-1",
  cropName: "Wheat",
  generationModel: "gemini-test",
  summary: "A personalized schedule for the current crop stage.",
  sourceDocuments: [],
  generatedAt: "2026-12-13T00:00:00Z",
  tasks: [task]
};

const proposal: FarmingTaskProposal = {
  name: task.name,
  description: task.description,
  reason: "Review crop condition before planning additional work.",
  suggested_date: "2026-12-17",
  frequency: "once",
  priority: "medium",
  source_supported: false,
  source_ids: []
};

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(weatherGptApi.getFarms).mockResolvedValue([
    {
      id: "farm-1",
      name: "My farm",
      latitude: 18.5,
      longitude: 73.8,
      area_hectares: 2,
      soil_type: "Black soil",
      region: "Maharashtra",
      irrigation_type: "Drip",
      irrigation_layout: null,
      irrigation_configuration: null,
      soil_moisture_percent: null,
      soil_moisture_measured_at: null
    }
  ]);
  vi.mocked(weatherGptApi.getFarmingTasks).mockResolvedValue({
    schedule: null,
    tasks: []
  });
  vi.mocked(weatherGptApi.runFarmingAgent).mockResolvedValue({
    status: "awaiting_approval",
    summary: "Review the field before scheduling further work.",
    tasks: [proposal],
    events: [],
    iterations: 1,
    schedule: null
  });
  vi.mocked(weatherGptApi.approveFarmingAgent).mockResolvedValue({
    status: "completed",
    summary: schedule.summary,
    tasks: [proposal],
    events: [],
    iterations: 1,
    schedule
  } satisfies FarmingAgentResponse);
  vi.mocked(weatherGptApi.updateFarmingTask).mockResolvedValue(task);
  vi.mocked(weatherGptApi.deleteFarmingTask).mockResolvedValue(undefined);
});

test("generates a schedule and completes an AI task", async () => {
  render(<FarmingPlannerPage />);

  fireEvent.click(await screen.findByRole("button", { name: "Ask Agent to Plan" }));

  expect(await screen.findByText(proposal.name)).toBeInTheDocument();
  expect(weatherGptApi.runFarmingAgent).toHaveBeenCalledWith(
    "farm-1",
    "Plan the next farming activities for this farm."
  );
  fireEvent.click(screen.getByRole("button", { name: "Approve and save tasks" }));

  expect(await screen.findByRole("heading", { name: "Inspect the field" })).toBeInTheDocument();
  expect(screen.getByText("AI-generated suggestion")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Complete" }));

  await waitFor(() =>
    expect(weatherGptApi.updateFarmingTask).toHaveBeenCalledWith("task-1", {
      status: "completed"
    })
  );
});

test("edits, postpones, and deletes a task", async () => {
  vi.mocked(weatherGptApi.getFarmingTasks).mockResolvedValue({
    schedule,
    tasks: [task]
  });
  vi.mocked(weatherGptApi.updateFarmingTask)
    .mockResolvedValueOnce({ ...task, name: "Inspect the whole field" })
    .mockResolvedValueOnce({ ...task, suggestedDate: "2026-12-22" });
  render(<FarmingPlannerPage />);

  expect(await screen.findByText("Inspect the field")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByRole("textbox", { name: "Task name" }), {
    target: { value: "Inspect the whole field" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Save task" }));

  await waitFor(() =>
    expect(weatherGptApi.updateFarmingTask).toHaveBeenCalledWith("task-1", {
      name: "Inspect the whole field",
      description: task.description,
      suggested_date: task.suggestedDate,
      frequency: task.frequency,
      priority: task.priority
    })
  );
  fireEvent.click(await screen.findByRole("button", { name: "Postpone 7 days" }));
  await waitFor(() =>
    expect(weatherGptApi.updateFarmingTask).toHaveBeenCalledWith("task-1", {
      suggested_date: "2026-12-22"
    })
  );
  fireEvent.click(screen.getByRole("button", { name: "Delete" }));
  await waitFor(() =>
    expect(weatherGptApi.deleteFarmingTask).toHaveBeenCalledWith("task-1")
  );
});
