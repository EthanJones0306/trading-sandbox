import { useEffect, useRef, useState } from "react";
import { pollDelay } from "../lib/polling";

const isVisible = () => typeof document === "undefined" || document.visibilityState !== "hidden";

/**
 * Calls `tick` every `everyMs` while `enabled` and the tab is visible. Hidden tabs do not poll;
 * when the tab comes back, it ticks at once if a tick is overdue, then resumes the schedule.
 */
export function usePolling(tick: () => void, everyMs: number, enabled = true): void {
  const tickRef = useRef(tick);
  tickRef.current = tick;

  useEffect(() => {
    if (!enabled) return;
    let last = Date.now();
    let timer: ReturnType<typeof setTimeout> | undefined;

    const schedule = () => {
      clearTimeout(timer);
      if (!isVisible()) return;
      timer = setTimeout(fire, pollDelay(last, Date.now(), everyMs));
    };
    const fire = () => {
      last = Date.now();
      tickRef.current();
      schedule();
    };
    const onVisibility = () => schedule();

    schedule();
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisibility);
    };
  }, [everyMs, enabled]);
}

/** The current time, re-read every `everyMs` while the tab is visible (for countdowns). */
export function useNow(everyMs: number, enabled = true): number {
  const [now, setNow] = useState(() => Date.now());
  usePolling(() => setNow(Date.now()), everyMs, enabled);
  useEffect(() => {
    // Catch up straight away when the tab becomes visible again, not one tick later.
    const onVisibility = () => isVisible() && setNow(Date.now());
    document.addEventListener("visibilitychange", onVisibility);
    return () => document.removeEventListener("visibilitychange", onVisibility);
  }, []);
  return now;
}
