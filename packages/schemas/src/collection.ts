import type { Asset, ProjectSummary } from "./index";

/** View modes, sort keys and filters shared by the project library and the material list on every client. */

export const PROJECT_VIEWS = [
  { id: "compact", label: "紧凑列表" },
  { id: "list", label: "列表" },
  { id: "detail", label: "详细信息" },
  { id: "tiles", label: "平铺" },
] as const;
export const ASSET_VIEWS = [
  { id: "small", label: "小图" },
  { id: "large", label: "大图" },
  { id: "list", label: "列表" },
  { id: "detail", label: "详细信息" },
] as const;

export type ProjectView = (typeof PROJECT_VIEWS)[number]["id"];
export type AssetView = (typeof ASSET_VIEWS)[number]["id"];

export type SortDirection = "asc" | "desc";

export const PROJECT_SORTS = [
  { id: "updated", label: "最近更新", direction: "desc" },
  { id: "created", label: "创建时间", direction: "desc" },
  { id: "name", label: "名称", direction: "asc" },
  { id: "assets", label: "素材数量", direction: "desc" },
  { id: "jobs", label: "任务数量", direction: "desc" },
  { id: "status", label: "状态", direction: "asc" },
  { id: "role", label: "我的角色", direction: "asc" },
] as const;
export const ASSET_SORTS = [
  { id: "name", label: "文件名", direction: "asc" },
  { id: "size", label: "文件大小", direction: "desc" },
  { id: "status", label: "上传失败优先", direction: "asc" },
  { id: "selected", label: "已选优先", direction: "desc" },
] as const;

export type ProjectSortKey = (typeof PROJECT_SORTS)[number]["id"];
export type AssetSortKey = (typeof ASSET_SORTS)[number]["id"];

export const PROJECT_FILTERS = [
  { id: "all", label: "全部状态" },
  { id: "running", label: "重建中" },
  { id: "done", label: "已完成" },
  { id: "failed", label: "失败" },
  { id: "idle", label: "未开始" },
] as const;
export const ASSET_FILTERS = [
  { id: "all", label: "全部素材" },
  { id: "selected", label: "已选" },
  { id: "unselected", label: "未选" },
  { id: "failed", label: "上传失败" },
] as const;

export type ProjectFilter = (typeof PROJECT_FILTERS)[number]["id"];
export type AssetFilter = (typeof ASSET_FILTERS)[number]["id"];

export interface CollectionPrefs<V extends string, S extends string> {
  view: V;
  sort: S;
  direction: SortDirection;
}

export const DEFAULT_PROJECT_PREFS: CollectionPrefs<ProjectView, ProjectSortKey> = { view: "list", sort: "updated", direction: "desc" };
export const DEFAULT_ASSET_PREFS: CollectionPrefs<AssetView, AssetSortKey> = { view: "large", sort: "name", direction: "asc" };

export const PROJECT_PREFS_KEY = "rescene-project-view";
export const ASSET_PREFS_KEY = "rescene-asset-view";

function parsePrefs<V extends string, S extends string>(
  raw: string | null | undefined,
  views: readonly { id: V }[],
  sorts: readonly { id: S; direction: SortDirection }[],
  fallback: CollectionPrefs<V, S>,
): CollectionPrefs<V, S> {
  if (!raw) return fallback;
  let value: unknown;
  try { value = JSON.parse(raw); } catch { return fallback; }
  if (typeof value !== "object" || value === null) return fallback;
  const { view, sort, direction } = value as Record<string, unknown>;
  const knownView = views.find(item => item.id === view);
  const knownSort = sorts.find(item => item.id === sort);
  return {
    view: knownView ? knownView.id : fallback.view,
    sort: knownSort ? knownSort.id : fallback.sort,
    direction: knownSort && (direction === "asc" || direction === "desc") ? direction : (knownSort?.direction ?? fallback.direction),
  };
}

export const parseProjectPrefs = (raw: string | null | undefined) =>
  parsePrefs(raw, PROJECT_VIEWS, PROJECT_SORTS, DEFAULT_PROJECT_PREFS);
export const parseAssetPrefs = (raw: string | null | undefined) =>
  parsePrefs(raw, ASSET_VIEWS, ASSET_SORTS, DEFAULT_ASSET_PREFS);

export function defaultDirection(sorts: readonly { id: string; direction: SortDirection }[], sort: string): SortDirection {
  return sorts.find(item => item.id === sort)?.direction ?? "asc";
}

export function projectState(summary: ProjectSummary | undefined): Exclude<ProjectFilter, "all"> {
  const status = summary?.latest_job?.status;
  if (!status) return "idle";
  if (status === "SUCCEEDED") return "done";
  if (status === "FAILED") return "failed";
  if (status === "CANCELLED") return "idle";
  return "running";
}

const STATE_RANK = { failed: 0, running: 1, done: 2, idle: 3 } as const;
const ROLE_RANK = { owner: 0, admin: 1, member: 2, viewer: 3 } as const;

function time(value: string | null | undefined): number {
  if (!value) return 0;
  const parsed = Date.parse(value);
  return Number.isNaN(parsed) ? 0 : parsed;
}

function projectKey(project: ProjectSummary, sort: ProjectSortKey): string | number {
  switch (sort) {
    case "updated": return Math.max(time(project.latest_job?.updated_at), time(project.created_at));
    case "created": return time(project.created_at);
    case "name": return project.name;
    case "assets": return project.asset_count;
    case "jobs": return project.job_count;
    case "status": return STATE_RANK[projectState(project)];
    case "role": return ROLE_RANK[project.effective_role];
  }
}

function compare(a: string | number, b: string | number): number {
  return typeof a === "string" && typeof b === "string" ? a.localeCompare(b, "zh-CN", { numeric: true }) : (a as number) - (b as number);
}

export interface ProjectQuery { query: string; filter: ProjectFilter; sort: ProjectSortKey; direction: SortDirection }

/** Filter, search and order the loaded projects; ties keep the loaded order so the list never reshuffles. */
export function arrangeProjects<T extends ProjectSummary>(items: readonly T[], { query, filter, sort, direction }: ProjectQuery): T[] {
  const needle = query.trim().toLowerCase();
  const sign = direction === "asc" ? 1 : -1;
  return items
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => (!needle || item.name.toLowerCase().includes(needle)) && (filter === "all" || projectState(item) === filter))
    .sort((x, y) => sign * compare(projectKey(x.item, sort), projectKey(y.item, sort)) || x.index - y.index)
    .map(({ item }) => item);
}

export interface AssetQuery {
  query: string; filter: AssetFilter; sort: AssetSortKey; direction: SortDirection;
  selected: ReadonlySet<string>;
}

export function arrangeAssets<T extends Asset>(items: readonly T[], { query, filter, sort, direction, selected }: AssetQuery): T[] {
  const needle = query.trim().toLowerCase();
  const sign = direction === "asc" ? 1 : -1;
  const key = (asset: T): string | number => {
    switch (sort) {
      case "name": return asset.filename;
      case "size": return asset.size;
      case "status": return asset.status === "FAILED" ? 0 : asset.status === "UPLOADING" ? 1 : 2;
      case "selected": return selected.has(asset.id) ? 1 : 0;
    }
  };
  return items
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => {
      if (needle && !item.filename.toLowerCase().includes(needle)) return false;
      if (filter === "selected") return selected.has(item.id);
      if (filter === "unselected") return !selected.has(item.id);
      if (filter === "failed") return item.status === "FAILED";
      return true;
    })
    .sort((x, y) => sign * compare(key(x.item), key(y.item)) || x.index - y.index)
    .map(({ item }) => item);
}

export function collectionSummary(shown: number, total: number, noun: string, sortLabel: string, direction: SortDirection): string {
  return `${shown} / ${total} ${noun} · 按${sortLabel}${direction === "asc" ? "升序" : "降序"}`;
}
