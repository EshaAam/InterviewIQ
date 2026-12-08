"use client";

import { useState } from "react";
import { Check, Copy, Link2 } from "lucide-react";
import { describeError, shareReport, shareUrl, unshareReport } from "@/lib/api";
import { Button, Card } from "./ui";

/**
 * Create, copy and revoke a report's public link. The link shows scores only:
 * no answers, no email. Only a completed report can be shared, because one
 * still in review can change after the link has gone out.
 */
export function ShareReport({
  sessionId,
  initialToken,
  completed,
}: {
  sessionId: string;
  initialToken: string | null;
  completed: boolean;
}) {
  const [token, setToken] = useState(initialToken);
  const [busy, setBusy] = useState(false);
  const [copied, setCopied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(describeError(err, "Could not update the link."));
    } finally {
      setBusy(false);
    }
  }

  const url = token ? shareUrl(token) : null;

  return (
    <Card as="section" aria-labelledby="share" className="flex flex-col gap-3 p-7">
      <h2 id="share" className="flex items-center gap-2 text-lg font-semibold">
        <Link2 aria-hidden="true" className="size-5 text-accent" />
        Share this report
      </h2>
      {!completed ? (
        <p className="text-sm text-ink-3">
          A recruiter is still checking an answer. You can share the report once it is final.
        </p>
      ) : url ? (
        <>
          <p className="text-sm text-ink-2">
            Anyone with this link sees your scores, strengths and gaps. Never your answers or
            email.
          </p>
          <div className="flex items-center gap-2">
            <input
              readOnly
              value={url}
              aria-label="Public link"
              onFocus={(e) => e.currentTarget.select()}
              className="min-w-0 flex-1 rounded-control border border-line bg-field px-3 py-2 font-mono text-[13px] text-ink"
            />
            <Button
              size="sm"
              variant="secondary"
              onClick={async () => {
                await navigator.clipboard.writeText(url);
                setCopied(true);
                setTimeout(() => setCopied(false), 1500);
              }}
            >
              {copied ? (
                <Check aria-hidden="true" className="size-4" />
              ) : (
                <Copy aria-hidden="true" className="size-4" />
              )}
              {copied ? "Copied" : "Copy"}
            </Button>
          </div>
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              run(async () => {
                await unshareReport(sessionId);
                setToken(null);
              })
            }
            className="cursor-pointer self-start text-sm font-medium text-bad underline-offset-4 hover:underline disabled:opacity-60"
          >
            Stop sharing
          </button>
        </>
      ) : (
        <>
          <p className="text-sm text-ink-2">
            Get a link to put on your CV. It shows scores only, and you can revoke it any time.
          </p>
          <Button
            variant="secondary"
            loading={busy}
            onClick={() => run(async () => setToken((await shareReport(sessionId)).token))}
          >
            Create a public link
          </Button>
        </>
      )}
      {error && (
        <p role="alert" className="text-sm text-bad">
          {error}
        </p>
      )}
    </Card>
  );
}
