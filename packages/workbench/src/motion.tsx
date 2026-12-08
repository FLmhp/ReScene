"use client";

import { SPRING, HYSTERESIS_PX, REDUCED_FADE_MS, projectMomentum, rubberband, toMotionSpring, type SpringSpec } from "@rescene/design-tokens";
import { animate, motionValue, type AnimationPlaybackControlsWithThen, type MotionValue } from "motion";
import { type PointerEvent as ReactPointerEvent, type ReactNode, useCallback, useEffect, useLayoutEffect, useMemo, useRef } from "react";

/** True only in a browser that can animate and whose user did not ask for reduced motion. */
export function motionEnabled(): boolean {
  if (typeof window === "undefined" || typeof Element === "undefined") return false;
  if (!("animate" in Element.prototype)) return false;
  if (typeof window.matchMedia !== "function") return false;
  try {
    return !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  } catch {
    return false;
  }
}

const EASE_SPRING: [number, number, number, number] = [0.32, 0.72, 0, 1];
const useBrowserLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

export type SpringHandle = {
  value: MotionValue<number>;
  /** Animate to a target; keeps the caller's release velocity. */
  to(target: number, spring?: SpringSpec, velocity?: number): void;
  /** Timed move for the reduced / short cross-fade path. */
  fadeTo(target: number, durationMs?: number): void;
  /** Stop the running animation and pin the value where it is. */
  stop(): void;
  /** Jump without animating (drag start, initial state). */
  jump(target: number): void;
};

export function useSpringValue(initial: number): SpringHandle {
  const valueRef = useRef<MotionValue<number> | null>(null);
  if (!valueRef.current) valueRef.current = motionValue(initial);
  const value = valueRef.current;
  const controls = useRef<AnimationPlaybackControlsWithThen | null>(null);
  useEffect(() => () => { controls.current?.stop(); }, []);
  const stop = useCallback(() => {
    controls.current?.stop();
    controls.current = null;
  }, []);
  const to = useCallback((target: number, spring: SpringSpec = SPRING.settle, velocity = 0) => {
    controls.current?.stop();
    controls.current = animate(value, target, { type: "spring", velocity, ...toMotionSpring(spring) });
  }, [value]);
  const fadeTo = useCallback((target: number, durationMs = REDUCED_FADE_MS) => {
    controls.current?.stop();
    controls.current = animate(value, target, { duration: durationMs / 1000, ease: EASE_SPRING });
  }, [value]);
  const jump = useCallback((target: number) => {
    controls.current?.stop();
    controls.current = null;
    value.set(target);
  }, [value]);
  return useMemo(() => ({ value, to, fadeTo, stop, jump }), [fadeTo, jump, stop, to, value]);
}

/** Subscribe a DOM writer to a spring value without re-rendering React. */
export function useSpringBinding(value: MotionValue<number>, apply: (next: number) => void): void {
  const applyRef = useRef(apply);
  applyRef.current = apply;
  useEffect(() => {
    applyRef.current(value.get());
    return value.on("change", (next) => applyRef.current(next));
  }, [value]);
}

type DragAxis = "x" | "y";

export type DragDismissOptions = {
  axis?: DragAxis;
  /** Pixel distance that counts as fully dismissed. Defaults to the element's size. */
  dimension?: number;
  disabled?: boolean;
  /** Follow-the-finger offset; negative offsets are rubber-banded. */
  onProgress?: (offset: number) => void;
  /** Called once the element has left the screen; it is already off-screen, so skip any exit animation. */
  onDismiss?: () => void;
  onCancel?: () => void;
};

type Sample = { time: number; position: number };

/**
 * Pointer-driven dismiss gesture. Locks to the axis after HYSTERESIS_PX, records
 * a 100ms velocity window, projects the release, then hands the release velocity
 * to the sheet spring. Starting a new drag stops the spring where it is.
 */
export function useDragDismiss(options: DragDismissOptions) {
  const optionsRef = useRef(options);
  optionsRef.current = options;
  const valueRef = useRef<MotionValue<number> | null>(null);
  if (!valueRef.current) valueRef.current = motionValue(0);
  const value = valueRef.current;
  const controls = useRef<AnimationPlaybackControlsWithThen | null>(null);
  const gesture = useRef({
    pointerId: -1,
    start: 0,
    startCross: 0,
    base: 0,
    dimension: 320,
    active: false,
    decided: false,
    samples: [] as Sample[],
  });

  useSpringBinding(value, (offset) => optionsRef.current.onProgress?.(offset));

  useEffect(() => () => { controls.current?.stop(); }, []);

  const onPointerDown = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    if (optionsRef.current.disabled) return;
    if (event.pointerType === "mouse" && event.button !== 0) return;
    const element = event.currentTarget;
    // Presses on a control inside the surface (a toast's close button) stay clicks:
    // capturing them here would retarget the click to the surface.
    const target = event.target instanceof Element ? event.target.closest("button, a, input, select, textarea, [role=button]") : null;
    if (target && target !== element && element.contains(target)) return;
    const rect = element.getBoundingClientRect();
    const axis = optionsRef.current.axis ?? "y";
    const measured = axis === "y" ? rect.height : rect.width;
    // Grab from the painted position: stop() samples the spring at "now", which is ahead of the last frame.
    const base = value.get();
    controls.current?.stop();
    controls.current = null;
    value.set(base);
    gesture.current = {
      pointerId: event.pointerId,
      start: axis === "y" ? event.clientY : event.clientX,
      startCross: axis === "y" ? event.clientX : event.clientY,
      base,
      dimension: optionsRef.current.dimension ?? (measured > 0 ? measured : 320),
      active: true,
      decided: false,
      samples: [{ time: performance.now(), position: base }],
    };
    // Capture now: the first move already leaves a short grab handle, and without capture
    // the pointermove would be delivered to the canvas underneath instead.
    event.currentTarget.setPointerCapture?.(event.pointerId);
  }, [value]);

  const settle = useCallback((offset: number, velocity: number) => {
    const state = gesture.current;
    const projected = offset + projectMomentum(velocity);
    // A drag past a third of the sheet is already committed; projection alone can miss when
    // the frame loop is starved and the release arrives with sparse pointer samples.
    const dismissed = projected >= state.dimension / 2 || offset >= state.dimension * 0.3;
    controls.current?.stop();
    if (dismissed) {
      // The spring carries the release velocity off-screen; commit as soon as the element is gone
      // instead of waiting for the spring to come to rest.
      let done = false;
      let fallback = 0;
      const commit = () => {
        if (done) return;
        done = true;
        window.clearTimeout(fallback);
        unsubscribe();
        controls.current?.stop();
        controls.current = null;
        optionsRef.current.onDismiss?.();
      };
      const unsubscribe = value.on("change", (next) => { if (next >= state.dimension) commit(); });
      controls.current = animate(value, state.dimension, { type: "spring", velocity, ...toMotionSpring(SPRING.sheet) });
      // A starved frame loop must not leave an already-committed sheet parked mid-screen.
      fallback = window.setTimeout(commit, 420);
      void controls.current.then(commit);
    } else {
      controls.current = animate(value, 0, { type: "spring", velocity, ...toMotionSpring(SPRING.sheet) });
      optionsRef.current.onCancel?.();
    }
  }, [value]);

  const onPointerMove = useCallback((event: ReactPointerEvent<HTMLElement>) => {
    const state = gesture.current;
    if (!state.active || state.pointerId !== event.pointerId) return;
    const axis = optionsRef.current.axis ?? "y";
    const native = event.nativeEvent;
    const coalesced = typeof native.getCoalescedEvents === "function" ? native.getCoalescedEvents() : [];
    const points = coalesced.length ? coalesced : [native];
    const latest = points[points.length - 1]!;
    const raw = (axis === "y" ? latest.clientY : latest.clientX) - state.start;
    if (!state.decided) {
      if (Math.abs(raw) < HYSTERESIS_PX) return;
      if (Math.abs(raw) < Math.abs((axis === "y" ? latest.clientX : latest.clientY) - state.startCross)) return;
      state.decided = true;
    }
    for (const point of points) {
      const pointRaw = (axis === "y" ? point.clientY : point.clientX) - state.start;
      let offset = state.base + pointRaw;
      if (offset < 0) offset = -rubberband(-offset, state.dimension);
      value.set(offset);
      // Event time, not handler time: queued/coalesced moves keep their real spacing.
      state.samples.push({ time: point.timeStamp, position: offset });
    }
    const now = latest.timeStamp;
    while (state.samples.length > 2 && now - state.samples[0]!.time > 100) state.samples.shift();
  }, [value]);

  const release = useCallback((event: ReactPointerEvent<HTMLElement>, cancelled: boolean) => {
    const state = gesture.current;
    if (!state.active || state.pointerId !== event.pointerId) return;
    state.active = false;
    if (!state.decided) {
      controls.current?.stop();
      controls.current = animate(value, 0, { type: "spring", ...toMotionSpring(SPRING.settle) });
      return;
    }
    if (cancelled) {
      controls.current?.stop();
      controls.current = animate(value, 0, { type: "spring", ...toMotionSpring(SPRING.sheet) });
      optionsRef.current.onCancel?.();
      return;
    }
    const offset = value.get();
    const samples = state.samples;
    const first = samples[0];
    const last = samples[samples.length - 1];
    const elapsed = last && first ? (last.time - first.time) / 1000 : 0;
    const velocity = elapsed > 0 ? (last.position - first.position) / elapsed : 0;
    settle(offset, velocity);
  }, [settle, value]);

  return {
    onPointerDown,
    onPointerMove,
    onPointerUp: (event: ReactPointerEvent<HTMLElement>) => release(event, false),
    onPointerCancel: (event: ReactPointerEvent<HTMLElement>) => release(event, true),
  };
}

export type TransitionProps = {
  /** Identifies the current screen; a change starts the enter animation. */
  transitionKey: string;
  /** 0 = root list, 1 = project / admin, 2 = pushed page. */
  depth: number;
  className?: string;
  /** False keeps the subtree untransformed so `position: fixed` overlays stay viewport-anchored. */
  slide?: boolean;
  children: ReactNode;
};

/** Interruptible page transition: deeper enters from the right, shallower from the left. */
export function Transition({ transitionKey, depth, className, slide = true, children }: TransitionProps) {
  const enabled = motionEnabled();
  const x = useSpringValue(0);
  const opacity = useSpringValue(1);
  const wrapper = useRef<HTMLDivElement>(null);
  const previousKey = useRef(transitionKey);
  const previousDepth = useRef(depth);

  useSpringBinding(x.value, (next) => {
    if (wrapper.current) wrapper.current.style.transform = next === 0 ? "" : `translateX(${next}px)`;
  });
  useSpringBinding(opacity.value, (next) => {
    if (wrapper.current) wrapper.current.style.opacity = next === 1 ? "" : String(next);
  });

  useBrowserLayoutEffect(() => {
    if (!enabled) return;
    if (previousKey.current === transitionKey) return;
    const from = previousDepth.current;
    previousKey.current = transitionKey;
    previousDepth.current = depth;
    if (depth === from || !slide) {
      x.jump(0);
      opacity.jump(0);
      opacity.fadeTo(1, REDUCED_FADE_MS);
      return;
    }
    const direction = depth > from ? 32 : -16;
    x.jump(direction);
    opacity.jump(0);
    x.to(0, SPRING.settle);
    opacity.to(1, SPRING.settle);
  }, [depth, enabled, opacity, slide, transitionKey, x]);

  if (!enabled) return <>{children}</>;
  return <div ref={wrapper} className={className}>{children}</div>;
}
