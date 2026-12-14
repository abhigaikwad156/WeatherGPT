import { type FormEvent, useCallback, useEffect, useState } from "react";

import type {
  Farm,
  FarmingAgentResponse,
  FarmingSchedule,
  FarmingTask,
  FarmingTaskPriority
} from "../api/types";
import { weatherGptApi } from "../api/weatherGpt";
import { Card, EmptyState, ErrorState, LoadingState } from "../components/ui";

export function FarmingPlannerPage() {
  const [farms, setFarms] = useState<Farm[]>([]);
  const [farmId, setFarmId] = useState("");
  const [schedule, setSchedule] = useState<FarmingSchedule | null>(null);
  const [tasks, setTasks] = useState<FarmingTask[]>([]);
  const [loading, setLoading] = useState(true);
  const [actionBusyId, setActionBusyId] = useState<string | null>(null);
  const [editingTaskId, setEditingTaskId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [agentRequest, setAgentRequest] = useState("Plan the next farming activities for this farm.");
  const [agent, setAgent] = useState<FarmingAgentResponse | null>(null);
  const [agentBusy, setAgentBusy] = useState(false);

  const loadTasks = useCallback(async (selectedFarmId: string) => {
    if (!selectedFarmId) return;
    setLoading(true);
    setError(null);
    try {
      const result = await weatherGptApi.getFarmingTasks(selectedFarmId);
      setSchedule(result.schedule);
      setTasks(result.tasks);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Unable to load farming tasks.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    void (async () => {
      setLoading(true);
      setError(null);
      try {
        const loadedFarms = await weatherGptApi.getFarms();
        if (!active) return;
        setFarms(loadedFarms);
        if (loadedFarms.length) {
          setFarmId(loadedFarms[0].id);
          await loadTasks(loadedFarms[0].id);
        } else {
          setLoading(false);
        }
      } catch (caught) {
        if (active) {
          setError(caught instanceof Error ? caught.message : "Unable to load farms.");
          setLoading(false);
        }
      }
    })();
    return () => {
      active = false;
    };
  }, [loadTasks]);

  async function changeFarm(nextFarmId: string) {
    setFarmId(nextFarmId);
    setSchedule(null);
    setTasks([]);
    await loadTasks(nextFarmId);
  }

  async function runAgent() {
    if (!farmId || agentBusy || !agentRequest.trim()) return;
    setAgentBusy(true);
    setActionError(null);
    try {
      setAgent(await weatherGptApi.runFarmingAgent(farmId, agentRequest.trim()));
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Unable to run the farming agent.");
    } finally {
      setAgentBusy(false);
    }
  }

  async function approveAgent() {
    if (!farmId || !agent || agent.status !== "awaiting_approval" || agentBusy) return;
    setAgentBusy(true);
    setActionError(null);
    try {
      const completed = await weatherGptApi.approveFarmingAgent(farmId, agent.summary, agent.tasks);
      setAgent(completed);
      if (completed.schedule) {
        setSchedule(completed.schedule);
        setTasks(completed.schedule.tasks);
      }
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Unable to save the approved plan.");
    } finally {
      setAgentBusy(false);
    }
  }

  async function updateTask(
    taskId: string,
    payload: {
      name?: string;
      description?: string;
      suggested_date?: string;
      frequency?: string;
      priority?: FarmingTaskPriority;
      status?: "pending" | "completed";
    }
  ) {
    setActionBusyId(taskId);
    setActionError(null);
    try {
      const updated = await weatherGptApi.updateFarmingTask(taskId, payload);
      setTasks((current) => current.map((task) => task.id === updated.id ? updated : task));
      setEditingTaskId(null);
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Unable to update the task.");
    } finally {
      setActionBusyId(null);
    }
  }

  async function postponeTask(task: FarmingTask) {
    const date = new Date(`${task.suggestedDate}T12:00:00Z`);
    date.setUTCDate(date.getUTCDate() + 7);
    await updateTask(task.id, {
      suggested_date: date.toISOString().slice(0, 10)
    });
  }

  async function deleteTask(taskId: string) {
    setActionBusyId(taskId);
    setActionError(null);
    try {
      await weatherGptApi.deleteFarmingTask(taskId);
      setTasks((current) => current.filter((task) => task.id !== taskId));
    } catch (caught) {
      setActionError(caught instanceof Error ? caught.message : "Unable to delete the task.");
    } finally {
      setActionBusyId(null);
    }
  }

  const pendingTasks = tasks
    .filter((task) => task.status === "pending")
    .sort((left, right) => left.suggestedDate.localeCompare(right.suggestedDate));
  const completedTasks = tasks.filter((task) => task.status === "completed");

  return (
    <div className="page">
      <header className="page-header">
        <div>
          <p className="eyebrow">Gemini farming planner</p>
          <h1>Farming task planner</h1>
          <p>Personalized AI suggestions based on your farm, crop, weather, and optional RAG context.</p>
        </div>
      </header>

      {loading && <LoadingState label="Loading your farming schedule…" />}
      {error && <ErrorState message={error} retry={() => void loadTasks(farmId)} />}
      {!loading && !error && !farms.length && (
        <Card>
          <EmptyState
            title="Add a farm first"
            description="A farm location is required before a farming schedule can be generated."
          />
        </Card>
      )}
      {!loading && !error && farms.length > 0 && (
        <>
          <div className="planner-farm-picker">
            <label htmlFor="planner-farm">Selected farm</label>
            <select id="planner-farm" value={farmId} onChange={(event) => void changeFarm(event.target.value)}>
              {farms.map((farm) => <option key={farm.id} value={farm.id}>{farm.name}</option>)}
            </select>
          </div>
          <Card className="planner-controls">
            <div className="planner-agent">
              <div className="card-heading">
                <div>
                  <p className="eyebrow">Your intelligent farm companion</p>
                  <h2>AI Farming Assistant</h2>
                  <p className="planner-intro">Get a practical, personalized plan shaped around your farm, crop, and local conditions.</p>
                </div>
                {agent && <small>{agent.status === "awaiting_approval" ? "Awaiting approval" : "Saved"}</small>}
              </div>
              <label className="planner-request-label" htmlFor="farmer-request">
                Farmer request
                <textarea
                  id="farmer-request"
                  value={agentRequest}
                  onChange={(event) => setAgentRequest(event.target.value)}
                  minLength={3}
                  maxLength={2000}
                  rows={4}
                  placeholder="Tell us what you need help planning…"
                />
              </label>
              <div className="location-actions">
                <button type="button" className="primary-button planner-submit" onClick={() => void runAgent()} disabled={agentBusy || !agentRequest.trim()}>
                  {agentBusy ? "Planning your schedule…" : "Ask Agent to Plan"}
                </button>
                {agent?.status === "awaiting_approval" && (
                  <button type="button" className="secondary-button" onClick={() => void approveAgent()} disabled={agentBusy}>
                    Approve and save tasks
                  </button>
                )}
                {agent?.status === "awaiting_approval" && (
                  <button type="button" className="secondary-button" onClick={() => setAgent(null)} disabled={agentBusy}>
                    Reject proposal
                  </button>
                )}
              </div>
              {agent && (
                <div className="planner-agent-result">
                  <strong>{agent.summary}</strong>
                  <p>Reasoning used {agent.iterations} iteration{agent.iterations === 1 ? "" : "s"}.</p>
                  <ol>
                    {agent.tasks.map((task) => (
                      <li key={`${task.name}-${task.suggested_date}`}>
                        <strong>{task.name}</strong> · {task.suggested_date} · {task.priority}
                        <p>{task.reason}</p>
                      </li>
                    ))}
                  </ol>
                  <details>
                    <summary>Agent actions</summary>
                    <ul>
                      {agent.events.map((event, index) => <li key={`${event.name}-${index}`}>{event.type}: {event.name} — {event.detail}</li>)}
                    </ul>
                  </details>
                </div>
              )}
            </div>
            <p className="planner-disclaimer">
              AI-generated suggestions are not verified agricultural recommendations. Exact
              pesticide doses, fertilizer quantities, and safety instructions require local
              agronomist review.
            </p>
            {actionError && <p className="form-error" role="alert">{actionError}</p>}
          </Card>

          <section className="planner-schedule-section" aria-labelledby="planner-schedule-title">
          <div className="planner-section-heading">
            <div>
              <p className="eyebrow">Your personalized plan</p>
              <h2 id="planner-schedule-title">Generated Farming Schedule</h2>
            </div>
            {schedule && <span className="planner-schedule-date">Updated {new Date(schedule.generatedAt).toLocaleDateString()}</span>}
          </div>
          {schedule ? (
            <Card className="planner-summary">
              <div className="card-heading">
                <div>
                  <p className="eyebrow">{schedule.cropName ?? "Farm-wide"} · Farming plan</p>
                  <h2>{schedule.summary}</h2>
                </div>
                <small>Generated {new Date(schedule.generatedAt).toLocaleString()}</small>
              </div>
              {schedule.sourceDocuments.length > 0 && (
                <div className="planner-sources">
                  <strong>Retrieved source context</strong>
                  <ul>
                    {schedule.sourceDocuments.map((source) => (
                      <li key={source.source_id}>
                        {source.source_uri ? (
                          <a href={source.source_uri} target="_blank" rel="noreferrer">
                            {source.title}
                          </a>
                        ) : source.title}
                        {" · "}{source.publisher}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </Card>
          ) : <Card><EmptyState title="Your schedule will appear here" description="Describe what you would like to plan, then ask the AI Farming Assistant to create your schedule." /></Card>}
          </section>

          <Card className="planner-tasks-section">
            <div className="card-heading">
              <div>
                <p className="eyebrow">Upcoming</p>
                <h2>Upcoming tasks</h2>
              </div>
            </div>
            {pendingTasks.length === 0 ? (
              <EmptyState
                title="No upcoming tasks"
                description="Ask the AI Farming Assistant to create personalized farming tasks."
              />
            ) : (
              <div className="stack">
                {pendingTasks.map((task) => (
                  <TaskCard
                    key={task.id}
                    task={task}
                    busy={actionBusyId === task.id}
                    editing={editingTaskId === task.id}
                    onEdit={() => setEditingTaskId(task.id)}
                    onCancelEdit={() => setEditingTaskId(null)}
                    onUpdate={updateTask}
                    onComplete={() => void updateTask(task.id, { status: "completed" })}
                    onPostpone={() => void postponeTask(task)}
                    onDelete={() => void deleteTask(task.id)}
                  />
                ))}
              </div>
            )}
          </Card>

          {completedTasks.length > 0 && (
            <Card>
              <div className="card-heading"><div><p className="eyebrow">History</p><h2>Completed tasks</h2></div></div>
              <div className="stack">
                {completedTasks.map((task) => (
                  <article key={task.id} className="planner-task completed">
                    <strong>{task.name}</strong>
                    <p>{task.description}</p>
                    <small>Completed {task.completedAt ? new Date(task.completedAt).toLocaleString() : ""}</small>
                  </article>
                ))}
              </div>
            </Card>
          )}
        </>
      )}
    </div>
  );
}

function TaskCard({
  task,
  busy,
  editing,
  onEdit,
  onCancelEdit,
  onUpdate,
  onComplete,
  onPostpone,
  onDelete
}: {
  task: FarmingTask;
  busy: boolean;
  editing: boolean;
  onEdit: () => void;
  onCancelEdit: () => void;
  onUpdate: (
    taskId: string,
    payload: {
      name?: string;
      description?: string;
      suggested_date?: string;
      frequency?: string;
      priority?: FarmingTaskPriority;
      status?: "pending" | "completed";
    }
  ) => Promise<void>;
  onComplete: () => void;
  onPostpone: () => void;
  onDelete: () => void;
}) {
  async function saveEdit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    await onUpdate(task.id, {
      name: String(form.get("name")).trim(),
      description: String(form.get("description")).trim(),
      suggested_date: String(form.get("suggestedDate")),
      frequency: String(form.get("frequency")).trim(),
      priority: String(form.get("priority")) as FarmingTaskPriority
    });
  }

  return (
    <article className={`planner-task priority-${task.priority}`}>
      <div className="planner-task-heading">
        <div>
          <p className="eyebrow">{task.priority} priority · {task.frequency}</p>
          <h3>{task.name}</h3>
        </div>
        <span className={task.sourceSupported ? "source-badge supported" : "source-badge"}>
          {task.sourceSupported ? "Source-supported" : "AI-generated suggestion"}
        </span>
      </div>
      <p>{task.description}</p>
      <p className="planner-task-date">Suggested date: {task.suggestedDate}</p>
      {task.sourceSupported && task.sourceIds.length > 0 && (
        <small>Source IDs: {task.sourceIds.join(", ")}</small>
      )}

      {editing ? (
        <form className="farm-form planner-edit-form" onSubmit={saveEdit}>
          <label>Task name<input name="name" required minLength={3} defaultValue={task.name} /></label>
          <label>Description<textarea name="description" required minLength={10} defaultValue={task.description} /></label>
          <div className="form-row">
            <label>Suggested date<input name="suggestedDate" type="date" required defaultValue={task.suggestedDate} /></label>
            <label>Frequency<input name="frequency" required defaultValue={task.frequency} /></label>
          </div>
          <label>
            Priority
            <select name="priority" defaultValue={task.priority}>
              <option value="low">Low</option>
              <option value="medium">Medium</option>
              <option value="high">High</option>
            </select>
          </label>
          <div className="location-actions">
            <button className="primary-button" disabled={busy}>Save task</button>
            <button type="button" className="secondary-button" onClick={onCancelEdit}>Cancel</button>
          </div>
        </form>
      ) : (
        <div className="location-actions">
          <button type="button" className="primary-button" onClick={onComplete} disabled={busy}>Complete</button>
          <button type="button" className="secondary-button" onClick={onPostpone} disabled={busy}>Postpone 7 days</button>
          <button type="button" className="secondary-button" onClick={onEdit} disabled={busy}>Edit</button>
          <button type="button" className="secondary-button danger-button" onClick={onDelete} disabled={busy}>Delete</button>
        </div>
      )}
    </article>
  );
}
