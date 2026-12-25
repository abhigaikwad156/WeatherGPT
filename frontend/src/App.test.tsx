import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach } from "vitest";

import { App } from "./App";
import { ACCESS_TOKEN_STORAGE_KEY, clearAuthenticatedSession } from "./auth/session";

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

test("renders the login screen", () => {
  render(<MemoryRouter initialEntries={["/login"]}><App /></MemoryRouter>);
  expect(screen.getByRole("heading", { name: "Sign in to your account" })).toBeInTheDocument();
});

test("shows the public landing page at the development server root", () => {
  render(<MemoryRouter initialEntries={["/"]}><App /></MemoryRouter>);
  expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent("WEATHERGPT");
  expect(screen.getByRole("link", { name: /create your account/i })).toHaveAttribute("href", "/register");
});

test("does not load the dashboard without an access token", () => {
  render(<MemoryRouter initialEntries={["/dashboard"]}><App /></MemoryRouter>);
  expect(screen.getByRole("heading", { name: "Sign in to your account" })).toBeInTheDocument();
});

test("still blocks a protected URL after logout and a browser refresh", () => {
  localStorage.setItem(ACCESS_TOKEN_STORAGE_KEY, "access-token");
  clearAuthenticatedSession();

  render(<MemoryRouter initialEntries={["/dashboard"]}><App /></MemoryRouter>);

  expect(screen.getByRole("heading", { name: "Sign in to your account" })).toBeInTheDocument();
});
