// Component-local requests: no shared permission-sensitive result cache.
export function createCostOptionRequests(fetchOptions, {delay = 300} = {}) {
  const pending = new Map(), timers = new Map();
  let generation = 0;
  return {
    request(kind, search = '', filters = {}, {limit = 50, offset = 0} = {}) {
      const scope = {country_id: filters.country_id || '', warehouse_id: filters.warehouse_id || ''};
      const key = JSON.stringify([generation, kind, scope.country_id, scope.warehouse_id, search, limit, offset]);
      if (pending.has(key)) return pending.get(key);
      const promise = Promise.resolve().then(() => fetchOptions({kind, ...scope, search, limit, offset}));
      pending.set(key, promise);
      const remove = () => { if (pending.get(key) === promise) pending.delete(key); };
      promise.then(remove, remove);
      return promise;
    },
    schedule(kind, search, callback) {
      clearTimeout(timers.get(kind));
      const epoch = generation;
      timers.set(kind, setTimeout(() => {
        timers.delete(kind);
        if (generation === epoch) callback(kind, search);
      }, delay));
    },
    cancel(kind) {
      clearTimeout(timers.get(kind));
      timers.delete(kind);
    },
    clear() {
      generation++;
      for (const timer of timers.values()) clearTimeout(timer);
      timers.clear();
      pending.clear();
    },
  };
}
