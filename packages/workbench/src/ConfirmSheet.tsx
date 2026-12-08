"use client";

import { SPRING, toMotionSpring } from "@rescene/design-tokens";
import { animate } from "motion";
import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";

import { motionEnabled, useDragDismiss } from "./motion";

export type ConfirmRequest = {
  title: string;
  message?: string;
  consequences?: string[];
  confirmLabel: string;
  cancelLabel?: string;
  destructive?: boolean;
};

type Pending = ConfirmRequest & { resolve: (value: boolean) => void };

const ConfirmContext = createContext<((request: ConfirmRequest) => Promise<boolean>) | null>(null);

export function useConfirm(): (request: ConfirmRequest) => Promise<boolean> {
  const confirm = useContext(ConfirmContext);
  if (!confirm) throw new Error("useConfirm must be used inside ConfirmProvider");
  return confirm;
}

function narrowViewport(): boolean {
  try {
    return typeof window !== "undefined" && window.matchMedia("(max-width: 768px)").matches;
  } catch {
    return false;
  }
}

export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [request, setRequest] = useState<Pending | null>(null);
  const active = useRef<Pending | null>(null);

  const confirm = useCallback((next: ConfirmRequest) => {
    const { promise, resolve } = Promise.withResolvers<boolean>();
    active.current?.resolve(false);
    const pending: Pending = { ...next, resolve };
    active.current = pending;
    setRequest(pending);
    return promise;
  }, []);

  const settle = useCallback((value: boolean, request: Pending) => {
    if (active.current !== request) return;
    active.current = null;
    request.resolve(value);
    setRequest(null);
  }, []);

  return (
    <ConfirmContext.Provider value={confirm}>
      {children}
      {request ? <ConfirmDialog request={request} onSettle={settle} /> : null}
    </ConfirmContext.Provider>
  );
}

function ConfirmDialog({ request, onSettle }: { request: Pending; onSettle: (value: boolean, request: Pending) => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cardRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const restoreFocus = useRef<HTMLElement | null>(null);
  const closing = useRef(false);
  const titleId = useId();
  const messageId = useId();
  const narrow = narrowViewport();

  const close = useCallback((value: boolean, animated = true) => {
    if (closing.current) return;
    closing.current = true;
    const dialog = dialogRef.current;
    let settled = false;
    let timer = 0;
    const finish = () => {
      if (settled) return;
      settled = true;
      window.clearTimeout(timer);
      if (dialog?.open && typeof dialog.close === "function") dialog.close();
      else dialog?.removeAttribute("open");
      restoreFocus.current?.focus?.();
      restoreFocus.current = null;
      onSettle(value, request);
    };
    if (dialog && animated && motionEnabled()) {
      const card = cardRef.current;
      const animation = narrow && card
        ? animate(dialog, { y: ["0%", "100%"], opacity: [1, 0.35] }, { type: "spring", ...toMotionSpring(SPRING.sheet) })
        : card
          ? animate(card, { opacity: [1, 0], scale: [1, 0.96], filter: ["blur(0px)", "blur(6px)"] }, { duration: 0.16, ease: [0.32, 0.72, 0, 1] })
          : null;
      if (animation) {
        void animation.then(finish);
        // A stalled compositor must never leave the confirm sheet on screen.
        timer = window.setTimeout(finish, 700);
        return;
      }
    }
    finish();
  }, [narrow, onSettle, request]);

  const drag = useDragDismiss({
    axis: "y",
    dimension: typeof window === "undefined" ? 640 : window.innerHeight,
    disabled: !narrow,
    onProgress: (offset) => {
      if (cardRef.current) cardRef.current.style.transform = offset === 0 ? "" : `translateY(${offset}px)`;
    },
    onDismiss: () => close(false, false),
  });

  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    const origin = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    restoreFocus.current = origin;
    if (dialog.open) return;
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    cancelRef.current?.focus();
    if (!motionEnabled()) return;
    const card = cardRef.current;
    if (origin && card && !narrow) {
      const rect = origin.getBoundingClientRect();
      const cardRect = card.getBoundingClientRect();
      if (cardRect.width && cardRect.height) {
        card.style.transformOrigin = `${rect.left + rect.width / 2 - cardRect.left}px ${rect.top + rect.height / 2 - cardRect.top}px`;
      }
    }
    if (narrow) {
      animate(dialog, { y: ["100%", "0%"], opacity: [0.65, 1] }, { type: "spring", ...toMotionSpring(SPRING.sheet) });
    } else if (card) {
      animate(card, { opacity: [0, 1], scale: [0.96, 1], filter: ["blur(6px)", "blur(0px)"] }, { type: "spring", ...toMotionSpring(SPRING.settle) });
    }
  }, [narrow]);

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      close(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [close]);

  return (
    <dialog
      ref={dialogRef}
      className="confirm-dialog"
      data-layout={narrow ? "sheet" : "dialog"}
      aria-labelledby={titleId}
      aria-describedby={request.message ? messageId : undefined}
      onCancel={(event) => {
        event.preventDefault();
        close(false);
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget) close(false);
      }}
    >
      <div ref={cardRef} className="confirm-card">
        {narrow ? <div className="sheet-grab" aria-hidden="true" {...drag} /> : null}
        <h2 id={titleId}>{request.title}</h2>
        {request.message ? <p id={messageId} className="confirm-message">{request.message}</p> : null}
        {request.consequences?.length ? (
          <ul className="confirm-consequences">
            {request.consequences.map((item) => <li key={item}>{item}</li>)}
          </ul>
        ) : null}
        <div className="confirm-actions">
          <button ref={cancelRef} type="button" className="confirm-cancel" onClick={() => close(false)}>
            {request.cancelLabel ?? "取消"}
          </button>
          <button type="button" className={request.destructive ? "danger" : "primary"} onClick={() => close(true)}>
            {request.confirmLabel}
          </button>
        </div>
      </div>
    </dialog>
  );
}
