"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { FileText, Loader2, Users } from "lucide-react";
import { describeError, demoLogin, type DemoRole } from "@/lib/api";

const OPTIONS: { role: DemoRole; label: string; icon: typeof FileText }[] = [
  { role: "candidate", label: "See a sample report", icon: FileText },
  { role: "recruiter", label: "Try the recruiter view", icon: Users },
];

const TONE = {
  dark: {
    button: "border-white/20 text-white hover:border-white/40 hover:bg-white/8 disabled:opacity-60",
    label: "text-ink-on-dark",
    error: "text-[#ffb4a8]",
  },
  light: {
    button:
      "border-line-strong text-ink hover:border-accent hover:bg-accent-hover disabled:opacity-60",
    label: "text-ink-3",
    error: "text-bad",
  },
};

/**
 * One click into the shared, read-only demo: a finished interview report, or
 * the recruiter's review queue. No sign-up, no AI calls, so it works even
 * when the provider's daily quota is spent.
 */
export function DemoButtons({
  tone = "light",
  className = "",
  onBusyChange,
}: {
  tone?: keyof typeof TONE;
  className?: string;
  /**
   * Told when a demo sign-in starts and if it fails. A page that redirects
   * signed-in visitors (the login page) uses it to stand aside, or its
   * redirect would land after, and override, the demo's own destination.
   */
  onBusyChange?: (busy: boolean) => void;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState<DemoRole | null>(null);
  const [error, setError] = useState<string | null>(null);
  const style = TONE[tone];

  async function open(role: DemoRole) {
    setBusy(role);
    setError(null);
    onBusyChange?.(true);
    try {
      router.push(await demoLogin(role));
    } catch (err) {
      onBusyChange?.(false);
      setError(describeError(err, "Could not reach the server — try again in a minute."));
      setBusy(null);
    }
  }

  return (
    <div className={`flex flex-col gap-2 ${className}`}>
      <span className={`text-[13px] font-medium ${style.label}`}>
        Or look around first, no account needed:
      </span>
      <div className="flex flex-wrap gap-2">
        {OPTIONS.map(({ role, label, icon: Icon }) => (
          <button
            key={role}
            type="button"
            disabled={busy !== null}
            onClick={() => open(role)}
            className={`inline-flex min-h-10 cursor-pointer items-center gap-2 rounded-full border px-4 text-sm font-semibold transition-[background,border-color] duration-200 disabled:cursor-wait ${style.button}`}
          >
            {busy === role ? (
              <Loader2 aria-hidden="true" className="size-4 animate-spin" />
            ) : (
              <Icon aria-hidden="true" className="size-4" />
            )}
            {label}
          </button>
        ))}
      </div>
      {error && (
        <p role="alert" className={`text-sm ${style.error}`}>
          {error}
        </p>
      )}
    </div>
  );
}
