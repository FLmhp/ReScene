import { registerRootComponent } from "expo";
import * as SplashScreen from "expo-splash-screen";
import { createElement } from "react";
import { GestureHandlerRootView } from "react-native-gesture-handler";
import { initialWindowMetrics, SafeAreaProvider } from "react-native-safe-area-context";

import { AppRoot } from "./src/AppRoot";

// AppRoot hides this once the first session restore settles (with a timeout).
void SplashScreen.preventAutoHideAsync().catch(() => undefined);

function MobileRoot() {
  return createElement(
    GestureHandlerRootView,
    { style: { flex: 1 } },
    createElement(
      SafeAreaProvider,
      { initialMetrics: initialWindowMetrics },
      createElement(AppRoot),
    ),
  );
}

// Expo can resolve a different @types/react peer from the app in the pnpm workspace.
registerRootComponent(MobileRoot as unknown as Parameters<typeof registerRootComponent>[0]);
