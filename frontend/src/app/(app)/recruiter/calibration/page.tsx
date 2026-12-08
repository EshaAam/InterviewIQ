"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { ArrowUpRight, Gauge, Scale, UserCheck } from "lucide-react";
import { describeError, getCalibration, type Calibration } from "@/lib/api";
import { humanWhen, toHundred } from "@/lib/format";
import { Stagger, StaggerItem } from "@/components/motion";
import { Card, EmptyState, ErrorBanner, PageLoading, Shell, StatCard } from "@/components/ui";
import { PageHero } from "@/components/page-hero";

/** A mean gap on the 0–1 scale, as points out of 100. */
function points(value: number | null): string {
  return value === null ? "—" : `${toHundred(value)} pts`;
}

/**
 * How far people move the graders. Every override is a human score on a real
 * answer; its distance from what the graders said is their error as people
 * see it, and per topic it shows where they drift.
 */
export default function CalibrationPage() {
  const [data, setData] = useState<Calibration | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    getCalibration()
      .then((c) => !cancelled && setData(c))
      .catch((err) => !cancelled && setError(describeError(err, "Could not load calibration")));
    return () => {
      cancelled = true;
    };
  }, []);

  if (error) {
    return (
      <Shell>
        <ErrorBanner message={error} />
      </Shell>
    );
  }
  if (!data) return <PageLoading />;

  const rate = data.graded ? Math.round((data.overridden / data.graded) * 100) : 0;

  return (
    <>
      <PageHero
        eyebrow="Recruiter"
        title="Calibration"
        subtitle="How far reviewers move the graders. Each override is a human label on a real answer, and can be exported as a golden-set candidate."
      />
      <Shell>
        <div className="flex flex-col gap-6">
          <Stagger className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StaggerItem className="flex">
              <StatCard
                label="Overridden"
                icon={<UserCheck aria-hidden="true" className="size-4" />}
                value={`${data.overridden}`}
                caption={`of ${data.graded} graded answers (${rate}%)`}
              />
            </StaggerItem>
            <StaggerItem className="flex">
              <StatCard
                label="vs reconciled score"
                icon={<Scale aria-hidden="true" className="size-4" />}
                value={points(data.mean_abs_vs_original)}
                caption="mean gap, human vs final"
              />
            </StaggerItem>
            <StaggerItem className="flex">
              <StatCard
                label="vs rule-based pass"
                icon={<Gauge aria-hidden="true" className="size-4" />}
                value={points(data.mean_abs_vs_rule_based)}
                caption="mean gap, human vs embeddings"
              />
            </StaggerItem>
            <StaggerItem className="flex">
              <StatCard
                label="vs model pass"
                icon={<Gauge aria-hidden="true" className="size-4" />}
                value={points(data.mean_abs_vs_model)}
                caption="mean gap, human vs model coverage"
              />
            </StaggerItem>
          </Stagger>

          {data.overridden === 0 ? (
            <EmptyState
              icon={<Scale aria-hidden="true" className="size-6" />}
              title="No overrides yet"
            >
              Once reviewers set scores in the review queue, this page shows how far they move the
              graders, and on which topics.
            </EmptyState>
          ) : (
            <div className="flex flex-col gap-6 lg:flex-row lg:items-start">
              <Card as="section" aria-labelledby="by-topic" className="flex flex-col gap-3 p-6 lg:w-90">
                <h2 id="by-topic" className="text-lg font-semibold">
                  By topic
                </h2>
                <p className="text-[13px] text-ink-3">
                  Mean shift = human − reconciled. Positive means reviewers score higher than the
                  graders.
                </p>
                <ul className="flex flex-col divide-y divide-line-soft">
                  {data.by_topic.map((t) => (
                    <li key={t.topic} className="flex items-center justify-between py-2.5 text-sm">
                      <span className="font-medium text-ink">{t.topic}</span>
                      <span className="tabular text-ink-2">
                        {t.overrides} · {t.mean_shift >= 0 ? "+" : "−"}
                        {toHundred(Math.abs(t.mean_shift))}
                      </span>
                    </li>
                  ))}
                </ul>
              </Card>

              <Card as="section" aria-labelledby="recent" className="flex flex-1 flex-col gap-3 p-6">
                <h2 id="recent" className="text-lg font-semibold">
                  Recent overrides
                </h2>
                <ul className="flex flex-col divide-y divide-line-soft">
                  {data.recent.map((o) => (
                    <li key={o.evaluation_id} className="flex flex-col gap-1 py-3">
                      <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                        <span className="font-semibold text-ink">{o.topic}</span>
                        <span className="tabular text-ink-2">
                          {o.original === null ? "—" : toHundred(o.original)} →{" "}
                          <strong className="text-ink">{toHundred(o.human)}</strong>
                          <span className="text-ink-3">
                            {" "}
                            (rule-based {toHundred(o.rule_based)}
                            {o.model !== null && `, model ${toHundred(o.model)}`})
                          </span>
                        </span>
                      </div>
                      {o.note && <p className="text-sm text-ink-2">&ldquo;{o.note}&rdquo;</p>}
                      <div className="flex items-center gap-3 text-[12px] text-ink-3">
                        {humanWhen(o.at)}
                        <Link
                          href={`/recruiter/sessions/${o.session_id}`}
                          className="inline-flex items-center gap-1 font-medium text-accent hover:underline"
                        >
                          Open session <ArrowUpRight aria-hidden="true" className="size-3" />
                        </Link>
                      </div>
                    </li>
                  ))}
                </ul>
              </Card>
            </div>
          )}
        </div>
      </Shell>
    </>
  );
}
