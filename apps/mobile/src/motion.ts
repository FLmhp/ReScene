import { DECELERATION, REDUCED_FADE_MS, SPRING, toReanimatedSpring, type SpringKind } from "@rescene/design-tokens";
import {
  useReducedMotion as usePlatformReducedMotion,
  withSpring,
  withTiming,
  type SharedValue,
} from "react-native-reanimated";

import { useAppearance } from "./appearance";

/** Plain objects so worklets can capture them without calling JS helpers on the UI thread. */
const SPRING_CONFIG = {
  settle: toReanimatedSpring(SPRING.settle),
  sheet: toReanimatedSpring(SPRING.sheet),
  flick: toReanimatedSpring(SPRING.flick),
} as const;

/** Exponential-decay momentum, mirrored from `projectMomentum` for worklet use. */
const MOMENTUM_RATE = DECELERATION.normal;

/**
 * Reanimated's own reduced-motion query never re-renders on change, so the
 * appearance provider owns the AccessibilityInfo subscription (once, not per
 * component) and exposes the same signal. Either source being true disables
 * spring movement; the app-level "减少动态效果" option is included there.
 */
export function useReducedMotion(): boolean {
  const platform = usePlatformReducedMotion();
  const { reduceMotion } = useAppearance();
  return platform || reduceMotion;
}

/**
 * Drive a shared value to `target` with the shared spring vocabulary.
 * `displacement` values snap under reduced motion; opacity-like values fade.
 */
export function springTo(
  value: SharedValue<number>,
  target: number,
  kind: SpringKind = "settle",
  velocity = 0,
  reduced = false,
  displacement = false,
): void {
  "worklet";
  if (reduced) {
    value.value = displacement ? target : withTiming(target, { duration: REDUCED_FADE_MS });
    return;
  }
  const config = kind === "sheet" ? SPRING_CONFIG.sheet : kind === "flick" ? SPRING_CONFIG.flick : SPRING_CONFIG.settle;
  value.value = withSpring(target, { ...config, velocity });
}

/** Projected release distance in px, matching `projectMomentum` from the shared tokens. */
export function projectOnUI(velocity: number): number {
  "worklet";
  return ((velocity / 1000) * MOMENTUM_RATE) / (1 - MOMENTUM_RATE);
}

/** Progressive resistance past a boundary; keeps the sign, never reaches `dimension`. */
export function rubberbandOnUI(overshoot: number, dimension: number): number {
  "worklet";
  if (overshoot === 0) return 0;
  const distance = overshoot < 0 ? -overshoot : overshoot;
  const resisted = (distance * dimension * 0.55) / (dimension + 0.55 * distance);
  return overshoot < 0 ? -resisted : resisted;
}
