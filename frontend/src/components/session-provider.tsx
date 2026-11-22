"use client";

import { createContext, useContext, useState, type ReactNode } from "react";
import Link from "next/link";
import { Eye, ShieldAlert } from "lucide-react";
import { homeFor, useSignOut, useUser } from "@/lib/use-user";
import { type User, type UserRole } from "@/lib/auth";
import { HeroSlot } from "./page-hero";
import { SiteFooter } from "./site-footer";
import { SiteNav } from "./site-nav";
import { buttonClass, EmptyState, Shell, Spinner } from "./ui";

const SignedInUser = createContext<User | null>(null);

/** The signed-in user. Only valid inside the authenticated layout. */
export function useSignedInUser(): User {
  const user = useContext(SignedInUser);
  if (!user) {
    throw new Error("useSignedInUser must be used inside the authenticated layout");
  }
  return user;
}

/**
 * Resolves the user once for the whole authenticated tree and renders the
 * same chrome as the landing page: floating nav, page, footer. Role gating is
 * not done here — that is `RequireRole`'s one job.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const { user, loading } = useUser();
  // Whether the current page opens with a dark `PageHero` under the nav.
  const [hero, setHero] = useState(false);

  if (loading) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <Spinner />
      </div>
    );
  }

  if (!user) return null; // useUser has already redirected to /login

  return (
    <SignedInUser.Provider value={user}>
      <HeroSlot.Provider value={setHero}>
        <SiteNav user={user} overDark={hero} />
        {/* Nav-height padding so plain pages clear the fixed nav; a PageHero
            pulls itself back up under it. */}
        <main className="flex flex-1 flex-col pt-18">{children}</main>
        <SiteFooter />
        {user.is_demo && <DemoBanner role={user.role} />}
      </HeroSlot.Provider>
    </SignedInUser.Provider>
  );
}

/**
 * Says the account is a shared demo, so a refused upload or override is not a
 * surprise, and offers the way out to a real account. Pinned to the bottom: a
 * PageHero pulls itself up under the nav, so a bar at the top of <main> would
 * be covered on half the pages. The spacer keeps it off the footer's end.
 */
function DemoBanner({ role }: { role: UserRole }) {
  const signUp = useSignOut("/login");
  return (
    <>
      <div aria-hidden="true" className="h-14" />
      <div className="fixed inset-x-0 bottom-0 z-40 border-t border-accent-ring bg-accent-soft shadow-card">
        <div className="mx-auto flex w-full max-w-280 flex-wrap items-center gap-x-4 gap-y-2 px-4 py-2.5 text-sm sm:px-6">
          <Eye aria-hidden="true" className="size-4 shrink-0 text-accent" />
          <span className="min-w-0 flex-1 text-ink-2">
            <span className="font-semibold text-ink">Read-only demo.</span>{" "}
            {role === "recruiter"
              ? "Sample candidates only; overriding a score is switched off."
              : "A sample candidate's interviews; uploading and answering are switched off."}
          </span>
          <button
            type="button"
            onClick={signUp}
            className="cursor-pointer font-semibold text-accent underline-offset-4 hover:text-brand hover:underline"
          >
            Run your own interview
          </button>
        </div>
      </div>
    </>
  );
}

/**
 * Role gate for a subtree that is already inside the authenticated layout —
 * reads the user from context rather than re-fetching /auth/me. The backend
 * would 403 anyway; this just fails earlier and more kindly.
 */
export function RequireRole({
  role,
  children,
}: {
  role: UserRole;
  children: ReactNode;
}) {
  const user = useSignedInUser();
  if (user.role !== role) {
    return (
      <Shell width="narrow">
        <EmptyState
          icon={<ShieldAlert aria-hidden="true" className="size-6" />}
          title={`This area is for ${role} accounts`}
          action={
            <Link href={homeFor(user)} className={buttonClass("secondary", "sm")}>
              Go to your home page
            </Link>
          }
        >
          You are signed in as {user.email} ({user.role}).
        </EmptyState>
      </Shell>
    );
  }
  return <>{children}</>;
}
