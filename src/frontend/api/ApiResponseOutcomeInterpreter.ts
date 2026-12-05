/** HTTP classification is evidence about the response, not a domain result. */
export type HttpClassification =
  | "invalid"
  | "denied"
  | "conflict"
  | "unavailable"
  | "other";

export type HttpResponseOutcome = Readonly<{
  kind: "http";
  response: Response;
  status: number;
  classification: HttpClassification;
}>;

export type TransportFailureOutcome = Readonly<{
  kind: "transport-error";
  error: unknown;
}>;

/** All HTTP statuses retain the original, unconsumed response. */
export type RequestOutcome = HttpResponseOutcome | TransportFailureOutcome;
export type ApiResponseOutcome = RequestOutcome;

/** A decoded value is confirmed only by the caller's endpoint-specific decoder. */
export type ClientResult<T> =
  | Readonly<{ kind: "confirmed"; value: T; response: Response }>
  | Readonly<{ kind: "http-error"; response: Response; status: number; classification: HttpClassification }>
  | Readonly<{ kind: "transport-error"; error: unknown; response?: Response }>
  | Readonly<{ kind: "invalid-response"; response: Response; error?: unknown }>;

export type TransportOutcome<T> = ClientResult<T>;
export type ApiOutcome<T> = ClientResult<T>;

/** Carries rejection evidence across APIs that return Response or throw. */
export class RequestTransportError extends Error {
  constructor(readonly transportError: unknown) {
    super("The request failed before an HTTP response was received", { cause: transportError });
    this.name = "RequestTransportError";
  }
}

function classifyHttp(status: number): HttpClassification {
  if (status === 400 || status === 422) return "invalid";
  if (status === 401 || status === 403) return "denied";
  if (status === 409) return "conflict";
  if (status === 503) return "unavailable";
  return "other";
}

export class ApiResponseOutcomeInterpreter {
  /** Interpret a received Response or an untagged rejection. */
  interpret(responseOrError: unknown): RequestOutcome {
    if (responseOrError instanceof RequestTransportError) {
      return this.interpretTransportFailure(responseOrError.transportError);
    }
    if (!(responseOrError instanceof Response)) {
      return this.interpretTransportFailure(responseOrError);
    }

    const response = responseOrError;
    const status = response.status;

    return {
      kind: "http",
      response,
      status,
      classification: classifyHttp(status),
    };
  }

  /** Use for a known rejection, even if its reason happens to be a Response. */
  interpretTransportFailure(error: unknown): TransportFailureOutcome {
    return { kind: "transport-error", error };
  }

  /**
   * Decode a successful JSON response using the originating endpoint's
   * validator, including any required scope and receipt matching. Returning
   * undefined or throwing rejects the body. The original Response is retained.
   */
  async decodeJson<T>(
    outcome: RequestOutcome,
    decode: (body: unknown) => T | undefined,
  ): Promise<ClientResult<T>> {
    if (outcome.kind === "transport-error") return outcome;
    const { response, status, classification } = outcome;
    if (!response.ok) return { kind: "http-error", response, status, classification };

    let copy: Response;
    try {
      copy = response.clone();
    } catch (error) {
      return { kind: "invalid-response", response, error };
    }

    let text: string;
    try {
      text = await copy.text();
    } catch (error) {
      return { kind: "transport-error", response, error };
    }

    try {
      const body: unknown = JSON.parse(text);
      const value = decode(body);
      return value === undefined
        ? { kind: "invalid-response", response }
        : { kind: "confirmed", value, response };
    } catch (error) {
      return { kind: "invalid-response", response, error };
    }
  }
}
