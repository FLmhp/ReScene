import { ResceneApiError, ResceneClient } from "@rescene/api-client";
import { act, cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AssetPreview } from "./AssetPreview";
import { previewUrl } from "./previewBatch";

type PreviewItem = { asset_id: string; url: string; expires_at: string };

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe("asset preview retries", () => {
  it("renders the image after two automatic retries", async () => {
    vi.useFakeTimers();
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreviews")
      .mockRejectedValueOnce(new Error("offline"))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValue([{ asset_id: "a1", url: "https://img.example/a.jpg", expires_at: "2026-01-01T01:00:00Z" }]);

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });

    expect(screen.getByRole("img", { name: "a.jpg" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /重试预览/ })).toBeNull();
  });

  it("shows the manual retry after three automatic failures", async () => {
    vi.useFakeTimers();
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreviews").mockRejectedValue(new Error("offline"));

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    await act(async () => { await vi.advanceTimersByTimeAsync(600); });
    await act(async () => { await vi.advanceTimersByTimeAsync(1800); });

    expect(screen.getByRole("button", { name: "重试预览 a.jpg" })).toBeTruthy();
  });

  it("coalesces visible previews into one batch request", async () => {
    const client = new ResceneClient("https://api.example");
    const spy = vi.spyOn(client, "getAssetPreviews").mockImplementation(async (ids) =>
      ids.map((id) => ({ asset_id: id, url: `https://img.example/${id}.jpg`, expires_at: "2026-01-01T01:00:00Z" }))
    );

    render(<>
      <AssetPreview client={client} id="a1" filename="a1.jpg" ready />
      <AssetPreview client={client} id="a2" filename="a2.jpg" ready />
    </>);

    expect(await screen.findByRole("img", { name: "a1.jpg" })).toBeTruthy();
    expect(await screen.findByRole("img", { name: "a2.jpg" })).toBeTruthy();
    expect(spy).toHaveBeenCalledTimes(1);
    expect(new Set(spy.mock.calls[0][0])).toEqual(new Set(["a1", "a2"]));
  });

  it("falls back to single previews only when the batch route is absent", async () => {
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreviews").mockRejectedValue(new ResceneApiError(404, "Not found"));
    const single = vi.spyOn(client, "getAssetPreview").mockResolvedValue({
      url: "https://img.example/a.jpg",
      expires_at: "2026-01-01T01:00:00Z",
    });

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);

    expect(await screen.findByRole("img", { name: "a.jpg" })).toBeTruthy();
    expect(single).toHaveBeenCalledWith("a1");
  });

  it("does not fall back for other batch errors", async () => {
    vi.useFakeTimers();
    const client = new ResceneClient("https://api.example");
    vi.spyOn(client, "getAssetPreviews").mockRejectedValue(new ResceneApiError(503, "Unavailable"));
    const single = vi.spyOn(client, "getAssetPreview");

    render(<AssetPreview client={client} id="a1" filename="a.jpg" ready />);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });

    expect(single).not.toHaveBeenCalled();
    expect(screen.queryByRole("img")).toBeNull();
  });

  it("rejects queued previews when the account changes before dispatch", async () => {
    const client = new ResceneClient("https://api.example", "alice");
    const spy = vi.spyOn(client, "getAssetPreviews");

    const request = previewUrl(client, "a1");
    client.setToken("bob");

    await expect(request).rejects.toThrow("preview request superseded");
    expect(spy).not.toHaveBeenCalled();
  });

  it("rejects in-flight previews when the account changes before results arrive", async () => {
    const client = new ResceneClient("https://api.example", "alice");
    let resolveBatch!: (items: PreviewItem[]) => void;
    const spy = vi.spyOn(client, "getAssetPreviews").mockImplementation(
      () => new Promise<PreviewItem[]>((resolve) => { resolveBatch = resolve; })
    );

    const request = previewUrl(client, "a1");
    await Promise.resolve();
    expect(spy).toHaveBeenCalledTimes(1);
    client.setToken("bob");
    resolveBatch([{ asset_id: "a1", url: "https://img.example/a.jpg", expires_at: "2026-01-01T01:00:00Z" }]);

    await expect(request).rejects.toThrow("preview request superseded");
  });
});
