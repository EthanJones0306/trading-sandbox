import { useCallback, useEffect, useRef, useState } from "react";

export interface LoadOptions {
  /** True for a background refresh: bypass caches; the current data stays on screen meanwhile. */
  fresh: boolean;
}

export interface AsyncState<T> {
  data: T | undefined;
  error: Error | undefined;
  /** True while a request is in flight; `data` keeps the previous result meanwhile. */
  loading: boolean;
  reload: () => void;
  /**
   * Re-runs `load` with `{ fresh: true }` without touching `loading` or `error`: on success the
   * data is swapped in place (no spinner, no flicker); a failed refresh keeps the data shown.
   */
  refresh: () => void;
}

/** Runs `load` whenever `deps` change, ignoring results from superseded requests. */
export function useAsync<T>(
  load: (signal: AbortSignal, options: LoadOptions) => Promise<T>,
  deps: readonly unknown[],
): AsyncState<T> {
  const [data, setData] = useState<T>();
  const [error, setError] = useState<Error>();
  const [loading, setLoading] = useState(true);
  const [attempt, setAttempt] = useState(0);
  const [refreshes, setRefreshes] = useState(0);
  const loadRef = useRef(load);
  loadRef.current = load;
  // Bumps on every foreground load, so a background refresh for older deps is dropped.
  const generation = useRef(0);

  useEffect(() => {
    const controller = new AbortController();
    const mine = ++generation.current;
    setLoading(true);
    setError(undefined);
    loadRef.current(controller.signal, { fresh: false }).then(
      (result) => {
        if (controller.signal.aborted || mine !== generation.current) return;
        setData(result);
        setLoading(false);
      },
      (e: unknown) => {
        if (controller.signal.aborted || mine !== generation.current) return;
        setError(e instanceof Error ? e : new Error(String(e)));
        setLoading(false);
      },
    );
    return () => controller.abort();
    // `deps` lists what `load` depends on (like useEffect deps); `attempt` re-runs it on reload.
  }, [...deps, attempt]);

  useEffect(() => {
    if (refreshes === 0) return;
    const controller = new AbortController();
    const mine = generation.current;
    loadRef.current(controller.signal, { fresh: true }).then(
      (result) => {
        if (controller.signal.aborted || mine !== generation.current) return;
        setData(result);
        setError(undefined);
      },
      () => {}, // keep showing what we have; the next refresh tries again
    );
    return () => controller.abort();
  }, [refreshes]);

  const reload = useCallback(() => setAttempt((n) => n + 1), []);
  const refresh = useCallback(() => setRefreshes((n) => n + 1), []);
  return { data, error, loading, reload, refresh };
}
