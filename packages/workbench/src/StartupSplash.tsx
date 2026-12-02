import { BrandMark } from "./BrandMark";

/** Shared first-paint splash used by the Web workbench; disabled animations settle on the full logo. */
export function StartupSplash() {
  return (
    <main className="startup-splash">
      <div className="startup-stage" role="status">
        <div className="startup-mark" aria-hidden="true">
          <span className="startup-corner" />
          <span className="startup-corner" />
          <span className="startup-corner" />
          <span className="startup-corner" />
          <div className="startup-logo"><BrandMark size={64} /></div>
          <span className="startup-scan" />
        </div>
        <p className="startup-text">正在启动 ReScene…</p>
      </div>
    </main>
  );
}
