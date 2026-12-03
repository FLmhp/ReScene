"use client";

import type { SortDirection } from "@rescene/schemas";

export type CollectionOption = { id: string; label: string };

export type CollectionToolbarProps = {
  searchLabel: string;
  search: string;
  onSearch: (value: string) => void;
  filterLabel: string;
  filters: readonly CollectionOption[];
  filter: string;
  onFilter: (value: string) => void;
  sortLabel: string;
  sorts: readonly CollectionOption[];
  sort: string;
  onSort: (value: string) => void;
  direction: SortDirection;
  onDirection: () => void;
  viewLabel: string;
  views: readonly CollectionOption[];
  view: string;
  onView: (value: string) => void;
};

/** One toolbar for project and material collections: search, filter, order and view. */
export function CollectionToolbar({
  searchLabel, search, onSearch,
  filterLabel, filters, filter, onFilter,
  sortLabel, sorts, sort, onSort,
  direction, onDirection,
  viewLabel, views, view, onView,
}: CollectionToolbarProps) {
  return (
    <div className="collection-toolbar" role="toolbar" aria-label="显示与排序">
      <input
        type="search"
        className="collection-search"
        aria-label={searchLabel}
        placeholder={searchLabel}
        value={search}
        onChange={(event) => onSearch(event.target.value)}
      />
      <select className="collection-filter" aria-label={filterLabel} value={filter} onChange={(event) => onFilter(event.target.value)}>
        {filters.map((item) => <option key={item.id} value={item.id}>{item.label}</option>)}
      </select>
      <select className="collection-sort" aria-label={sortLabel} value={sort} onChange={(event) => onSort(event.target.value)}>
        {sorts.map((item) => <option key={item.id} value={item.id}>排序：{item.label}</option>)}
      </select>
      <button
        type="button"
        className="collection-direction"
        aria-label="切换升序或降序"
        title={direction === "asc" ? "当前升序，点击改为降序" : "当前降序，点击改为升序"}
        onClick={onDirection}
      >
        {direction === "asc" ? "升序" : "降序"}
      </button>
      <span className="collection-grow" aria-hidden="true" />
      <div className="collection-views" role="group" aria-label={viewLabel}>
        {views.map((item) => (
          <button key={item.id} type="button" aria-pressed={view === item.id} onClick={() => onView(item.id)}>
            {item.label}
          </button>
        ))}
      </div>
    </div>
  );
}
