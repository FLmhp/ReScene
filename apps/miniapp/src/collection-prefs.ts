import type { CollectionPrefs } from "@rescene/schemas";
import Taro from "@tarojs/taro";
import { useCallback, useState } from "react";

/** Collection views are a device preference; storage failure must not block the list. */
export function useCollectionPrefs<V extends string, S extends string>(
  key: string,
  parse: (raw: string | null | undefined) => CollectionPrefs<V, S>,
) {
  const [prefs, setPrefs] = useState<CollectionPrefs<V, S>>(() => {
    try { return parse(Taro.getStorageSync<string>(key)); }
    catch { return parse(null); }
  });
  const update = useCallback((patch: Partial<CollectionPrefs<V, S>>) => {
    setPrefs((current) => {
      const next = { ...current, ...patch };
      try { Taro.setStorageSync(key, JSON.stringify(next)); }
      catch { /* The view still applies for this session. */ }
      return next;
    });
  }, [key]);
  return [prefs, update] as const;
}
