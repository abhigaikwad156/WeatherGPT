import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, vi } from "vitest";

import { weatherGptApi } from "../api/weatherGpt";
import { ChatPage } from "./ChatPage";

vi.mock("../api/weatherGpt", () => ({
  weatherGptApi: {
    sendMessage: vi.fn()
  }
}));

beforeEach(() => {
  vi.clearAllMocks();
});

test("renders assistant Markdown and clean source links", async () => {
  const sourceUrl = "https://www.fao.org/el-nino/en";
  vi.mocked(weatherGptApi.sendMessage).mockResolvedValue({
    conversationId: "conversation-1",
    message: {
      id: "message-1",
      role: "assistant",
      content: "## Farm plan\n\n**Status:** READY\n\n- Check moisture\n- Review forecast\n\n1. Irrigate only if needed\n\n[Read guidance](https://www.fao.org/el-nino/en)\n\n```text\n\\*keep literal\\*\n```",
      createdAt: "2026-11-20T00:00:00Z",
      metadata: {
        intent: "UNKNOWN",
        knowledgeSources: [{
          source_id: "fao-el-nino-preparedness",
          title: "El Niño | FAO",
          publisher: "Food and Agriculture Organization of the United Nations",
          source_institution: "Food and Agriculture Organization of the United Nations",
          publication_date: "2025",
          page_numbers: [12, 13],
          source_uri: sourceUrl
        }, {
          source_id: "fao-el-nino-preparedness",
          title: "El Niño | FAO",
          publisher: "Food and Agriculture Organization of the United Nations",
          source_uri: sourceUrl
        }]
      }
    }
  });

  render(<ChatPage />);
  fireEvent.change(screen.getByRole("textbox", { name: "Your weather question" }), {
    target: { value: "How can producers prepare?" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByRole("heading", { name: "Farm plan" })).toBeInTheDocument();
  expect(screen.getByText("Status:").tagName).toBe("STRONG");
  expect(screen.getByText("READY")).toBeInTheDocument();
  expect(screen.getAllByRole("listitem")).toHaveLength(4);
  expect(screen.getByRole("link", { name: "Read guidance" })).toHaveAttribute("href", sourceUrl);
  expect(screen.getByText("\\*keep literal\\*")).toBeInTheDocument();
  await waitFor(() => {
    expect(screen.getByRole("link", {
      name: /El Niño \| FAO — Food and Agriculture Organization of the United Nations · 2025 · pp\. 12, 13/
    })).toHaveAttribute("href", sourceUrl);
  });
});

test("keeps user Markdown and code characters as plain text", async () => {
  vi.mocked(weatherGptApi.sendMessage).mockResolvedValue({
    conversationId: "conversation-3",
    message: {
      id: "message-3",
      role: "assistant",
      content: "Received.",
      createdAt: "2026-11-20T00:00:00Z",
      metadata: { intent: "UNKNOWN", knowledgeSources: [] }
    }
  });

  render(<ChatPage />);
  fireEvent.change(screen.getByRole("textbox", { name: "Your weather question" }), {
    target: { value: "# Do not render\n- this as a list\n```text\n\\*literal\\*\n```" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByText((_, element) => (
    element?.tagName === "P"
    && element.textContent === "# Do not render\n- this as a list\n```text\n\\*literal\\*\n```"
  ))).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "Do not render" })).not.toBeInTheDocument();
});

test("shows an empty source state when no documents were retrieved", async () => {
  vi.mocked(weatherGptApi.sendMessage).mockResolvedValue({
    conversationId: "conversation-2",
    message: {
      id: "message-2",
      role: "assistant",
      content: "No verified agricultural source was retrieved.",
      createdAt: "2026-11-20T00:00:00Z",
      metadata: {
        intent: "UNKNOWN",
        knowledgeSources: []
      }
    }
  });

  render(<ChatPage />);
  fireEvent.change(screen.getByRole("textbox", { name: "Your weather question" }), {
    target: { value: "What is the answer?" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByText("No sources retrieved")).toBeInTheDocument();
});
