"use client";

import type { ResceneClient } from "@rescene/api-client";
import {
  JOB_STATUS_LABELS, RECONSTRUCTION_PROFILES, formatDateTime,
  type EffectiveRole, type Project, type ProjectSortKey, type ProjectSummary, type SortDirection,
} from "@rescene/schemas";
import { useEffect, useRef, useState } from "react";
import { AssetPreview } from "./AssetPreview";

const ROLE_LABELS: Record<EffectiveRole, string> = {
  owner: "所有者", admin: "管理员", member: "成员", viewer: "只读成员",
};

export type ProjectCardView = "compact" | "list" | "tiles";

function updatedLabel(summary: ProjectSummary): string {
  const value = formatDateTime(summary.latest_job?.updated_at ?? summary.created_at);
  return value ? `更新 ${value}` : "";
}

export function ProjectCard({ client, project, summary, onOpen, view = "list" }: {
  client: ResceneClient; project: Project; summary?: ProjectSummary; onOpen: () => void; view?: ProjectCardView;
}) {
  const [fetched, setFetched] = useState<ProjectSummary | null>(null);
  const host = useRef<HTMLElement>(null);
  const needsSummary = summary === undefined;
  useEffect(() => {
    if (!needsSummary) return;
    let active = true;
    const load = () => { void client.getProjectSummary(project.id).then((value) => { if (active) setFetched(value); }).catch(() => undefined); };
    if (typeof IntersectionObserver === "undefined" || !host.current) { load(); return () => { active = false; }; }
    const observer = new IntersectionObserver(([entry]) => {
      if (entry?.isIntersecting) { load(); observer.disconnect(); }
    });
    observer.observe(host.current);
    return () => { active = false; observer.disconnect(); };
  }, [client, needsSummary, project.id]);
  const detail = summary ?? fetched;
  const cover = detail?.cover;
  const job = detail?.latest_job;
  const updated = detail ? updatedLabel(detail) : "";
  return <article className={`project-card project-card-${view}`} ref={host} data-status={job?.status}>
    {view !== "compact" && (
      <div className="project-cover">
        {cover
          ? <AssetPreview client={client} id={cover.id} filename={cover.filename} ready />
          : <span className="project-cover-fallback" aria-hidden="true">{project.name.slice(0, 1)}</span>}
      </div>
    )}
    <div className="project-card-body">
      <h2><button type="button" onClick={onOpen}>{project.name}</button></h2>
      {view !== "compact" && (
        <>
          <p className="project-card-meta">
            <span className="role-chip" data-role={project.effective_role}>{ROLE_LABELS[project.effective_role]}</span>
            <span>{detail ? `${detail.asset_count} 张素材${updated ? ` · ${updated}` : ""}` : "查看素材"}</span>
          </p>
          {job ? <p className="project-last-job"><span className="status-chip" data-status={job.status}>{JOB_STATUS_LABELS[job.status]}</span><span>{RECONSTRUCTION_PROFILES[job.profile].title}</span></p> : <p className="project-last-job"><span className="status-chip">未开始</span></p>}
        </>
      )}
    </div>
    {view === "compact" ? (
      <span className="project-card-end">
        <span className="status-chip" data-status={job?.status}>{job ? JOB_STATUS_LABELS[job.status] : "未开始"}</span>
        <span className="project-chevron" aria-hidden="true">›</span>
      </span>
    ) : <span className="project-chevron" aria-hidden="true">›</span>}
  </article>;
}

const PROJECT_COLUMNS: readonly { key: ProjectSortKey; label: string; numeric?: boolean }[] = [
  { key: "name", label: "名称" },
  { key: "status", label: "状态" },
  { key: "assets", label: "素材", numeric: true },
  { key: "jobs", label: "任务", numeric: true },
  { key: "role", label: "我的角色" },
  { key: "updated", label: "更新时间" },
  { key: "created", label: "创建时间" },
];

/** The project library as one table; every column maps to a real summary field. */
export function ProjectTable({ client, projects, sort, direction, onSort, onOpen }: {
  client: ResceneClient; projects: readonly ProjectSummary[];
  sort: ProjectSortKey; direction: SortDirection;
  onSort: (key: ProjectSortKey) => void; onOpen: (id: string) => void;
}) {
  return <div className="collection-table-wrap">
    <table className="collection-table project-table">
      <thead>
        <tr>
          {PROJECT_COLUMNS.map((column) => (
            <th key={column.key} scope="col" className={column.numeric ? "num" : undefined}
              aria-sort={sort === column.key ? (direction === "asc" ? "ascending" : "descending") : undefined}>
              <button type="button" onClick={() => onSort(column.key)}>
                {column.label}
                {sort === column.key ? <span aria-hidden="true">{direction === "asc" ? "↑" : "↓"}</span> : null}
              </button>
            </th>
          ))}
        </tr>
      </thead>
      <tbody>
        {projects.map((project) => {
          const job = project.latest_job;
          const updated = formatDateTime(job?.updated_at ?? project.created_at);
          const created = formatDateTime(project.created_at);
          return (
            <tr key={project.id} data-status={job?.status}>
              <td>
                <span className="collection-name">
                  <span className="collection-thumb">
                    {project.cover
                      ? <AssetPreview client={client} id={project.cover.id} filename={project.cover.filename} ready />
                      : <span className="collection-thumb-fallback" aria-hidden="true">{project.name.slice(0, 1)}</span>}
                  </span>
                  <button type="button" className="collection-open" onClick={() => onOpen(project.id)}>{project.name}</button>
                </span>
              </td>
              <td><span className="status-chip" data-status={job?.status}>{job ? JOB_STATUS_LABELS[job.status] : "未开始"}</span></td>
              <td className="num">{project.asset_count}</td>
              <td className="num">{project.job_count}</td>
              <td>{ROLE_LABELS[project.effective_role]}</td>
              <td>{updated || "—"}</td>
              <td>{created || "—"}</td>
            </tr>
          );
        })}
      </tbody>
    </table>
  </div>;
}
