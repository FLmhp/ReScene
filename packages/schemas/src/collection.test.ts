import { describe, expect, it } from "vitest";
import {
  DEFAULT_ASSET_PREFS, DEFAULT_PROJECT_PREFS, arrangeAssets, arrangeProjects, parseAssetPrefs, parseProjectPrefs, projectState,
} from "./collection";
import type { Asset, ProjectSummary } from "./index";

const job = (status: string, updated: string) => ({ status, updated_at: updated }) as unknown as NonNullable<ProjectSummary["latest_job"]>;
const project = (name: string, extra: Partial<ProjectSummary> = {}): ProjectSummary => ({
  id: name, name, owner_id: "u", effective_role: "owner", created_at: "2026-01-01T00:00:00Z",
  asset_count: 0, job_count: 0, has_active_jobs: false, cover: null, latest_job: null, ...extra,
});
const asset = (id: string, filename: string, size: number, status: Asset["status"] = "READY"): Asset => ({ id, filename, size, status });
const base = { query: "", filter: "all", sort: "name", direction: "asc" } as const;

describe("project collection", () => {
  const items = [
    project("b", { asset_count: 2, latest_job: job("FAILED", "2026-03-01T00:00:00Z") }),
    project("a", { asset_count: 2, latest_job: job("RUNNING", "2026-02-01T00:00:00Z") }),
    project("c", { asset_count: 9, latest_job: job("SUCCEEDED", "2026-04-01T00:00:00Z") }),
    project("d", { latest_job: job("CANCELLED", "2026-05-01T00:00:00Z") }),
  ];

  it("keeps the loaded order for equal sort keys in both directions", () => {
    expect(arrangeProjects(items, { ...base, sort: "assets", direction: "asc" }).map(p => p.name)).toEqual(["d", "b", "a", "c"]);
    expect(arrangeProjects(items, { ...base, sort: "assets", direction: "desc" }).map(p => p.name)).toEqual(["c", "b", "a", "d"]);
  });

  it("maps cancelled and missing jobs to idle and filters by state", () => {
    expect(projectState(items[3])).toBe("idle");
    expect(arrangeProjects(items, { ...base, filter: "idle" }).map(p => p.name)).toEqual(["d"]);
    expect(arrangeProjects(items, { ...base, sort: "status" }).map(p => p.name)).toEqual(["b", "a", "c", "d"]);
  });

  it("orders by latest activity with a missing job falling back to creation time", () => {
    const rows = [project("old", { created_at: "2026-01-01T00:00:00Z" }), project("busy", { latest_job: job("RUNNING", "2026-06-01T00:00:00Z") })];
    expect(arrangeProjects(rows, { ...base, sort: "updated", direction: "desc" }).map(p => p.name)).toEqual(["busy", "old"]);
  });

  it("sorts names with numeric awareness", () => {
    const rows = ["项目 10", "项目 2"].map(n => project(n));
    expect(arrangeProjects(rows, base).map(p => p.name)).toEqual(["项目 2", "项目 10"]);
  });
});

describe("asset collection", () => {
  const items = [asset("1", "b.jpg", 5), asset("2", "a.jpg", 5, "FAILED"), asset("3", "c.jpg", 9)];
  const selected = new Set(["3"]);

  it("filters by selection and failure and ignores case in search", () => {
    expect(arrangeAssets(items, { ...base, filter: "selected", selected }).map(a => a.id)).toEqual(["3"]);
    expect(arrangeAssets(items, { ...base, filter: "unselected", selected }).map(a => a.id)).toEqual(["2", "1"]);
    expect(arrangeAssets(items, { ...base, filter: "failed", selected }).map(a => a.id)).toEqual(["2"]);
    expect(arrangeAssets(items, { ...base, query: "B.JPG", selected }).map(a => a.id)).toEqual(["1"]);
  });

  it("puts failed uploads first and breaks size ties by loaded order", () => {
    expect(arrangeAssets(items, { ...base, sort: "status", selected }).map(a => a.id)).toEqual(["2", "1", "3"]);
    expect(arrangeAssets(items, { ...base, sort: "size", direction: "desc", selected }).map(a => a.id)).toEqual(["3", "1", "2"]);
  });
});

describe("saved preferences", () => {
  it("falls back for missing, corrupt or unknown stored values", () => {
    expect(parseProjectPrefs(null)).toEqual(DEFAULT_PROJECT_PREFS);
    expect(parseProjectPrefs("{oops")).toEqual(DEFAULT_PROJECT_PREFS);
    expect(parseAssetPrefs('"text"')).toEqual(DEFAULT_ASSET_PREFS);
    expect(parseAssetPrefs(JSON.stringify({ view: "gone", sort: "gone", direction: "asc" }))).toEqual(DEFAULT_ASSET_PREFS);
  });

  it("keeps a valid view when the saved sort is no longer offered", () => {
    expect(parseProjectPrefs(JSON.stringify({ view: "tiles", sort: "gone", direction: "asc" }))).toEqual({ ...DEFAULT_PROJECT_PREFS, view: "tiles" });
  });

  it("uses the sort's default direction when the stored one is invalid", () => {
    expect(parseProjectPrefs(JSON.stringify({ view: "list", sort: "name", direction: "sideways" })).direction).toBe("asc");
    expect(parseAssetPrefs(JSON.stringify({ view: "small", sort: "size", direction: "asc" }))).toEqual({ view: "small", sort: "size", direction: "asc" });
  });
});
