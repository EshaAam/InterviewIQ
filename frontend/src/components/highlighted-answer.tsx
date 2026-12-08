import { Fragment } from "react";

type Segment = { text: string; concepts: string[] };

/**
 * Cuts `text` into plain runs and runs that are evidence for one or more
 * concepts. A sentence matched to two concepts is one highlight naming both.
 * Exported for tests.
 */
export function segmentAnswer(text: string, evidence: Record<string, string>): Segment[] {
  const bySentence = new Map<string, string[]>();
  for (const [concept, sentence] of Object.entries(evidence)) {
    bySentence.set(sentence, [...(bySentence.get(sentence) ?? []), concept]);
  }
  const spans = [...bySentence.entries()]
    .map(([sentence, concepts]) => ({ start: text.indexOf(sentence), sentence, concepts }))
    .filter((span) => span.start >= 0)
    .sort((a, b) => a.start - b.start);

  const segments: Segment[] = [];
  let at = 0;
  for (const span of spans) {
    if (span.start < at) continue; // overlaps an earlier highlight
    if (span.start > at) segments.push({ text: text.slice(at, span.start), concepts: [] });
    segments.push({ text: span.sentence, concepts: span.concepts });
    at = span.start + span.sentence.length;
  }
  if (at < text.length) segments.push({ text: text.slice(at), concepts: [] });
  return segments;
}

/**
 * An answer with the sentences that cover each expected concept highlighted,
 * and a key saying which concepts were found and which were not. It shows the
 * rule-based pass's view, and says so: the model may have read it differently,
 * which is exactly what the review queue is for.
 */
export function HighlightedAnswer({
  text,
  concepts,
  evidence,
}: {
  text: string;
  concepts: string[];
  evidence: Record<string, string> | null | undefined;
}) {
  const found = evidence ?? {};
  const hasEvidence = Object.keys(found).length > 0;

  return (
    <div className="flex flex-col gap-2.5">
      <div className="rounded-[14px] border border-line-soft bg-field px-4 py-3.5 text-[15px] leading-relaxed whitespace-pre-wrap text-ink">
        {segmentAnswer(text, found).map((segment, i) =>
          segment.concepts.length === 0 ? (
            <Fragment key={i}>{segment.text}</Fragment>
          ) : (
            <mark
              key={i}
              title={`Covers: ${segment.concepts.join("; ")}`}
              className="rounded-[4px] bg-accent-subtle px-0.5 text-ink underline decoration-accent/50 decoration-2 underline-offset-4"
            >
              {segment.text}
            </mark>
          ),
        )}
      </div>
      {concepts.length > 0 && hasEvidence && (
        <div className="flex flex-col gap-1.5">
          <span className="text-[11px] font-semibold tracking-[0.6px] text-ink-3 uppercase">
            Where the rule-based pass found each concept
          </span>
          <ul className="flex flex-wrap gap-1.5">
            {concepts.map((concept) => {
              const hit = concept in found;
              return (
                <li
                  key={concept}
                  className={`rounded-full px-2.5 py-1 text-[12px] font-medium ${
                    hit
                      ? "bg-accent-subtle text-accent-strong"
                      : "border border-dashed border-line-strong text-ink-3"
                  }`}
                >
                  {hit ? "✓ " : "Not found: "}
                  {concept}
                </li>
              );
            })}
          </ul>
        </div>
      )}
    </div>
  );
}
