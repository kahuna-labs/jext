import { useMemo, useSyncExternalStore } from "react";
import {
  MutationObserver,
  QueryClient,
  useQueryClient,
} from "@tanstack/react-query";
import type { MutationFunctionContext } from "@tanstack/react-query";
import type { SignInTransportRequest } from "../api/accountSchemas";
import { AccountSessionInterface, type SignInOutcome } from "../api/AccountSessionInterface";
import type { AuthenticatedSessionIdentityBrowserProjection } from "../models/browserProjections";

type SignInFeedback = Readonly<{
  attemptId: string;
  phase: "pending" | "confirmed" | "rejected" | "unavailable" | "unresolved";
}>;

type Attempt = Readonly<{ id: string }>;

class SignInOutcomeError extends Error {
  constructor(readonly outcome: Exclude<SignInOutcome["kind"], "confirmed">) {
    super(`Sign-in ${outcome}`);
  }
}

let latestAttempt: Attempt | null = null;
let committedSession: AuthenticatedSessionIdentityBrowserProjection | null = null;
let restorationGeneration = 0;
const committedSessionListeners = new Set<() => void>();

function subscribeCommittedSession(listener: () => void): () => void {
  committedSessionListeners.add(listener);
  return () => committedSessionListeners.delete(listener);
}

export function getCommittedSession(): AuthenticatedSessionIdentityBrowserProjection | null {
  return committedSession;
}

/** Restore only a current server-confirmed session, without superseding sign-in. */
export async function restoreCommittedSession(): Promise<"confirmed" | "signed-out" | "unavailable" | "obsolete"> {
  const generation = ++restorationGeneration;
  const attempt = latestAttempt;
  if (committedSession !== null) return "obsolete";
  try {
    const { outcome } = await new AccountSessionInterface().readSession();
    if (generation !== restorationGeneration || latestAttempt !== attempt || committedSession !== null) return "obsolete";
    if (outcome.kind === "confirmed-access-loss") return "signed-out";
    if (outcome.kind !== "confirmed") return "unavailable";
    committedSession = { ...outcome.session };
    for (const listener of committedSessionListeners) listener();
    return "confirmed";
  } catch {
    return generation === restorationGeneration && latestAttempt === attempt && committedSession === null
      ? "unavailable" : "obsolete";
  }
}

function getServerSession(): null {
  return null;
}

/** Forget only a current session whose loss has been confirmed. */
export function clearCommittedSessionForConfirmedLoss(
  origin: Readonly<{ actorId: string; sessionId: string }>,
): void {
  if (
    committedSession === null ||
    committedSession.accountId !== origin.actorId ||
    committedSession.sessionId !== origin.sessionId
  ) {
    return;
  }
  restorationGeneration++;
  committedSession = null;
  for (const listener of committedSessionListeners) {
    listener();
  }
}

export function useCommittedSession(): AuthenticatedSessionIdentityBrowserProjection | null {
  return useSyncExternalStore(
    subscribeCommittedSession,
    getCommittedSession,
    getServerSession,
  );
}

export class AccountSignInMutation {
  private currentAttempt: Attempt | null = null;
  private pendingAttempt: Attempt | null = null;
  private feedback: SignInFeedback | null = null;
  private readonly feedbackListeners = new Set<() => void>();
  private readonly observer: MutationObserver<
    AuthenticatedSessionIdentityBrowserProjection,
    Error,
    SignInTransportRequest,
    unknown
  >;

  constructor(
    queryClient: QueryClient = new QueryClient(),
    private readonly accountSession = new AccountSessionInterface(),
  ) {
    this.observer = new MutationObserver<
      AuthenticatedSessionIdentityBrowserProjection,
      Error,
      SignInTransportRequest,
      unknown
    >(queryClient, {
      gcTime: 0,
      retry: false,
      networkMode: "always",
      mutationFn: async (request) => {
        const { outcome } = await this.accountSession.signIn(request);
        if (outcome.kind === "confirmed") return outcome.session;
        throw new SignInOutcomeError(outcome.kind);
      },
      onSettled: (data, error, variables, onMutateResult, context) =>
        this.onSettled(data, error, variables, onMutateResult, context),
    });
  }

  readonly subscribe = (listener: () => void): (() => void) => {
    this.feedbackListeners.add(listener);
    return () => this.feedbackListeners.delete(listener);
  };

  readonly getSnapshot = (): SignInFeedback | null => this.feedback;

  private setFeedback(feedback: SignInFeedback): void {
    this.feedback = feedback;
    for (const listener of this.feedbackListeners) {
      listener();
    }
  }

  async submit(
    values: Omit<SignInTransportRequest, "attemptId">,
    attemptId: string,
  ): Promise<void> {
    if (this.pendingAttempt !== null) {
      throw new Error("A sign-in attempt is already pending");
    }

    const request: SignInTransportRequest = {
      email: values.email,
      password: values.password,
      ...(values.totp === undefined ? {} : { totp: values.totp }),
      attemptId,
    };
    const attempt: Attempt = { id: request.attemptId };
    this.currentAttempt = attempt;
    this.pendingAttempt = attempt;
    latestAttempt = attempt;
    this.setFeedback({ attemptId, phase: "pending" });

    try {
      await this.observer.mutate(request);
    } catch (error) {
      // An uncertain POST can still be confirmed by the matching session read.
      if (this.feedback?.attemptId !== attemptId || this.feedback.phase !== "confirmed") {
        throw error;
      }
    } finally {
      if (this.pendingAttempt === attempt) {
        this.pendingAttempt = null;
      }
      if (
        this.currentAttempt === attempt &&
        this.feedback?.attemptId === attemptId &&
        this.feedback?.phase === "pending"
      ) {
        this.setFeedback({ attemptId, phase: "unresolved" });
      }
      this.observer.reset();
    }
  }

  // 
  applyResult(
    attemptId: string,
    session: AuthenticatedSessionIdentityBrowserProjection,
  ): boolean {
    return this.reconcileAttempt(attemptId, session);
  }

  // 
  async onSettled(
    data: AuthenticatedSessionIdentityBrowserProjection | undefined,
    error: Error | null,
    variables: SignInTransportRequest,
    _onMutateResult: unknown,
    _context: MutationFunctionContext,
  ): Promise<void> {
    const attempt = this.currentAttempt;
    if (
      attempt === null ||
      attempt.id !== variables.attemptId ||
      latestAttempt !== attempt
    ) {
      return;
    }

    if (error !== null) {
      if (error instanceof SignInOutcomeError && error.outcome === "rejected") {
        this.setFeedback({ attemptId: attempt.id, phase: "rejected" });
        return;
      }
      if (error instanceof SignInOutcomeError && error.outcome === "unavailable") {
        this.setFeedback({ attemptId: attempt.id, phase: "unavailable" });
        return;
      }
      if (!(error instanceof SignInOutcomeError) || error.outcome === "uncertain") {
        try {
          const { outcome } = await this.accountSession.readSession();
          if (
            this.currentAttempt === attempt &&
            latestAttempt === attempt &&
            outcome.kind === "confirmed" &&
            this.applyResult(attempt.id, outcome.session)
          ) return;
        } catch {
          // A failed recovery read cannot establish the outcome of sign-in.
        }
      }
      if (this.currentAttempt !== attempt || latestAttempt !== attempt) return;
      this.setFeedback({ attemptId: attempt.id, phase: "unresolved" });
      return;
    }

    if (data === undefined || !this.applyResult(attempt.id, data)) {
      this.setFeedback({ attemptId: attempt.id, phase: "unresolved" });
    }
  }

  // 
  reconcileAttempt(
    attemptId: string,
    session: AuthenticatedSessionIdentityBrowserProjection,
  ): boolean {
    const attempt = this.currentAttempt;
    if (
      attempt === null ||
      attempt.id !== attemptId ||
      latestAttempt !== attempt ||
      session.originatingAttemptId !== attemptId
    ) {
      return false;
    }

    committedSession = { ...session };
    this.setFeedback({ attemptId, phase: "confirmed" });
    for (const listener of committedSessionListeners) {
      listener();
    }
    return true;
  }
}

export function useAccountSignInMutation(): AccountSignInMutation {
  const queryClient = useQueryClient();
  return useMemo(() => new AccountSignInMutation(queryClient), [queryClient]);
}

export function useSignInFeedback(
  mutation: AccountSignInMutation,
): SignInFeedback | null {
  return useSyncExternalStore(
    mutation.subscribe,
    mutation.getSnapshot,
    getServerSession,
  );
}

// 
