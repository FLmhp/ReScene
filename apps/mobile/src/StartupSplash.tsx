import { useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  AccessibilityInfo,
  Animated,
  Easing,
  Image,
  Platform,
  StyleSheet,
  Text,
  View,
} from "react-native";

import { useAppearance } from "./appearance";

const DURATION_MS = 960;
const SCAN_FADE_IN = 120 / DURATION_MS;
const SCAN_FADE_OUT = 840 / DURATION_MS;
const LOGO_FADE_IN = 160 / DURATION_MS;
const LOGO_FADE_OUT = 800 / DURATION_MS;
const SCAN_START = 14;
const SCAN_END = 58;

/**
 * First-launch mark reveal on Android. The native splash stays up until the
 * local asset settles or the destination screen commits, so this only scans
 * once the hand-off has actually happened.
 */
export function StartupSplash({ animate, onLogoSettled }: { animate: boolean; onLogoSettled: () => void }) {
  const { theme } = useAppearance();
  // Start on the final frame: unread motion preferences and disabled animation stay still.
  const progress = useRef(new Animated.Value(1)).current;
  const animation = useRef<Animated.CompositeAnimation | null>(null);
  const started = useRef(false);
  const blocked = useRef(false);
  const [reduceMotion, setReduceMotion] = useState<boolean | null>(null);

  useEffect(() => {
    let active = true;
    const stopAtFinalFrame = () => {
      animation.current?.stop();
      animation.current = null;
      progress.setValue(1);
    };
    const subscription = AccessibilityInfo.addEventListener("reduceMotionChanged", (enabled) => {
      if (!active) return;
      if (!enabled) {
        if (!blocked.current) setReduceMotion(false);
        return;
      }
      blocked.current = true;
      setReduceMotion(true);
      stopAtFinalFrame();
      subscription.remove();
      active = false;
    });
    void AccessibilityInfo.isReduceMotionEnabled()
      .then((enabled) => {
        if (!active) return;
        if (!enabled) {
          setReduceMotion(false);
          return;
        }
        blocked.current = true;
        setReduceMotion(true);
        stopAtFinalFrame();
        subscription.remove();
        active = false;
      })
      .catch(() => undefined);
    return () => {
      active = false;
      subscription.remove();
      animation.current?.stop();
      animation.current = null;
    };
  }, [progress]);

  useLayoutEffect(() => {
    if (!animate || reduceMotion !== false || blocked.current || started.current) return;
    started.current = true;
    progress.setValue(0);
    const timing = Animated.timing(progress, {
      toValue: 1,
      duration: DURATION_MS,
      easing: Easing.linear,
      useNativeDriver: true,
    });
    animation.current = timing;
    timing.start(() => {
      if (animation.current === timing) animation.current = null;
    });
    return () => {
      timing.stop();
      if (animation.current === timing) animation.current = null;
    };
  }, [animate, progress, reduceMotion]);

  const logoOpacity = progress.interpolate({
    inputRange: [0, LOGO_FADE_IN, LOGO_FADE_OUT, 1],
    outputRange: [0.3, 0.3, 1, 1],
  });
  const scanOpacity = progress.interpolate({
    inputRange: [0, SCAN_FADE_IN, SCAN_FADE_OUT, 1],
    outputRange: [0, 0.48, 0.48, 0],
  });
  const scanY = progress.interpolate({ inputRange: [0, 1], outputRange: [SCAN_START, SCAN_END] });
  const scanning = animate && reduceMotion === false && !blocked.current;

  return (
    <View style={styles.stage}>
      <View style={styles.stack}>
        <View
          accessibilityElementsHidden
          accessible={false}
          importantForAccessibility="no-hide-descendants"
          pointerEvents="none"
          style={styles.mark}
        >
          <View style={[styles.corner, styles.cornerTopLeft, { borderColor: theme.border }]} />
          <View style={[styles.corner, styles.cornerTopRight, { borderColor: theme.border }]} />
          <View style={[styles.corner, styles.cornerBottomRight, { borderColor: theme.border }]} />
          <View style={[styles.corner, styles.cornerBottomLeft, { borderColor: theme.border }]} />
          <Animated.View style={[styles.logo, { opacity: logoOpacity }]}>
            <Image
              accessible={false}
              onLoadEnd={onLogoSettled}
              resizeMode="contain"
              source={require("../assets/splash-icon.png")}
              style={styles.logoImage}
            />
          </Animated.View>
          {scanning ? <Animated.View
            style={[styles.scan, {
              backgroundColor: theme.accent,
              opacity: scanOpacity,
              transform: [{ translateY: scanY }],
            }]}
          /> : null}
        </View>
        <Text
          accessibilityLiveRegion={Platform.OS === "android" ? "polite" : undefined}
          accessibilityRole="text"
          style={[styles.text, { color: theme.fg }]}
        >正在启动 ReScene…</Text>
      </View>
    </View>
  );
}

const styles = StyleSheet.create({
  stage: {
    flex: 1,
    alignItems: "center",
    justifyContent: "center",
    padding: 24,
  },
  stack: {
    alignItems: "center",
    gap: 16,
    maxWidth: "100%",
  },
  mark: {
    width: 72,
    height: 72,
  },
  corner: {
    position: "absolute",
    width: 10,
    height: 10,
  },
  cornerTopLeft: {
    top: 4,
    left: 4,
    borderTopWidth: 1,
    borderLeftWidth: 1,
  },
  cornerTopRight: {
    top: 4,
    right: 4,
    borderTopWidth: 1,
    borderRightWidth: 1,
  },
  cornerBottomRight: {
    right: 4,
    bottom: 4,
    borderRightWidth: 1,
    borderBottomWidth: 1,
  },
  cornerBottomLeft: {
    bottom: 4,
    left: 4,
    borderBottomWidth: 1,
    borderLeftWidth: 1,
  },
  logo: {
    position: "absolute",
    top: 4,
    left: 4,
    right: 4,
    bottom: 4,
    alignItems: "center",
    justifyContent: "center",
  },
  logoImage: {
    width: 64,
    height: 64,
  },
  scan: {
    position: "absolute",
    top: 0,
    left: 16,
    width: 40,
    height: 1,
  },
  text: {
    fontSize: 16,
    lineHeight: 22,
    textAlign: "center",
    flexShrink: 1,
  },
});
