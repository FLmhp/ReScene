import { useMemo } from "react";
import { useWindowDimensions } from "react-native";

import { spacing } from "./theme";

/** Shared with `Screen`: body copy and lists stop growing on very wide windows. */
const CONTENT_MAX_WIDTH = 1120;
export const GRID_GAP = 10;
const PROJECT_GAP = 12;

export type Layout = {
  width: number;
  /** Too narrow for side-by-side rows such as a code field and its send button. */
  compact: boolean;
  /** Width available inside the screen padding, capped like `Screen`. */
  contentWidth: number;
  assetColumns: number;
  assetWidth: number;
  projectColumns: number;
  projectWidth: number;
  /** Vertically stack a project cover above its text instead of squeezing both. */
  projectCardStacked: boolean;
};

/**
 * Pure geometry so orientation and split-screen changes recompute one tree
 * without depending on platform-specific breakpoint APIs.
 */
export function layoutFor(width: number): Layout {
  const contentWidth = Math.max(0, Math.min(width, CONTENT_MAX_WIDTH) - spacing.lg * 2);
  // The asset grid lives inside a Card: subtract its padding and 1px borders.
  const gridWidth = Math.max(0, contentWidth - spacing.lg * 2 - 2);
  const assetColumns = width >= 1000 ? 5 : width >= 840 ? 4 : width >= 600 ? 3 : 2;
  const assetWidth = Math.max(0, Math.floor((gridWidth - GRID_GAP * (assetColumns - 1)) / assetColumns));
  const projectColumns = width >= 1100 ? 3 : width >= 720 ? 2 : 1;
  const projectWidth = Math.max(0, Math.floor((contentWidth - PROJECT_GAP * (projectColumns - 1)) / projectColumns));
  return {
    width,
    compact: width < 380,
    contentWidth,
    assetColumns,
    assetWidth,
    projectColumns,
    projectWidth,
    projectCardStacked: width < 340,
  };
}

export function useLayout(): Layout {
  const { width } = useWindowDimensions();
  return useMemo(() => layoutFor(width), [width]);
}
