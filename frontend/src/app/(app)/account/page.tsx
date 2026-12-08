"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import { deleteAccount, describeError } from "@/lib/api";
import { useSignOut } from "@/lib/use-user";
import { useSignedInUser } from "@/components/session-provider";
import { Button, Card, ErrorBanner, Field, Notice, Shell } from "@/components/ui";
import { PageHero } from "@/components/page-hero";

/** Your account, and deleting it with everything it owns. */
export default function AccountPage() {
  const user = useSignedInUser();
  const signOut = useSignOut();
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: React.SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      await deleteAccount(password);
      signOut();
    } catch (err) {
      setError(describeError(err, "Could not delete the account."));
      setBusy(false);
    }
  }

  return (
    <>
      <PageHero eyebrow="Account" title="Your account and data" subtitle={user.email} />
      <Shell width="narrow">
        <Card as="section" aria-labelledby="delete" className="flex flex-col gap-5 p-7">
          <h2 id="delete" className="flex items-center gap-2 text-lg font-semibold">
            <Trash2 aria-hidden="true" className="size-5 text-bad" />
            Delete my account and data
          </h2>
          <p className="text-sm leading-relaxed text-ink-2">
            This permanently deletes your account, uploaded résumé files and their text,
            extracted skills, every interview with its questions, answers, grades and reports, and
            any public report links. It cannot be undone. Billing records of AI calls are kept
            without your name, so the provider costs still add up.
          </p>

          {user.is_demo ? (
            <Notice tone="neutral">The demo account cannot be deleted.</Notice>
          ) : (
            <form onSubmit={submit} className="flex flex-col gap-4">
              <Field
                label="Password"
                type="password"
                required
                autoComplete="current-password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
              />
              <Field
                label='Type "delete" to confirm'
                required
                value={confirm}
                onChange={(e) => setConfirm(e.target.value)}
              />
              {error && <ErrorBanner message={error} />}
              <Button
                type="submit"
                variant="danger"
                loading={busy}
                disabled={confirm.trim().toLowerCase() !== "delete" || !password}
                className="self-start"
              >
                Delete everything
              </Button>
            </form>
          )}
        </Card>
      </Shell>
    </>
  );
}
