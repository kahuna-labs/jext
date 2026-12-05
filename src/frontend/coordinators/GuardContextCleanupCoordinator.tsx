import {
  createContext,
  useContext,
  useEffect,
  useMemo,
  type ReactElement,
  type ReactNode,
} from "react";
import { RemoteCallCoordinationGuard } from "../api/RemoteCallCoordinationGuard";
import { useCommittedSession } from "../mutations/AccountSignInMutation";
import { sessionGuardContextId } from "./AccessContextCoordinator";

export type ActiveGuardContext = Readonly<{
  guard: RemoteCallCoordinationGuard;
  contextId: string;
}>;

const GuardContext = createContext<ActiveGuardContext | null>(null);

export function GuardContextProvider({
  children,
}: {
  children: ReactNode;
}): ReactElement {
  const session = useCommittedSession();
  const accountId = session?.accountId ?? null;
  const sessionId = session?.sessionId ?? null;
  const originatingAttemptId = session?.originatingAttemptId ?? null;

  const activeContext = useMemo(() => {
    if (
      accountId === null ||
      sessionId === null ||
      originatingAttemptId === null
    ) {
      return null;
    }
    return {
      guard: new RemoteCallCoordinationGuard(),
      contextId: sessionGuardContextId({
        accountId,
        sessionId,
        originatingAttemptId,
      }),
    };
  }, [accountId, sessionId, originatingAttemptId]);

  return (
    <GuardContext.Provider value={activeContext}>
      {children}
    </GuardContext.Provider>
  );
}

export function useActiveGuardContext(): ActiveGuardContext | null {
  return useContext(GuardContext);
}

export function GuardContextCleanupCoordinator(): null {
  const activeContext = useActiveGuardContext();
  const guard = activeContext?.guard;
  const contextId = activeContext?.contextId;

  useEffect(() => {
    if (guard === undefined || contextId === undefined) {
      return;
    }
    return () => {
      guard.clearContext(contextId);
    };
  }, [guard, contextId]);

  return null;
}
