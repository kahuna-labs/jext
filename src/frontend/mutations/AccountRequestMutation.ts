import type { MutationFunctionContext } from "@tanstack/react-query";
import type { AccountOutcome } from "../api/AccountSessionInterface";
import type {
  OwnAccountPasswordChangeTransportResponse,
  OwnAccountProfileTransportResponse,
  RecoveryOutcomeTransportResponse,
} from "../api/accountSchemas";

export type UsernameOrigin = Readonly<{
  requestId: string;
  actorId: string;
  accountId: string;
  revision: number;
  username: string;
}>;
export type PasswordOrigin = Readonly<{
  requestId: string;
  actorId: string;
  accountId: string;
}>;
export type RecoveryOrigin = Readonly<{
  requestId: string;
  kind: "issuance" | "redemption";
}>;

/** Only non-secret correlation data belongs in mutation variables. */
export type AccountRequestVariables =
  | Readonly<{ kind: "username"; origin: UsernameOrigin }>
  | Readonly<{ kind: "password"; origin: PasswordOrigin }>
  | Readonly<{ kind: "recoveryRequest"; origin: RecoveryOrigin & { kind: "issuance" } }>
  | Readonly<{ kind: "recoveryRedemption"; origin: RecoveryOrigin & { kind: "redemption" } }>;

type AccountResponse =
  | OwnAccountProfileTransportResponse
  | OwnAccountPasswordChangeTransportResponse
  | RecoveryOutcomeTransportResponse;

type FailureKind = "denied" | "rejected" | "conflict" | "unavailable" | "uncertain";

/** An unconfirmed outcome, without request data or credentials. */
export class AccountRequestFailure extends Error {
  constructor(readonly kind: FailureKind) {
    super(`Account request ${kind}`);
    this.name = "AccountRequestFailure";
  }
}

type Bindings =
  | Readonly<{ recovery: (result: PromiseSettledResult<RecoveryOutcomeTransportResponse>, origin: RecoveryOrigin) => void }>
  | Readonly<{
      username: (result: PromiseSettledResult<OwnAccountProfileTransportResponse>, origin: UsernameOrigin) => void | Promise<void>;
      password: (result: PromiseSettledResult<OwnAccountPasswordChangeTransportResponse>, origin: PasswordOrigin) => void;
    }>;

function failure(kind: FailureKind): PromiseRejectedResult {
  return { status: "rejected", reason: new AccountRequestFailure(kind) };
}

/** Binds settlements to the mounted originating forms, which own their guards. */
export class AccountRequestMutation {
  constructor(private readonly bindings: Bindings) {}

  async onSettled(
    data: AccountOutcome<AccountResponse> | undefined,
    error: Error | null,
    variables: AccountRequestVariables,
    _onMutateResult: unknown,
    _context: MutationFunctionContext,
  ): Promise<void> {
    if (variables.kind === "recoveryRequest" || variables.kind === "recoveryRedemption") {
      if (!("recovery" in this.bindings)) {
        throw new TypeError("Recovery settlement requires a recovery form binding");
      }
      if (error !== null || data === undefined || data.kind === "uncertain" || data.kind === "unavailable") {
        this.retainUncertainOutcome(variables.origin);
      } else if (data.kind !== "confirmed") {
        this.bindings.recovery(failure(data.kind), variables.origin);
      } else if ("outcome" in data.value && data.value.outcome === "confirmed") {
        this.bindings.recovery({ status: "fulfilled", value: data.value }, variables.origin);
      } else {
        this.retainUncertainOutcome(variables.origin);
      }
      return;
    }

    if (!("username" in this.bindings)) {
      throw new TypeError("Account settlement requires an account form binding");
    }
    const { origin } = variables;
    if (error !== null || data === undefined) {
      await this.reconcileAccountFailure(variables, "uncertain");
      return;
    }
    if (data.kind !== "confirmed") {
      await this.reconcileAccountFailure(variables, data.kind);
      return;
    }

    const value = data.value;
    if (!origin.requestId || !origin.actorId || origin.actorId !== origin.accountId ||
        !("accountId" in value) || value.accountId !== origin.accountId) {
      await this.reconcileAccountFailure(variables, "uncertain");
      return;
    }

    if (variables.kind === "username") {
      if (!("username" in value) || value.username !== variables.origin.username ||
          !Number.isFinite(value.revision) || !Number.isFinite(variables.origin.revision) ||
          value.revision <= variables.origin.revision) {
        await this.reconcileAccountFailure(variables, "uncertain");
        return;
      }
      await this.bindings.username({ status: "fulfilled", value }, variables.origin);
    } else if ("username" in value) {
      await this.reconcileAccountFailure(variables, "uncertain");
    } else {
      this.bindings.password({ status: "fulfilled", value }, variables.origin);
    }
  }

  retainUncertainOutcome(origin: RecoveryOrigin): void {
    if (!("recovery" in this.bindings)) {
      throw new TypeError("Recovery settlement requires a recovery form binding");
    }
    this.bindings.recovery(failure("uncertain"), origin);
  }

  private async reconcileAccountFailure(variables: Extract<AccountRequestVariables, { kind: "username" | "password" }>, kind: FailureKind): Promise<void> {
    if (!("username" in this.bindings)) {
      throw new TypeError("Account settlement requires an account form binding");
    }
    if (variables.kind === "username") {
      await this.bindings.username(failure(kind), variables.origin);
    } else {
      this.bindings.password(failure(kind), variables.origin);
    }
  }
}
