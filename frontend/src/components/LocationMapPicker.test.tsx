import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import { weatherGptApi } from "../api/weatherGpt";
import type { GeocodedPlace } from "../api/types";
import { LocationMapPicker, type FarmLocationSelection } from "./LocationMapPicker";

const mapState = vi.hoisted(() => ({
  click: undefined as
    | ((event: { latlng: { lat: number; lng: number } }) => void)
    | undefined,
  initialCenter: undefined as [number, number] | undefined,
  initialZoom: undefined as number | undefined,
  map: { flyTo: vi.fn(), getZoom: () => 5 },
  dragEnd: undefined as
    | ((event: { target: { getLatLng: () => { lat: number; lng: number } } }) => void)
    | undefined
}));

vi.mock("react-leaflet", async () => {
  const React = await import("react");
  return {
    MapContainer: ({
      children,
      center,
      zoom
    }: {
      children: ReactNode;
      center: [number, number];
      zoom: number;
    }) => {
      mapState.initialCenter = center;
      mapState.initialZoom = zoom;
      return React.createElement(
        "div",
        { "data-testid": "map" },
        React.createElement(
          "button",
          {
            type: "button",
            onClick: () =>
              mapState.click?.({ latlng: { lat: 18.5204, lng: 73.8567 } })
          },
          "Select map point"
        ),
        children
      );
    },
    Marker: ({
      position,
      draggable,
      eventHandlers
    }: {
      position: [number, number];
      draggable?: boolean;
      eventHandlers?: {
        dragend: (event: {
          target: { getLatLng: () => { lat: number; lng: number } };
        }) => void;
      };
    }) => {
      mapState.dragEnd = eventHandlers?.dragend;
      return React.createElement(
        "button",
        {
          type: "button",
          "data-testid": "map-marker",
          "data-draggable": String(draggable),
          onClick: () =>
            mapState.dragEnd?.({
              target: {
                getLatLng: () => ({ lat: 19.8762, lng: 75.3433 })
              }
            })
        },
        position.join(",")
      );
    },
    TileLayer: () => null,
    useMapEvents: (handlers: {
      click: (event: { latlng: { lat: number; lng: number } }) => void;
    }) => {
      mapState.click = handlers.click;
      return mapState.map;
    }
  };
});

vi.mock("../api/weatherGpt", () => ({
  weatherGptApi: {
    searchLocations: vi.fn(),
    reverseGeocodeLocation: vi.fn()
  }
}));

vi.mock("./LocationConsent", () => ({
  LocationConsent: () => <p>Use my current location (optional)</p>
}));

function renderPicker(props: {
  onConfirm?: (selection: FarmLocationSelection) => void;
  onCancel?: () => void;
} = {}) {
  return render(
    <LocationMapPicker
      onConfirm={props.onConfirm ?? vi.fn()}
      onCancel={props.onCancel ?? vi.fn()}
    />
  );
}

beforeEach(() => {
  mapState.click = undefined;
  mapState.initialCenter = undefined;
  mapState.initialZoom = undefined;
  vi.mocked(weatherGptApi.searchLocations).mockReset();
  vi.mocked(weatherGptApi.reverseGeocodeLocation).mockReset();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

test("does not search until the query contains three characters", async () => {
  vi.useFakeTimers();
  renderPicker();

  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Sa" }
  });
  await act(async () => {
    vi.advanceTimersByTime(500);
  });

  expect(weatherGptApi.searchLocations).not.toHaveBeenCalled();
  vi.useRealTimers();
});

test("debounces autocomplete searches", async () => {
  vi.useFakeTimers();
  vi.mocked(weatherGptApi.searchLocations).mockResolvedValue([]);
  renderPicker();

  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Satara" }
  });
  await act(async () => {
    vi.advanceTimersByTime(399);
  });
  expect(weatherGptApi.searchLocations).not.toHaveBeenCalled();

  await act(async () => {
    vi.advanceTimersByTime(1);
  });
  expect(weatherGptApi.searchLocations).toHaveBeenCalledWith("Satara");
  vi.useRealTimers();
});

test("ignores a stale autocomplete response", async () => {
  vi.useFakeTimers();
  let resolveFirst: (places: GeocodedPlace[]) => void = () => undefined;
  let resolveSecond: (places: GeocodedPlace[]) => void = () => undefined;
  vi.mocked(weatherGptApi.searchLocations)
    .mockImplementationOnce(() => new Promise((resolve) => { resolveFirst = resolve; }))
    .mockImplementationOnce(() => new Promise((resolve) => { resolveSecond = resolve; }));
  renderPicker();
  const input = screen.getByRole("searchbox", { name: /search village/i });

  fireEvent.change(input, { target: { value: "Sat" } });
  await act(async () => { vi.advanceTimersByTime(400); });
  fireEvent.change(input, { target: { value: "Satara" } });
  await act(async () => { vi.advanceTimersByTime(400); });

  await act(async () => {
    resolveFirst([{ latitude: "18", longitude: "74", location_name: "Old result", city: null, district: null }]);
  });
  expect(screen.queryByText("Old result")).not.toBeInTheDocument();

  await act(async () => {
    resolveSecond([{ latitude: "17.68", longitude: "74.02", location_name: "Satara, Maharashtra", city: "Satara", district: null }]);
    await Promise.resolve();
  });
  expect(screen.getByText("Satara, Maharashtra")).toBeInTheDocument();
  vi.useRealTimers();
});

test("clearing the query clears autocomplete suggestions", async () => {
  vi.mocked(weatherGptApi.searchLocations).mockResolvedValue([
    { latitude: "18", longitude: "74", location_name: "Satara", city: "Satara", district: null }
  ]);
  renderPicker();
  const input = screen.getByRole("searchbox", { name: /search village/i });
  fireEvent.change(input, { target: { value: "Satara" } });
  await waitFor(() => expect(screen.getByRole("listbox")).toBeInTheDocument());
  fireEvent.change(input, { target: { value: "" } });
  expect(screen.queryByRole("listbox")).not.toBeInTheDocument();
  expect(weatherGptApi.searchLocations).toHaveBeenCalledOnce();
});

test("shows an empty-results message after autocomplete returns no places", async () => {
  vi.mocked(weatherGptApi.searchLocations).mockResolvedValue([]);
  renderPicker();
  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Unknown" }
  });

  expect(await screen.findByText(/no matching places/i)).toBeInTheDocument();
});

test("opens on Maharashtra when no farm location is selected", () => {
  renderPicker();

  expect(screen.queryByTestId("map")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  expect(mapState.initialCenter).toEqual([19.7515, 75.7139]);
  expect(mapState.initialZoom).toBe(6);
});

test("selects map coordinates and confirms them without GPS", () => {
  const onConfirm = vi.fn();
  renderPicker({ onConfirm });

  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  fireEvent.click(screen.getByRole("button", { name: "Select map point" }));

  expect(screen.getByText("Latitude: 18.520400")).toBeInTheDocument();
  expect(screen.getByText("Longitude: 73.856700")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected location" }));
  expect(onConfirm).toHaveBeenCalledWith({
    latitude: 18.5204,
    longitude: 73.8567,
    location_name: null
  });
});

test("uses search coordinates and the returned locality name", async () => {
  vi.mocked(weatherGptApi.searchLocations).mockResolvedValue([
    {
      latitude: "18.5204",
      longitude: "73.8567",
      location_name: "Pune, Maharashtra",
      city: "Pune",
      district: "Pune District"
    }
  ]);
  const onConfirm = vi.fn();
  renderPicker({ onConfirm });

  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Pune" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  fireEvent.click(await screen.findByRole("button", { name: /Pune, Maharashtra/ }));
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected location" }));

  expect(weatherGptApi.searchLocations).toHaveBeenCalledWith("Pune");
  expect(onConfirm).toHaveBeenCalledWith({
    latitude: 18.5204,
    longitude: 73.8567,
    location_name: "Pune, Maharashtra"
  });
});

test("moves the marker to exact coordinates and clears the stale place name", () => {
  const onConfirm = vi.fn();
  renderPicker({ onConfirm });

  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  fireEvent.click(screen.getByRole("button", { name: "Select map point" }));
  fireEvent.click(screen.getByTestId("map-marker"));
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected location" }));

  expect(screen.getByTestId("map-marker")).toHaveAttribute("data-draggable", "true");
  expect(onConfirm).toHaveBeenCalledWith({
    latitude: 19.8762,
    longitude: 75.3433,
    location_name: null
  });
});

test("keeps selected coordinates when reverse geocoding fails", async () => {
  vi.mocked(weatherGptApi.reverseGeocodeLocation).mockRejectedValue(new Error("provider unavailable"));
  const onConfirm = vi.fn();
  renderPicker({ onConfirm });
  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  fireEvent.click(screen.getByRole("button", { name: "Select map point" }));
  fireEvent.click(screen.getByRole("button", { name: "Find nearby place" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Place details could not be resolved. The selected coordinates are unchanged."
  );
  fireEvent.click(screen.getByRole("button", { name: "Confirm selected location" }));

  expect(onConfirm).toHaveBeenCalledWith({
    latitude: 18.5204,
    longitude: 73.8567,
    location_name: null
  });
});

test("keeps manual map selection available when place search fails", async () => {
  vi.mocked(weatherGptApi.searchLocations).mockRejectedValue(new Error("provider unavailable"));
  renderPicker();
  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Pune" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));

  expect(await screen.findByRole("alert")).toHaveTextContent(/search is temporarily unavailable/i);
  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  fireEvent.click(screen.getByRole("button", { name: "Select map point" }));
  expect(screen.getByText("Latitude: 18.520400")).toBeInTheDocument();
});

test("rejects invalid search coordinates without confirming them", async () => {
  vi.mocked(weatherGptApi.searchLocations).mockResolvedValue([
    {
      latitude: "91",
      longitude: "73.8567",
      location_name: "Invalid result",
      city: null,
      district: null
    }
  ]);
  const onConfirm = vi.fn();
  renderPicker({ onConfirm });
  fireEvent.change(screen.getByRole("searchbox", { name: /search village/i }), {
    target: { value: "Invalid" }
  });
  fireEvent.click(screen.getByRole("button", { name: "Search" }));
  fireEvent.click(await screen.findByRole("button", { name: /Invalid result/ }));

  await waitFor(() =>
    expect(screen.getByRole("alert")).toHaveTextContent(/invalid coordinates/i)
  );
  expect(screen.queryByText("Latitude: 91.000000")).not.toBeInTheDocument();
  expect(onConfirm).not.toHaveBeenCalled();
});

test("cancel leaves the selection uncommitted", () => {
  const onConfirm = vi.fn();
  const onCancel = vi.fn();
  renderPicker({ onConfirm, onCancel });
  fireEvent.click(screen.getByRole("button", { name: "Pick on Map" }));
  fireEvent.click(screen.getByRole("button", { name: "Select map point" }));
  fireEvent.click(screen.getByRole("button", { name: "Cancel" }));

  expect(onCancel).toHaveBeenCalledOnce();
  expect(onConfirm).not.toHaveBeenCalled();
});
