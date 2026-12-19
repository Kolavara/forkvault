// Promise cache for React 19 `use()`. Nodes and diffs are content-addressed (ids are hashes),
// so a successful result never goes stale; failures are evicted so a retry refetches.
const cache = new Map<string, Promise<unknown>>();

export function resource<T>(key: string, load: () => Promise<T>): Promise<T> {
  const hit = cache.get(key);
  if (hit) return hit as Promise<T>;
  const promise = load();
  cache.set(key, promise);
  promise.catch(() => cache.delete(key));
  return promise;
}

export function clearResources(): void {
  cache.clear();
}
