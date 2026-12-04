"use client";

import type { ResceneClient } from "@rescene/api-client";
import { APPEARANCE_SECTIONS, DISPLAY_COPY, matchesSetting, type AppearanceSectionId } from "@rescene/design-tokens";
import { legalDocuments, type LegalDocumentId, type User } from "@rescene/schemas";
import { type FormEvent, useEffect, useRef, useState } from "react";

import { AccountProfile } from "./AccountProfile";
import { NotificationPreferencesPanel } from "./NotificationPreferences";
import { ThemeControl, type AppearanceSelection, type AppearanceTarget } from "./ThemeControl";

export type SettingsCategory = "account" | "notifications" | "appearance" | "legal";

const CATEGORIES = [
  { key: "account", label: "账户与安全", scope: "所有设备", keywords: ["账户", "账号", "密码", "头像", "登录"] },
  { key: "notifications", label: "通知偏好", scope: "所有设备", keywords: ["邮件", "订阅", "收件邮箱"] },
  { key: "appearance", label: "外观", scope: "仅此设备", keywords: ["显示"] },
  { key: "legal", label: "协议与许可", scope: "", keywords: ["隐私", "条款", "开源"] },
] as const satisfies readonly { key: SettingsCategory; label: string; scope: string; keywords: readonly string[] }[];

export type SettingsViewProps = {
  client: ResceneClient;
  user: User | null;
  category: SettingsCategory;
  onCategoryChange: (category: SettingsCategory) => void;
  onUserUpdate: (user: User) => void;
  onMessage: (message: string) => void;
  onChangePassword: (event: FormEvent<HTMLFormElement>) => void;
  onSignOut: () => void;
  onReturnToProject?: () => void;
  isAdmin: boolean;
  onOpenAdmin: () => void;
  appearance: AppearanceSelection;
  dark: boolean;
  onAppearanceChange: (next: AppearanceSelection) => void;
  appVersion: string;
};

/** The signed-in settings surface shared by the Web and desktop hosts. */
export function SettingsView({
  client,
  user,
  category,
  onCategoryChange,
  onUserUpdate,
  onMessage,
  onChangePassword,
  onSignOut,
  onReturnToProject,
  isAdmin,
  onOpenAdmin,
  appearance,
  dark,
  onAppearanceChange,
  appVersion,
}: SettingsViewProps) {
  const [accountPage, setAccountPage] = useState<"account" | "password">("account");
  const [legalDocument, setLegalDocument] = useState<LegalDocumentId>(legalDocuments[0]?.id ?? "terms");
  const [query, setQuery] = useState("");
  const [appearanceTarget, setAppearanceTarget] = useState<AppearanceTarget | null>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const navRef = useRef<HTMLElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const previousAccountPage = useRef(accountPage);

  useEffect(() => {
    if (contentRef.current) contentRef.current.scrollTop = 0;
  }, [accountPage, category, legalDocument]);

  useEffect(() => {
    setAccountPage("account");
    setQuery("");
    setAppearanceTarget(null);
  }, [user?.id]);

  useEffect(() => {
    if (previousAccountPage.current === accountPage) return;
    previousAccountPage.current = accountPage;
    const frame = requestAnimationFrame(() => headingRef.current?.focus());
    return () => cancelAnimationFrame(frame);
  }, [accountPage]);

  useEffect(() => {
    const active = navRef.current?.querySelector<HTMLElement>('[aria-current="page"]');
    active?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [category, query, appearanceTarget]);

  function selectCategory(next: SettingsCategory, section?: AppearanceSectionId) {
    setAccountPage("account");
    setAppearanceTarget(section ? { id: section } : null);
    onCategoryChange(next);
  }

  const current = CATEGORIES.find((item) => item.key === category) ?? CATEGORIES[0];
  const title = accountPage === "password" ? "修改密码" : current.label;
  const scope = accountPage === "password" ? "所有设备" : current.scope;
  const selectedLegal = legalDocuments.find((document) => document.id === legalDocument) ?? legalDocuments[0];
  const filtering = query.trim().length > 0;
  const matchingSections = filtering ? APPEARANCE_SECTIONS.filter(item => matchesSetting(query, item.label, ...item.keywords)) : [];
  const matchingCategories = filtering ? CATEGORIES.filter(item => matchesSetting(query, item.label, ...item.keywords)) : CATEGORIES;
  const showAdmin = isAdmin && (!filtering || matchesSetting(query, "管理控制台", "管理员", "系统管理"));

  return (
    <section className="panel settings-panel" aria-label="设置">
      <div className="settings-layout">
        <nav ref={navRef} className="settings-nav" aria-label="设置分类">
          <input ref={searchRef} type="search" className="settings-search" aria-label={DISPLAY_COPY.search}
            placeholder={DISPLAY_COPY.search} value={query} onChange={(event) => setQuery(event.target.value)} />
          <p className="settings-nav-label">设置</p>
          <div className="settings-nav-tabs">
            {matchingSections.map(item => (
              <button
                key={item.id}
                type="button"
                data-setting-target={item.id}
                aria-current={category === "appearance" && appearanceTarget?.id === item.id ? "page" : undefined}
                onClick={() => selectCategory("appearance", item.id)}
              >
                外观 › {item.label}
              </button>
            ))}
            {matchingCategories.map((item) => (
              <button
                key={item.key}
                type="button"
                data-category={item.key}
                aria-current={category === item.key ? "page" : undefined}
                onClick={() => selectCategory(item.key)}
              >
                {item.label}
              </button>
            ))}
            {showAdmin && (
              <div className="settings-admin-group">
                <button type="button" data-category="admin" onClick={onOpenAdmin}>打开管理控制台</button>
              </div>
            )}
          </div>
          {filtering && !matchingSections.length && !matchingCategories.length && !showAdmin && <div className="settings-search-empty">
            <p className="muted" role="status">{DISPLAY_COPY.noResults}</p>
            <button type="button" onClick={() => { setQuery(""); searchRef.current?.focus(); }}>清除</button>
          </div>}
        </nav>

        <div className="settings-content" ref={contentRef}>
          {accountPage === "password" && (
            <button type="button" className="settings-back" onClick={() => setAccountPage("account")}>← 返回账户</button>
          )}
          <header className="settings-header">
            <div className="settings-header-text">
              <h1 ref={headingRef} tabIndex={-1}>{title}</h1>
              {scope && <p className="settings-scope"><span className="scope-chip">{scope}</span></p>}
            </div>
            {onReturnToProject && (
              <button type="button" className="settings-return-project" onClick={onReturnToProject}>返回项目</button>
            )}
          </header>

            {category === "account" ? (
              accountPage === "password" ? (
                <form className="settings-password settings-section" onSubmit={onChangePassword}>
                  <label>当前密码<input name="current" type="password" required autoComplete="current-password" /></label>
                  <label>新密码（至少 12 位）<input name="new" type="password" required minLength={12} autoComplete="new-password" /></label>
                  <label>确认新密码<input name="confirm" type="password" required minLength={12} autoComplete="new-password" /></label>
                  <button type="submit">更新密码</button>
                </form>
              ) : (
                <div className="settings-account settings-section">
                  {user ? (
                    <>
                      <AccountProfile key={user.id} client={client} user={user} onUpdate={onUserUpdate} onMessage={onMessage} />
                      <div className="settings-actions">
                        <button type="button" onClick={() => setAccountPage("password")}>修改密码</button>
                        <button type="button" className="danger" onClick={onSignOut}>退出登录</button>
                      </div>
                    </>
                  ) : (
                    <p className="muted">正在加载账户信息…</p>
                  )}
                </div>
              )
            ) : category === "notifications" ? (
              user ? <div className="settings-section"><NotificationPreferencesPanel key={user.id} client={client} user={user} /></div> : <p className="muted">正在加载账户信息…</p>
            ) : category === "appearance" ? (
              <div className="settings-appearance settings-section"><ThemeControl {...appearance} dark={dark}
                target={appearanceTarget} onChange={onAppearanceChange} /></div>
            ) : selectedLegal ? (
              <div className="legal settings-section">
                <div className="legal-tabs" role="group" aria-label="协议与许可">
                  {legalDocuments.map((entry) => (
                    <button
                      key={entry.id}
                      type="button"
                      aria-pressed={selectedLegal.id === entry.id}
                      onClick={() => setLegalDocument(entry.id)}
                    >
                      {entry.title}
                    </button>
                  ))}
                </div>
                <article className="legal-body" tabIndex={0}>
                  <h2>{selectedLegal.title}</h2>
                  {selectedLegal.status && <p className="legal-status">{selectedLegal.status}</p>}
                  {selectedLegal.paragraphs.map((paragraph, index) => <p key={index}>{paragraph}</p>)}
                </article>
                <p className="settings-version muted">ReScene {appVersion}</p>
              </div>
            ) : null}
        </div>
      </div>
    </section>
  );
}
