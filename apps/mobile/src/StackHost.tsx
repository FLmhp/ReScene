import { HYSTERESIS_PX, SPRING, toReanimatedSpring } from "@rescene/design-tokens";
import {
  createContext, useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode,
} from "react";
import { StyleSheet, useWindowDimensions, View } from "react-native";
import { GestureDetector, usePanGesture } from "react-native-gesture-handler";
import Animated, {
  cancelAnimation, useAnimatedStyle, useSharedValue, withSpring, withTiming,
} from "react-native-reanimated";
import { scheduleOnRN } from "react-native-worklets";

import { projectOnUI, springTo, useReducedMotion } from "./motion";

export type StackTransition = "push" | "pop" | "replace" | "none";

type StackContextValue = {
  topDepth: number;
  transition: StackTransition;
  width: number;
  reduced: boolean;
};

const StackContext = createContext<StackContextValue>({ topDepth: 0, transition: "none", width: 0, reduced: false });

const SETTLE = toReanimatedSpring(SPRING.settle);
const SHEET = toReanimatedSpring(SPRING.sheet);
const COVERED = -0.3;
const DIM = 0.08;
const EDGE_WIDTH = 24;

/**
 * Owns the shared transition state for the signed-in route stack. Every route
 * renders through a `Layer`; layers stay mounted while covered (so project and
 * job forms keep their state) and animate along one path in and out.
 */
export function StackHost({ topDepth, transition, children }: {
  topDepth: number;
  transition: StackTransition;
  children: ReactNode;
}) {
  const { width } = useWindowDimensions();
  const reduced = useReducedMotion();
  const value = useMemo(() => ({ topDepth, transition, width, reduced }), [reduced, topDepth, transition, width]);
  return <StackContext.Provider value={value}>
    <View style={styles.host}>{children}</View>
  </StackContext.Provider>;
}

type LayerProps = {
  /** Route index this layer represents; higher is visually on top. */
  depth: number;
  present: boolean;
  /** Keep children mounted after they leave the stack (root list state). */
  keepMounted?: boolean;
  /** Pop the stack when the user drags from the left edge. */
  onBack?: () => void;
  children: ReactNode;
};

/**
 * One screen in the stack. `present` drives mount/unmount, `depth` drives the
 * covered offset, and only the top-most present layer accepts input.
 */
export function Layer({ depth, present, keepMounted = false, onBack, children }: LayerProps) {
  const { topDepth, transition, width, reduced } = useContext(StackContext);
  const active = present && depth === topDepth;
  const screenWidth = useSharedValue(width);
  screenWidth.value = width;

  const translateX = useSharedValue(width);
  const dragStart = useSharedValue(0);
  const releaseVelocity = useSharedValue(0);
  const opacity = useSharedValue(0);
  const dim = useSharedValue(0);
  const startedOnEdge = useSharedValue(false);

  const [cachedChildren, setCachedChildren] = useState<ReactNode>(present ? children : null);
  const [rendered, setRendered] = useState(present);
  const exitTimer = useRef<number | null>(null);
  const previous = useRef({ present, active, width, initialized: false });
  const lastDepth = useRef(depth);
  if (present) lastDepth.current = depth;
  const layerDepth = present ? depth : lastDepth.current;

  useEffect(() => {
    if (present) {
      setRendered(true);
      clearTimeout(exitTimer.current ?? undefined);
      exitTimer.current = null;
      if (children !== null) setCachedChildren(children);
    }
    // Children are cached only while visible; an exiting layer keeps its last frame.
  }, [children, present]);

  useLayoutEffect(() => {
    const was = previous.current;
    previous.current = { present, active, width, initialized: true };
    const scheduleClear = (delay: number) => {
      clearTimeout(exitTimer.current ?? undefined);
      exitTimer.current = setTimeout(() => {
        exitTimer.current = null;
        setCachedChildren(null);
        setRendered(false);
      }, delay);
    };

    if (!was.initialized) {
      translateX.value = present ? 0 : width;
      opacity.value = present ? 1 : 0;
      dim.value = active ? 0 : DIM;
      return;
    }
    if (present && active) {
      if (reduced) {
        translateX.value = 0;
        dim.value = 0;
        opacity.value = withTiming(1, { duration: 150 });
        return;
      }
      if (!was.present) {
        if (transition === "push") {
          translateX.value = width;
          opacity.value = 1;
          dim.value = 0;
        } else if (transition === "pop") {
          translateX.value = width * COVERED;
          opacity.value = 1;
          dim.value = DIM;
        } else {
          translateX.value = 0;
          opacity.value = 0;
          dim.value = 0;
        }
      }
      springTo(translateX, 0, "settle", 0, false, true);
      springTo(dim, 0, "settle");
      opacity.value = withTiming(1, { duration: was.present ? 160 : 220 });
      return;
    }
    if (present) {
      if (reduced) {
        translateX.value = 0;
        dim.value = 0;
        opacity.value = withTiming(1, { duration: 150 });
        return;
      }
      if (transition === "replace") {
        translateX.value = 0;
        dim.value = 0;
        opacity.value = withTiming(1, { duration: 160 });
        return;
      }
      springTo(translateX, width * COVERED, "settle", 0, false, true);
      springTo(dim, DIM, "settle");
      opacity.value = withTiming(1, { duration: 160 });
      return;
    }
    // Leaving the stack.
    if (reduced) {
      translateX.value = 0;
      opacity.value = withTiming(0, { duration: 150 });
      scheduleClear(170);
      return;
    }
    if (transition === "pop") {
      springTo(translateX, width, "sheet", releaseVelocity.value, false, true);
      releaseVelocity.value = 0;
      dim.value = withTiming(0, { duration: 160 });
      opacity.value = withTiming(0, { duration: 260 });
      scheduleClear(SHEET.duration + 140);
      return;
    }
    if (transition === "replace") {
      translateX.value = 0;
      opacity.value = withTiming(0, { duration: 150 });
      scheduleClear(170);
      return;
    }
    // Push: the outgoing page settles behind the incoming one.
    springTo(translateX, width * COVERED, "settle", 0, false, true);
    springTo(dim, DIM, "settle");
    scheduleClear(SETTLE.duration + 140);
  }, [active, dim, opacity, present, reduced, transition, translateX, width]);

  useEffect(() => () => {
    clearTimeout(exitTimer.current ?? undefined);
  }, []);

  const backToJS = useCallback(() => onBack?.(), [onBack]);

  const edgeGesture = usePanGesture({
    enabled: active && onBack !== undefined && !reduced,
    // Shrink the handler's hit box to the left strip. Taps on the strip fall
    // through to the back button, rows and tabs because the pan never
    // activates without the horizontal hysteresis.
    hitSlop: { left: 0, width: EDGE_WIDTH },
    activeOffsetX: HYSTERESIS_PX,
    onBegin: (event) => {
      "worklet";
      startedOnEdge.value = event.x <= EDGE_WIDTH;
      if (!startedOnEdge.value) return;
      cancelAnimation(translateX);
      dragStart.value = translateX.value;
    },
    onUpdate: (event) => {
      "worklet";
      if (!startedOnEdge.value) return;
      const raw = dragStart.value + event.translationX;
      const distance = raw < 0 ? 0 : raw > screenWidth.value ? screenWidth.value : raw;
      translateX.value = distance;
      dim.value = DIM * (1 - distance / (screenWidth.value || 1));
    },
    onDeactivate: (event) => {
      "worklet";
      if (!startedOnEdge.value) return;
      const distance = translateX.value < 0 ? 0 : translateX.value;
      const projected = distance + Math.max(0, projectOnUI(event.velocityX));
      if (projected > screenWidth.value / 2) {
        releaseVelocity.value = event.velocityX;
        translateX.value = withSpring(screenWidth.value, { ...SHEET });
        scheduleOnRN(backToJS);
      } else {
        springTo(translateX, 0, "settle", event.velocityX, false, true);
        springTo(dim, 0, "settle");
      }
    },
    onFinalize: (event) => {
      "worklet";
      if (!startedOnEdge.value) return;
      if (event.canceled) {
        springTo(translateX, 0, "settle", 0, false, true);
        springTo(dim, 0, "settle");
      }
    },
  });

  const animatedStyle = useAnimatedStyle(() => ({
    transform: [{ translateX: translateX.value }],
    opacity: opacity.value,
  }));
  const dimStyle = useAnimatedStyle(() => ({ opacity: dim.value }));

  const content = keepMounted ? children : present ? children : cachedChildren;
  return <Animated.View
    accessibilityElementsHidden={!active}
    importantForAccessibility={active ? "auto" : "no-hide-descendants"}
    pointerEvents={active ? "auto" : "none"}
    style={[styles.layer, { zIndex: layerDepth + 1 }, animatedStyle]}
  >
    <GestureDetector gesture={edgeGesture}>
      <View style={styles.fill}>
        {present || rendered || keepMounted ? content : null}
        <Animated.View pointerEvents="none" style={[styles.dim, dimStyle]} />
      </View>
    </GestureDetector>
  </Animated.View>;
}


const styles = StyleSheet.create({
  host: { flex: 1, overflow: "hidden" },
  layer: { position: "absolute", top: 0, right: 0, bottom: 0, left: 0, backgroundColor: "transparent" },
  fill: { flex: 1 },
  dim: { position: "absolute", top: 0, right: 0, bottom: 0, left: 0, backgroundColor: "#000" },
});
