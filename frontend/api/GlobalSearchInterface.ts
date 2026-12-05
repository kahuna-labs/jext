import { ApiResponseOutcomeInterpreter } from "./ApiResponseOutcomeInterpreter";
import { RemoteCallCoordinationGuard } from "./RemoteCallCoordinationGuard";
import { SharedApiClient } from "./SharedApiClient";
import { hasValidSearchDestinationContext } from "./reportingSearchContracts";
import type { AuthorizedSearchDestinationBrowserProjection } from "../models/browserProjections";

export type SearchScope = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  query: string;
}>;

function decodeSearchResults(
  body: unknown,
): readonly AuthorizedSearchDestinationBrowserProjection[] | undefined {
  if (!Array.isArray(body) || !body.every((item: unknown) => {
    if (typeof item !== "object" || item === null || Array.isArray(item)) return false;
    const value = item as Record<string, unknown>;
    return typeof value.objectType === "string" &&
      typeof value.id === "string" && value.id.trim().length > 0 &&
      (value.label === null || typeof value.label === "string") &&
      (value.preview === null || typeof value.preview === "string") &&
      hasValidSearchDestinationContext(value.objectType, value.context);
  })) return undefined;

  return body as readonly AuthorizedSearchDestinationBrowserProjection[];
}

class SearchHttpError extends Error {
  constructor(readonly status: number) {
    super(`Search request failed with HTTP ${status}`);
    this.name = "SearchHttpError";
  }
}

export class GlobalSearchInterface {
  private readonly guard = new RemoteCallCoordinationGuard();
  private readonly interpreter = new ApiResponseOutcomeInterpreter();
  private readonly inFlight = new Map<
    string,
    Promise<readonly AuthorizedSearchDestinationBrowserProjection[]>
  >();
  private nextIndependentRequest = 0;

  constructor(private readonly client = new SharedApiClient()) {}

  search(
    scope: SearchScope,
    cycleId?: string,
  ): Promise<readonly AuthorizedSearchDestinationBrowserProjection[]> {
    const { actorId, sessionId, workspaceId } = scope;
    const term = scope.query.trim();

    if (term.length === 0) {
      return Promise.reject(
        new Error("A nonblank search term is required"),
      );
    }

    const contextId = JSON.stringify([actorId, sessionId, workspaceId]);
    // Only calls belonging to the same automatic cycle may share a response.
    // Callers without a cycle identity represent independent requests.
    const cycle = cycleId === undefined
      ? ["independent", ++this.nextIndependentRequest]
      : ["automatic", cycleId];
    const key = JSON.stringify([actorId, sessionId, workspaceId, term, cycle]);
    const existing = this.inFlight.get(key);
    if (existing !== undefined) {
      return existing;
    }

    const dispatched = this.guard.dispatchAutomatic(contextId, key, () =>
      this.requestSearch(workspaceId, term),
    );

    if (dispatched === null) {
      return Promise.reject(new Error("The search dispatch was suppressed"));
    }

    const tracked = dispatched.finally(() => {
      this.inFlight.delete(key);
    });
    this.inFlight.set(key, tracked);
    return tracked;
  }

  private async requestSearch(
    workspaceId: string,
    term: string,
  ): Promise<readonly AuthorizedSearchDestinationBrowserProjection[]> {
    const url = new URL(
      `/api/workspaces/${encodeURIComponent(workspaceId)}/search`,
      window.location.origin,
    );
    url.searchParams.set("term", term);

    const outcome = await this.client.request(new Request(url, { method: "GET" }));
    const result = await this.interpreter.decodeJson(outcome, decodeSearchResults);
    switch (result.kind) {
      case "confirmed":
        return result.value;
      case "http-error":
        throw new SearchHttpError(result.status);
      case "transport-error":
        throw result.error;
      case "invalid-response":
        throw new Error("Invalid search response", { cause: result.error });
    }
  }
}
