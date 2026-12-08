"use client";

import { use, useEffect, useState } from "react";
import Link from "next/link";
import { BadgeCheck, Link2Off } from "lucide-react";
import { getSharedReport, type SharedReport } from "@/lib/api";
import { toHundred } from "@/lib/format";
import { Logo } from "@/components/brand";
import { BarFill } from "@/components/motion";
import { Card, PageLoading } from "@/components/ui";

/**
 * The public page behind a candidate's share link. No sign-in: it shows scores,
 * strengths and gaps only. No answers, no email, and nothing once the
 * candidate revokes the link.
 */
export default function SharedReportPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = use(params);
  const [report, setReport] = useState<SharedReport | null>(null);
  const [missing, setMissing] = useState(false);

  useEffect(() => {
    getSharedReport(token)
      .then(setReport)
      .catch(() => setMissing(true));
  }, [token]);

  return (
    <main className="flex min-h-screen flex-1 flex-col items-center bg-canvas px-4 py-10 sm:py-16">
      <div className="flex w-full max-w-160 flex-col gap-6">
        <Link href="/" aria-label="InterviewIQ home" className="self-start">
          <Logo />
        </Link>

        {missing ? (
          <Card className="flex flex-col items-start gap-3 p-8">
            <Link2Off aria-hidden="true" className="size-6 text-ink-3" />
            <h1 className="font-display text-2xl font-bold">This link is not available</h1>
            <p className="text-ink-2">
              The candidate may have stopped sharing it, or the address is incomplete.
            </p>
          </Card>
        ) : !report ? (
          <PageLoading hero={false} />
        ) : (
          <Card className="flex flex-col gap-7 p-7 sm:p-9">
            <div className="flex flex-col gap-2">
              <span className="inline-flex items-center gap-1.5 self-start rounded-full bg-ok-subtle px-3 py-1 text-[13px] font-semibold text-ok">
                <BadgeCheck aria-hidden="true" className="size-4" />
                Verified by InterviewIQ
              </span>
              <h1 className="font-display text-[30px] leading-tight font-bold tracking-[-0.02em]">
                Skills interview report
              </h1>
              <p className="text-ink-2">
                {report.questions} questions written from the candidate&apos;s résumé, completed{" "}
                {new Date(report.completed_at).toLocaleDateString(undefined, {
                  year: "numeric",
                  month: "long",
                  day: "numeric",
                })}
                .
              </p>
            </div>

            <div className="flex items-end gap-3">
              <span className="font-display text-[56px] leading-none font-bold tabular-nums">
                {toHundred(report.overall)}
              </span>
              <span className="pb-2 text-ink-3">out of 100 overall</span>
            </div>

            <ul className="flex flex-col gap-3.5">
              {Object.entries(report.per_topic)
                .sort((a, b) => b[1] - a[1])
                .map(([topic, score], i) => (
                  <li key={topic} className="flex flex-col gap-1.5">
                    <div className="flex justify-between text-sm">
                      <span className="font-medium text-ink">{topic}</span>
                      <span className="tabular text-ink-2">{toHundred(score)}/100</span>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-track">
                      <BarFill
                        pct={toHundred(score)}
                        delay={0.05 * i}
                        className="h-full rounded-full bg-linear-to-r from-accent to-glow"
                      />
                    </div>
                  </li>
                ))}
            </ul>

            <p className="border-t border-line-soft pt-5 text-[13px] leading-relaxed text-ink-3">
              Every answer was graded twice, by a rule-based check of expected concepts and by an
              AI model. Answers where the two disagreed went to a person instead of being averaged
              {report.human_reviewed ? ", and a reviewer settled at least one of them here" : ""}.
              Answers are not shown on this page.
            </p>
          </Card>
        )}
      </div>
    </main>
  );
}
