"use client";

import { QUICK_ACTION_COPY, quickActionMatches, type ProjectSummary, type QuickActionDestination } from "@rescene/schemas";
import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";

export type QuickActionChoice = { destination: QuickActionDestination } | { projectId: string };
type Option = { key: string; label: string; group: "actions" | "projects"; choice: QuickActionChoice };

export function QuickActions({ projects, onDismiss, onSelect }: {
  projects: readonly ProjectSummary[];
  onDismiss: () => void;
  onSelect: (choice: QuickActionChoice) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const closeButton = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const listId = useId();
  const [query, setQuery] = useState("");
  const [activeKey, setActiveKey] = useState<string | null>(null);
  const options = useMemo(() => {
    const matches = quickActionMatches(projects, query);
    return [
      ...matches.actions.map((action): Option => ({ key: `action-${action.id}`, label: action.label, group: "actions", choice: { destination: action.id } })),
      ...matches.projects.map((project): Option => ({ key: `project-${project.id}`, label: project.name, group: "projects", choice: { projectId: project.id } })),
    ];
  }, [projects, query]);
  const activeIndex = Math.max(0, options.findIndex(option => option.key === activeKey));
  const activeId = options.length ? `${listId}-${activeIndex}` : undefined;

  useLayoutEffect(() => {
    const node = dialog.current!;
    node.showModal();
    input.current?.focus();
    return () => { if (node.open) node.close(); };
  }, []);
  useEffect(() => {
    if (activeId && activeKey) document.getElementById(activeId)?.scrollIntoView?.({ block: "nearest" });
  }, [activeId, activeKey]);

  function select(option: Option) {
    dialog.current?.close();
    onSelect(option.choice);
  }
  function dismiss() {
    dialog.current?.close();
    onDismiss();
  }
  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing || event.keyCode === 229 || !options.length) return;
    if (event.key === "ArrowUp" || event.key === "ArrowDown") {
      event.preventDefault();
      const step = event.key === "ArrowUp" ? -1 : 1;
      setActiveKey(options[(activeIndex + step + options.length) % options.length].key);
    } else if (event.key === "Enter") {
      event.preventDefault();
      select(options[activeIndex]);
    }
  }

  function onDialogKeyDown(event: KeyboardEvent<HTMLDialogElement>) {
    if (event.key !== "Tab" || event.altKey || event.ctrlKey || event.metaKey) return;
    // Native modality keeps the rest of the page inert, but Tab at the
    // boundary can still leave the page for browser chrome.
    const next = event.shiftKey ? input.current : closeButton.current;
    const boundary = event.shiftKey ? closeButton.current : input.current;
    if (event.target === boundary && next) {
      event.preventDefault();
      next.focus();
    }
  }

  return <dialog ref={dialog} className="quick-dialog" aria-labelledby={titleId} onKeyDown={onDialogKeyDown} onCancel={event => {
    event.preventDefault();
    dismiss();
  }}>
    <header className="quick-dialog-header">
      <h2 id={titleId}>{QUICK_ACTION_COPY.title}</h2>
      <button ref={closeButton} type="button" onClick={dismiss}>关闭</button>
    </header>
    <input ref={input} role="combobox" type="text" inputMode="search" autoComplete="off" aria-autocomplete="list"
      aria-expanded="true" aria-controls={listId} aria-activedescendant={activeId} aria-label={QUICK_ACTION_COPY.search}
      placeholder={QUICK_ACTION_COPY.search} value={query} onKeyDown={onKeyDown} onChange={event => {
        setQuery(event.target.value);
        setActiveKey(null);
      }} />
    <ul id={listId} className="quick-list" role="listbox" aria-label={QUICK_ACTION_COPY.search}>
      {options.map((option, index) => <li key={option.key} role="presentation">
        {options[index - 1]?.group !== option.group && <div className="quick-group" aria-hidden="true">{option.group === "actions" ? "操作" : "项目"}</div>}
        <button id={`${listId}-${index}`} type="button" role="option" tabIndex={-1} aria-selected={index === activeIndex}
          onClick={() => select(option)}>{option.label}</button>
      </li>)}
    </ul>
    {!options.length && <p className="muted quick-empty" role="status">{QUICK_ACTION_COPY.noResults}</p>}
  </dialog>;
}
