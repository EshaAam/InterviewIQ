"use client";

import { useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "motion/react";
import { Check } from "lucide-react";
import { onSlowRequests } from "@/lib/api";
import { EASE } from "./motion";

/** About how long the free-tier backend takes to wake from sleep. */
const TYPICAL_WAKE_S = 60;
/** The explanation shows this long, then the bubble shrinks to a pill. */
const EXPLAIN_FOR_MS = 6000;
/** How long "Server is awake" stays before the bubble leaves. */
const AWAKE_FOR_MS = 1400;

/** Same colours as the navbar's glass, so the two read as one family. */
const GLASS =
  "border border-white/12 bg-linear-to-br from-[#134a52]/95 via-[#16545e]/92 to-[#0c333a]/95 " +
  "shadow-[0_18px_44px_-16px_rgba(0,0,0,0.55),inset_0_1px_0_rgba(255,255,255,0.1)] " +
  "backdrop-blur-xl backdrop-saturate-150";

const SPRING = { type: "spring", stiffness: 420, damping: 32, mass: 0.8 } as const;

/**
 * "Waking the server": a floating bubble shown while any request has been
 * running for more than a few seconds. The free backend sleeps after 15 idle
 * minutes and the first request then takes about a minute; without this, that
 * minute looks like a broken page. Mounted once, in the root layout.
 *
 * It opens with the explanation, shrinks to a pill so it stops covering the
 * page, and opens again on hover, focus or tap. When the server answers it
 * says so for a moment before leaving.
 */
export function ServerWaking() {
  const [slow, setSlow] = useState(0);
  const [since, setSince] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const [awake, setAwake] = useState(false);
  const [explaining, setExplaining] = useState(true);
  // Opened by a tap (sticks) or by hover/focus (while it lasts).
  const [pinned, setPinned] = useState(false);
  const [peeking, setPeeking] = useState(false);
  const started = useRef<number | null>(null);

  useEffect(
    () =>
      onSlowRequests((count) => {
        setSlow(count);
        if (count > 0 && started.current === null) {
          // A fresh wait starts expanded.
          started.current = Date.now();
          setNow(started.current);
          setAwake(false);
          setExplaining(true);
          setPinned(false);
        } else if (count === 0 && started.current !== null) {
          // It was showing: say the server is up before going away.
          started.current = null;
          setAwake(true);
        }
        setSince(started.current);
      }),
    [],
  );

  useEffect(() => {
    if (since === null) return;
    const id = setInterval(() => setNow(Date.now()), 1000);
    const collapse = setTimeout(() => setExplaining(false), EXPLAIN_FOR_MS);
    return () => {
      clearInterval(id);
      clearTimeout(collapse);
    };
  }, [since]);

  useEffect(() => {
    if (!awake) return;
    const id = setTimeout(() => setAwake(false), AWAKE_FOR_MS);
    return () => clearTimeout(id);
  }, [awake]);

  // The bubble already waited SLOW_AFTER_MS before appearing; count from there.
  const elapsed = since === null ? 0 : Math.max(0, Math.round((now - since) / 1000)) + 4;
  const progress = Math.min(0.95, elapsed / TYPICAL_WAKE_S);
  const open = !awake && (explaining || pinned || peeking);
  const visible = slow > 0 || awake;

  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-5 z-50 flex justify-center px-4">
      <AnimatePresence>
        {visible && (
          <motion.div
            key="server-waking"
            role="status"
            aria-live="polite"
            layout
            initial={{ opacity: 0, y: 28, scale: 0.85, borderRadius: 26 }}
            // A 52px-tall pill is fully round at 26; open, the corners soften a little.
            animate={{ opacity: 1, y: 0, scale: 1, borderRadius: open ? 22 : 26 }}
            exit={{ opacity: 0, y: 16, scale: 0.9, transition: { duration: 0.25, ease: EASE } }}
            transition={SPRING}
            className={`pointer-events-auto max-w-105 overflow-hidden text-white ${GLASS}`}
          >
            <motion.button
              type="button"
              layout="position"
              aria-expanded={open}
              onClick={() => setPinned((p) => !p)}
              onHoverStart={() => setPeeking(true)}
              onHoverEnd={() => setPeeking(false)}
              onFocus={() => setPeeking(true)}
              onBlur={() => setPeeking(false)}
              disabled={awake}
              className="flex w-full cursor-pointer items-center gap-3 py-2 pr-4 pl-2 text-left outline-none focus-visible:ring-2 focus-visible:ring-[#9ff0e6]/70 disabled:cursor-default"
              style={{ borderRadius: "inherit" }}
            >
              <Indicator progress={progress} awake={awake} />
              <span className="flex min-w-0 flex-1 items-baseline gap-2">
                <AnimatePresence mode="popLayout" initial={false}>
                  <motion.span
                    key={awake ? "awake" : elapsed < TYPICAL_WAKE_S ? "waking" : "still"}
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    exit={{ opacity: 0, y: -8 }}
                    transition={{ duration: 0.22, ease: EASE }}
                    className="truncate text-sm font-semibold"
                  >
                    {awake
                      ? "Server is awake"
                      : elapsed < TYPICAL_WAKE_S
                        ? "Waking the server…"
                        : "Still waking the server…"}
                  </motion.span>
                </AnimatePresence>
                {!awake && (
                  <motion.span
                    layout="position"
                    // Ticks every second: kept out of the live region's announcements.
                    aria-hidden="true"
                    className="ml-auto shrink-0 font-mono text-xs text-ink-on-dark tabular-nums"
                  >
                    {elapsed}s
                  </motion.span>
                )}
              </span>
            </motion.button>

            <AnimatePresence initial={false}>
              {open && (
                <motion.p
                  key="why"
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  transition={{ duration: 0.28, ease: EASE }}
                  className="px-5 text-[13px] leading-relaxed text-ink-on-dark"
                >
                  <span className="block pb-3.5">
                    The free-tier backend sleeps when idle, so the first request takes up to a
                    minute. Nothing is lost.
                  </span>
                </motion.p>
              )}
            </AnimatePresence>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}

/** A ring that fills as the wait goes on, around a breathing dot; a tick once awake. */
function Indicator({ progress, awake }: { progress: number; awake: boolean }) {
  const r = 14;
  return (
    <span aria-hidden="true" className="relative grid size-9 shrink-0 place-items-center">
      <svg viewBox="0 0 36 36" className="absolute inset-0 -rotate-90">
        <circle cx="18" cy="18" r={r} fill="none" stroke="rgba(255,255,255,0.14)" strokeWidth="2.5" />
        <motion.circle
          cx="18"
          cy="18"
          r={r}
          fill="none"
          stroke="#9ff0e6"
          strokeWidth="2.5"
          strokeLinecap="round"
          initial={{ pathLength: 0 }}
          animate={{ pathLength: awake ? 1 : Math.max(progress, 0.06) }}
          transition={{ duration: awake ? 0.35 : 1, ease: awake ? EASE : "linear" }}
        />
      </svg>
      <AnimatePresence mode="wait" initial={false}>
        {awake ? (
          <motion.span
            key="tick"
            initial={{ scale: 0, rotate: -45 }}
            animate={{ scale: 1, rotate: 0 }}
            transition={{ type: "spring", stiffness: 520, damping: 22 }}
          >
            <Check className="size-4 text-[#9ff0e6]" strokeWidth={3} />
          </motion.span>
        ) : (
          <motion.span key="dot" exit={{ scale: 0 }} className="relative grid place-items-center">
            <motion.span
              className="absolute size-2.5 rounded-full bg-[#9ff0e6]"
              animate={{ scale: [1, 2.4], opacity: [0.55, 0] }}
              transition={{ duration: 1.6, repeat: Infinity, ease: "easeOut" }}
            />
            <motion.span
              className="size-2.5 rounded-full bg-[#9ff0e6]"
              animate={{ scale: [1, 0.8, 1] }}
              transition={{ duration: 1.6, repeat: Infinity, ease: "easeInOut" }}
            />
          </motion.span>
        )}
      </AnimatePresence>
    </span>
  );
}
