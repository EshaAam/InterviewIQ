"use client";

import { useEffect, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { Loader2 } from "lucide-react";
import { onSlowRequests } from "@/lib/api";
import { EASE } from "./motion";

/** About how long the free-tier backend takes to wake from sleep. */
const TYPICAL_WAKE_S = 60;

/**
 * "Waking the server" — shown while any request has been running for more than
 * a few seconds. The free backend sleeps after 15 idle minutes and the first
 * request then takes about a minute; without this, that minute looks like a
 * broken page. Mounted once, in the root layout.
 */
export function ServerWaking() {
  const [slow, setSlow] = useState(0);
  const [since, setSince] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());

  useEffect(
    () =>
      onSlowRequests((count) => {
        setSlow(count);
        setSince((started) => (count > 0 ? (started ?? Date.now()) : null));
      }),
    [],
  );

  useEffect(() => {
    if (since === null) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, [since]);

  // The banner already waited SLOW_AFTER_MS before appearing; count from there.
  const elapsed = since === null ? 0 : Math.max(0, Math.round((now - since) / 1000)) + 4;
  const progress = Math.min(0.95, elapsed / TYPICAL_WAKE_S);

  return (
    <AnimatePresence>
      {slow > 0 && (
        <motion.div
          role="status"
          aria-live="polite"
          initial={{ opacity: 0, y: 16 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: 16 }}
          transition={{ duration: 0.3, ease: EASE }}
          className="fixed inset-x-4 bottom-4 z-50 mx-auto max-w-105 overflow-hidden rounded-2xl border border-line bg-surface shadow-card"
        >
          <div className="flex items-start gap-3 px-4 py-3.5">
            <Loader2
              aria-hidden="true"
              className="mt-0.5 size-5 shrink-0 animate-spin text-accent"
            />
            <div className="flex min-w-0 flex-col gap-0.5 text-sm">
              <span className="font-semibold text-ink">
                {elapsed < TYPICAL_WAKE_S ? "Waking the server…" : "Still waking the server…"}
              </span>
              <span className="text-ink-2">
                The free-tier backend sleeps when idle, so the first request takes up to a minute.
                Nothing is lost.
              </span>
            </div>
            <span className="ml-auto shrink-0 font-mono text-xs text-ink-3 tabular-nums">
              {elapsed}s
            </span>
          </div>
          <div className="h-1 bg-line-soft">
            <div
              className="h-full bg-accent transition-[width] duration-1000 ease-linear"
              style={{ width: `${progress * 100}%` }}
            />
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
