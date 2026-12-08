import { StrictMode } from "react";
import { createRoot } from "react-dom/client";

import { App } from "./App";
import { enableNativeMaterial } from "./native-material";

// Fire-and-forget: the window paints opaquely until the effect resolves.
void enableNativeMaterial();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
