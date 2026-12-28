import {
  clearAuthenticatedSession,
  getSessionSnapshot,
  isCurrentSession,
  SessionChangedError,
  UNAUTHORIZED_EVENT
} from "../auth/session";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL ?? "/api/v1";

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number
  ) {
    super(message);
  }
}

async function responseError(response: Response): Promise<ApiError> {
  if (response.status === 401) {
    clearAuthenticatedSession();
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
  const body = (await response.json().catch(() => null)) as
    | { error?: { message?: string }; detail?: string | { msg?: string }[] }
    | null;
  const detail = Array.isArray(body?.detail)
    ? body.detail.map((item) => item.msg).filter(Boolean).join(", ")
    : body?.detail;
  return new ApiError(
    body?.error?.message ?? detail ?? "The request could not be completed.",
    response.status
  );
}

export async function request<T>(path: string, options: RequestInit = {}): Promise<T> {
  const session = getSessionSnapshot();
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    cache: options.cache ?? "no-store",
    headers: {
      "Content-Type": "application/json",
      ...(session.token ? { Authorization: `Bearer ${session.token}` } : {}),
      ...options.headers
    }
  });
  if (!isCurrentSession(session)) throw new SessionChangedError();

  if (!response.ok) throw await responseError(response);
  if (response.status === 204) return undefined as T;
  const body = await response.json() as T;
  if (!isCurrentSession(session)) throw new SessionChangedError();
  return body;
}

export async function streamRequest<TEvent>(
  path: string,
  options: RequestInit,
  onEvent: (event: TEvent) => void
): Promise<void> {
  const session = getSessionSnapshot();
  const response = await fetch(`${API_BASE_URL}${path}`, {
    ...options,
    cache: options.cache ?? "no-store",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
      ...(session.token ? { Authorization: `Bearer ${session.token}` } : {}),
      ...options.headers
    }
  });
  if (!isCurrentSession(session)) throw new SessionChangedError();
  if (!response.ok) throw await responseError(response);

  if (!response.headers.get("content-type")?.includes("text/event-stream")) {
    onEvent({ type: "complete", response: await response.json() } as TEvent);
    return;
  }

  if (!response.body) throw new Error("The chat stream returned an empty response.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  const dispatch = (frame: string) => {
    let eventName = "message";
    const data: string[] = [];
    for (const line of frame.split("\n")) {
      if (line.startsWith("event:")) eventName = line.slice(6).trim();
      if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
    }
    if (!data.length) return;
    const payload = JSON.parse(data.join("\n")) as Record<string, unknown>;
    if (eventName === "error") {
      throw new ApiError(
        typeof payload.detail === "string" ? payload.detail : "Unable to complete the chat response.",
        typeof payload.status === "number" ? payload.status : 500
      );
    }
    onEvent(
      (eventName === "message" ? payload : { type: eventName, ...payload }) as TEvent
    );
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (!isCurrentSession(session)) throw new SessionChangedError();
      buffer += decoder.decode(value, { stream: !done }).replace(/\r\n/g, "\n");
      let boundary = buffer.indexOf("\n\n");
      while (boundary >= 0) {
        dispatch(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf("\n\n");
      }
      if (done) {
        if (buffer.trim()) dispatch(buffer);
        return;
      }
    }
  } catch (error) {
    await reader.cancel(error);
    throw error;
  } finally {
    reader.releaseLock();
  }
}
