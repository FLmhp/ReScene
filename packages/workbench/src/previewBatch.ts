import { ResceneApiError, type ResceneClient } from "@rescene/api-client";

type Waiter = { resolve: (url: string) => void; reject: (error: unknown) => void };
type Pending = Map<string, Waiter[]>;
const loaders = new WeakMap<ResceneClient, (id: string) => Promise<string>>();

export function previewUrl(client: ResceneClient, id: string): Promise<string> {
  let loader = loaders.get(client);
  if (!loader) {
    loader = createLoader(client);
    loaders.set(client, loader);
  }
  return loader(id);
}

function createLoader(client: ResceneClient): (id: string) => Promise<string> {
  const pendingByToken = new Map<string | null, Pending>();
  let scheduled = false;

  function rejectSuperseded(waiters: Waiter[]): void {
    waiters.forEach((waiter) => waiter.reject(new Error("preview request superseded")));
  }

  function rejectBatch(batch: Pending, error: unknown): void {
    for (const waiters of batch.values()) waiters.forEach((waiter) => waiter.reject(error));
  }

  async function flush(): Promise<void> {
    scheduled = false;
    for (const [token, pending] of pendingByToken) {
      if (pending.size === 0) {
        pendingByToken.delete(token);
        continue;
      }
      if (client.getToken() !== token) {
        pendingByToken.delete(token);
        for (const waiters of pending.values()) rejectSuperseded(waiters);
        continue;
      }
      const ids = [...pending.keys()].slice(0, 50);
      const batch: Pending = new Map();
      for (const id of ids) {
        batch.set(id, pending.get(id) ?? []);
        pending.delete(id);
      }
      if (pending.size === 0) pendingByToken.delete(token);
      try {
        const items = await client.getAssetPreviews(ids);
        if (client.getToken() !== token) {
          rejectBatch(batch, new Error("preview request superseded"));
          continue;
        }
        const urls = new Map(items.map((item) => [item.asset_id, item.url]));
        for (const [id, waiters] of batch) {
          const url = urls.get(id);
          if (url) waiters.forEach((waiter) => waiter.resolve(url));
          else waiters.forEach((waiter) => waiter.reject(new Error("preview unavailable")));
        }
      } catch (error) {
        // Compatibility during a rolling deploy: only an older API missing the
        // route falls back to single previews. Network/auth failures must reach
        // the component's retry path unchanged.
        const missingRoute = error instanceof ResceneApiError && (error.status === 404 || error.status === 405);
        if (!missingRoute) {
          rejectBatch(batch, error);
        } else {
          for (const [id, waiters] of batch) {
            if (client.getToken() !== token) {
              rejectSuperseded(waiters);
              continue;
            }
            void client.getAssetPreview(id).then(
              (value) => {
                if (client.getToken() === token) waiters.forEach((waiter) => waiter.resolve(value.url));
                else rejectSuperseded(waiters);
              },
              (singleError) => {
                if (client.getToken() === token) waiters.forEach((waiter) => waiter.reject(singleError));
                else rejectSuperseded(waiters);
              },
            );
          }
        }
      }
    }
    if (pendingByToken.size > 0) {
      scheduled = true;
      queueMicrotask(() => void flush());
    }
  }

  return (id) =>
    new Promise<string>((resolve, reject) => {
      const token = client.getToken();
      let pending = pendingByToken.get(token);
      if (!pending) {
        pending = new Map();
        pendingByToken.set(token, pending);
      }
      const waiters = pending.get(id) ?? [];
      waiters.push({ resolve, reject });
      pending.set(id, waiters);
      if (!scheduled) {
        scheduled = true;
        queueMicrotask(() => void flush());
      }
    });
}
