import { ResceneClient } from "@rescene/api-client";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AssetPreview } from "./AssetPreview";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("asset preview retries", () => {
  it("renders the image after two automatic retries", async () => {
    vi.useFakeTimers();
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreview")
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue({ url: "https://img.example/a.jpg", expires_at: "2026-01-01T01:00:00Z" });

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });

    expect(screen.getByRole("img", { name: "a.jpg" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /重试预览/ })).toBeNull();
  });

  it("shows the manual retry after three automatic failures", async () => {
    vi.useFakeTimers();
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreview").mockRejectedValue(new Error("offline"));

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });
    await act(async () => { await vi.advanceTimersByTimeAsync(1800); });

    expect(screen.getByRole("button", { name: "重试预览 a.jpg" })).toBeTruthy();
  });
});
