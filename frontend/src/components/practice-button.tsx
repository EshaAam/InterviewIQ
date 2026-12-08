"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowRight, Loader2 } from "lucide-react";
import { describeError, startPractice } from "@/lib/api";
import { buttonClass } from "./ui";

/**
 * Starts a short practice interview on `topics`, aimed at the concepts missed
 * on them last time, and opens it.
 */
export function PracticeButton({
  topics,
  label = "Practise these again",
  className = "",
}: {
  topics: string[];
  label?: string;
  className?: string;
}) {
  const router = useRouter();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const session = await startPractice(topics);
      router.push(`/interview/${session.id}`);
    } catch (err) {
      setError(describeError(err, "Could not start the practice interview."));
      setBusy(false);
    }
  }

  return (
    <div className={`flex flex-col gap-2 ${className}`}>
      <button
        type="button"
        onClick={start}
        disabled={busy || topics.length === 0}
        className={buttonClass("primary", "md", "group w-full")}
      >
        {busy && <Loader2 aria-hidden="true" className="size-4 animate-spin" />}
        {label}
        {!busy && (
          <ArrowRight
            aria-hidden="true"
            className="size-4 transition-transform duration-200 group-hover:translate-x-0.5"
          />
        )}
      </button>
      {error && (
        <p role="alert" className="text-sm text-bad">
          {error}
        </p>
      )}
    </div>
  );
}
