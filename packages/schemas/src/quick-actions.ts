export const QUICK_ACTIONS = [
  { id: "new-project", label: "新建项目" },
  { id: "claim-invite", label: "领取邀请" },
  { id: "projects", label: "项目列表" },
  { id: "notifications", label: "通知" },
  { id: "settings", label: "设置" },
] as const;

export type QuickActionDestination = (typeof QUICK_ACTIONS)[number]["id"];

export const QUICK_ACTION_COPY = {
  title: "快速操作",
  search: "搜索操作或已加载项目",
  noResults: "没有匹配的操作或项目",
} as const;

const PROJECT_LIMIT = 8;

export function quickActionMatches<T extends { name: string }>(projects: readonly T[], query: string) {
  const needle = query.trim().toLowerCase();
  if (!needle) return {
    actions: QUICK_ACTIONS,
    projects: projects.length > PROJECT_LIMIT ? projects.slice(0, PROJECT_LIMIT) : projects,
  };

  const matches: T[] = [];
  for (const project of projects) {
    if (project.name.toLowerCase().includes(needle)) {
      matches.push(project);
      if (matches.length === PROJECT_LIMIT) break;
    }
  }
  return { actions: QUICK_ACTIONS.filter(action => action.label.includes(needle)), projects: matches };
}
