/**
 * Shared motion vocabulary for every ReScene client.
 *
 * Springs use Apple's designer-facing parameters: dampingRatio (1 = no overshoot)
 * and response (seconds to approach the target). Platform adapters translate them
 * to Motion (web) and Reanimated (Android). This file must stay dependency-free:
 * it is not part of the theme-init bundle generated from tokens.ts.
 */
export interface SpringSpec {
  dampingRatio: number;
  response: number;
}

export const SPRING = {
  /** Default for anything that moves without a preceding flick. */
  settle: { dampingRatio: 1, response: 0.4 },
  /** Drawer/sheet release after a drag that carried momentum. */
  sheet: { dampingRatio: 0.8, response: 0.3 },
  /** Throws such as edge-back or swipe-to-dismiss. */
  flick: { dampingRatio: 0.8, response: 0.4 },
} as const satisfies Record<string, SpringSpec>;

export type SpringKind = keyof typeof SPRING;

export const DECELERATION = { normal: 0.998, fast: 0.99 } as const;
export const PRESS = { scale: 0.97, durationMs: 100 } as const;
/** Movement required before a drag commits to an axis. */
export const HYSTERESIS_PX = 10;
/** Cross-fade used instead of motion when the user asks for reduced motion. */
export const REDUCED_FADE_MS = 150;

/** Distance a release with `velocity` (px/s) travels under exponential decay. */
export function projectMomentum(velocity: number, rate: number = DECELERATION.normal): number {
  return ((velocity / 1000) * rate) / (1 - rate);
}

/** Progressive resistance past a boundary; keeps the sign and never reaches `dimension`. */
export function rubberband(overshoot: number, dimension: number, constant = 0.55): number {
  if (overshoot === 0) return 0;
  const distance = Math.abs(overshoot);
  return Math.sign(overshoot) * ((distance * dimension * constant) / (dimension + constant * distance));
}

/** The snap point closest to `value`; ties keep the earlier point. */
export function nearestSnap(points: readonly number[], value: number): number {
  if (points.length === 0) throw new RangeError("nearestSnap needs at least one point");
  let best = points[0];
  for (const point of points) if (Math.abs(point - value) < Math.abs(best - value)) best = point;
  return best;
}

/** Motion's `bounce` + `visualDuration` spring options. */
export function toMotionSpring(spring: SpringSpec): { bounce: number; visualDuration: number } {
  return { bounce: 1 - spring.dampingRatio, visualDuration: spring.response };
}

/** Reanimated 4 `withSpring` options (duration in milliseconds). */
export function toReanimatedSpring(spring: SpringSpec): { dampingRatio: number; duration: number } {
  return { dampingRatio: spring.dampingRatio, duration: spring.response * 1000 };
}
