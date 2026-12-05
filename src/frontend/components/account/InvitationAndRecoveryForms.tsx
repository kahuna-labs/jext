import { useEffect, useRef, useState } from "react";
import { useMutation } from "@tanstack/react-query";
import type { MutationFunctionContext } from "@tanstack/react-query";
import { useForm } from "react-hook-form";
import { Alert, Box, Button, Stack, TextField, Typography } from "@mui/material";

import { AccountSessionInterface } from "../../api/AccountSessionInterface";
import type { AccountOutcome } from "../../api/AccountSessionInterface";
import type {
  RecoveryIssuanceTransportRequest,
  RecoveryOutcomeTransportResponse,
  RecoveryRedemptionTransportRequest,
} from "../../api/accountSchemas";
import { AccountRequestFailure, AccountRequestMutation } from "../../mutations/AccountRequestMutation";
import type { AccountRequestVariables, RecoveryOrigin } from "../../mutations/AccountRequestMutation";

type RecoveryKind = keyof Readonly<{ issuance: true; redemption: true }>;

type RecoveryVariables = Extract<AccountRequestVariables, { kind: "recoveryRequest" | "recoveryRedemption" }>;

type Feedback = "pending" | "confirmed" | "rejected" | "uncertain" | null;

function feedbackContent(
  kind: RecoveryKind,
  feedback: Exclude<Feedback, null>,
): { severity: "info" | "success" | "error" | "warning"; text: string } {
  switch (feedback) {
    case "pending":
      return { severity: "info", text: "Request in progress." };
    case "confirmed":
      return kind === "issuance"
        ? {
            severity: "info",
            text: "If the address is eligible, recovery instructions may be sent. Delivery is not confirmed.",
          }
        : { severity: "success", text: "Password reset confirmed." };
    case "rejected":
      return {
        severity: "error",
        text: "The recovery request could not be completed.",
      };
    case "uncertain":
      return {
        severity: "warning",
        text: "The request outcome could not be confirmed.",
      };
  }
}

export function InvitationAndRecoveryForms() {
  const [accountSession] = useState(() => new AccountSessionInterface());
  const [accountRequest] = useState(() => new AccountRequestMutation({ recovery: reconcileRequest }));
  const [issuanceFeedback, setIssuanceFeedback] = useState<Feedback>(null);
  const [redemptionFeedback, setRedemptionFeedback] = useState<Feedback>(null);
  const [linkChallenge] = useState(
    () => new URLSearchParams(window.location.hash.slice(1)).get("challenge") ?? "",
  );
  const activeRequests = useRef<Record<RecoveryKind, string | null>>({
    issuance: null,
    redemption: null,
  });
  const mounted = useRef(true);
  const issuanceInput = useRef<{ requestId: string; value: RecoveryIssuanceTransportRequest } | null>(null);
  const redemptionInput = useRef<{ requestId: string; value: RecoveryRedemptionTransportRequest } | null>(null);

  const issuanceForm = useForm<RecoveryIssuanceTransportRequest>({
    defaultValues: { email: "" },
  });
  const redemptionForm = useForm<RecoveryRedemptionTransportRequest>({
    defaultValues: { challenge: linkChallenge, password: "" },
  });

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      issuanceInput.current = null;
      redemptionInput.current = null;
    };
  }, []);

  function applyRecoveryOutcome(
    result: PromiseSettledResult<RecoveryOutcomeTransportResponse>,
    origin: RecoveryOrigin,
  ): void {
    let feedback: Exclude<Feedback, null>;
    if (result.status === "rejected") {
      feedback = result.reason instanceof AccountRequestFailure &&
        (result.reason.kind === "rejected" || result.reason.kind === "denied" || result.reason.kind === "conflict")
        ? "rejected" : "uncertain";
    } else {
      switch (result.value.outcome) {
        case "confirmed":
          feedback = "confirmed";
          break;
        case "rejected":
          feedback = "rejected";
          break;
        case "unavailable":
          feedback = "uncertain";
          break;
      }
    }

    if (origin.kind === "issuance") {
      setIssuanceFeedback(feedback);
    } else {
      setRedemptionFeedback(feedback);
    }
  }

  function reconcileRequest(
    result: PromiseSettledResult<RecoveryOutcomeTransportResponse>,
    origin: RecoveryOrigin,
  ): void {
    if (
      !mounted.current ||
      activeRequests.current[origin.kind] !== origin.requestId
    ) {
      return;
    }

    activeRequests.current[origin.kind] = null;
    applyRecoveryOutcome(result, origin);
  }

  async function sendRecovery(
    variables: RecoveryVariables,
  ): Promise<AccountOutcome<RecoveryOutcomeTransportResponse>> {
    if (variables.kind === "recoveryRequest") {
      const input = issuanceInput.current;
      if (input === null || input.requestId !== variables.origin.requestId) {
        throw new Error("Recovery request input is unavailable");
      }
      issuanceInput.current = null;
      return accountSession["/api/account/recovery-requests"](input.value)
        .then((result) => result.outcome);
    }
    const input = redemptionInput.current;
    if (input === null || input.requestId !== variables.origin.requestId) {
      throw new Error("Recovery redemption input is unavailable");
    }
    redemptionInput.current = null;
    return accountSession["/api/account/recovery-redemptions"](input.value)
      .then((result) => result.outcome);
  }

  async function settleRecovery(
    data: AccountOutcome<RecoveryOutcomeTransportResponse> | undefined,
    error: Error | null,
    variables: RecoveryVariables,
    onMutateResult: unknown,
    context: MutationFunctionContext,
  ): Promise<void> {
    await accountRequest.onSettled(data, error, variables, onMutateResult, context);
  }

  const issuanceMutation = useMutation<
    AccountOutcome<RecoveryOutcomeTransportResponse>, Error, RecoveryVariables, unknown
  >({ mutationFn: sendRecovery, onSettled: settleRecovery, retry: false, gcTime: 0 });

  const redemptionMutation = useMutation<
    AccountOutcome<RecoveryOutcomeTransportResponse>, Error, RecoveryVariables, unknown
  >({ mutationFn: sendRecovery, onSettled: settleRecovery, retry: false, gcTime: 0 });

  function recoveryRequest(
    values: Readonly<RecoveryIssuanceTransportRequest>,
  ): void {
    if (activeRequests.current.issuance !== null) {
      return;
    }

    const origin: RecoveryOrigin = {
      requestId: crypto.randomUUID(),
      kind: "issuance",
    };
    activeRequests.current.issuance = origin.requestId;
    setIssuanceFeedback("pending");
    issuanceInput.current = { requestId: origin.requestId, value: { email: values.email } };
    issuanceMutation.mutate({ kind: "recoveryRequest", origin: { ...origin, kind: "issuance" } });
  }

  function challenge(
    values: Readonly<RecoveryRedemptionTransportRequest>,
  ): void {
    if (activeRequests.current.redemption !== null) {
      return;
    }

    const origin: RecoveryOrigin = {
      requestId: crypto.randomUUID(),
      kind: "redemption",
    };
    activeRequests.current.redemption = origin.requestId;
    setRedemptionFeedback("pending");
    redemptionInput.current = {
      requestId: origin.requestId,
      value: { challenge: values.challenge, password: values.password },
    };
    redemptionMutation.mutate({ kind: "recoveryRedemption", origin: { ...origin, kind: "redemption" } });
  }

  const { ref: emailRef, ...emailField } = issuanceForm.register("email", {
    required: "Enter your email address.",
    pattern: {
      value: /^[^\s@]+@[^\s@]+$/,
      message: "Enter a valid email address.",
    },
  });
  const { ref: challengeRef, ...challengeField } = redemptionForm.register(
    "challenge",
    {
      validate: (value) =>
        value.trim().length > 0 || "Enter the recovery challenge.",
    },
  );
  const { ref: passwordRef, ...passwordField } = redemptionForm.register(
    "password",
    {
      validate: (value) =>
        value.trim().length > 0 || "Enter a replacement password.",
    },
  );

  const issuanceMessage =
    issuanceFeedback === null
      ? null
      : feedbackContent("issuance", issuanceFeedback);
  const redemptionMessage =
    redemptionFeedback === null
      ? null
      : feedbackContent("redemption", redemptionFeedback);

  return (
    <Box sx={{ display: "grid", gridTemplateColumns: { xs: "minmax(0, 1fr)", sm: "repeat(2, minmax(0, 1fr))" }, gap: 3 }}>
      <Box
        component="form"
        noValidate
        onSubmit={issuanceForm.handleSubmit(recoveryRequest)}
      >
        <Stack spacing={2}>
          <Typography component="h2" variant="h6">
            Request recovery instructions
          </Typography>
          <TextField
            {...emailField}
            inputRef={emailRef}
            label="Email"
            type="email"
            autoComplete="email"
            required
            fullWidth
            error={Boolean(issuanceForm.formState.errors.email)}
            helperText={issuanceForm.formState.errors.email?.message}
          />
          <Button
            type="submit"
            variant="contained"
            disabled={issuanceMutation.isPending}
          >
            Request recovery
          </Button>
          {issuanceMessage !== null && (
            <Alert severity={issuanceMessage.severity} role="status">
              {issuanceMessage.text}
            </Alert>
          )}
        </Stack>
      </Box>

      <Box
        component="form"
        noValidate
        onSubmit={redemptionForm.handleSubmit(challenge)}
      >
        <Stack spacing={2}>
          <Typography component="h2" variant="h6">
            Complete invitation or recovery
          </Typography>
          <TextField
            {...challengeField}
            inputRef={challengeRef}
            label="Invitation or recovery challenge"
            autoComplete="off"
            required
            fullWidth
            error={Boolean(redemptionForm.formState.errors.challenge)}
            helperText={redemptionForm.formState.errors.challenge?.message}
          />
          <TextField
            {...passwordField}
            inputRef={passwordRef}
            label="New password"
            type="password"
            autoComplete="new-password"
            required
            fullWidth
            error={Boolean(redemptionForm.formState.errors.password)}
            helperText={redemptionForm.formState.errors.password?.message}
          />
          <Button
            type="submit"
            variant="contained"
            disabled={redemptionMutation.isPending}
          >
            Set password
          </Button>
          {redemptionMessage !== null && (
            <Alert severity={redemptionMessage.severity} role="status">
              {redemptionMessage.text}
            </Alert>
          )}
        </Stack>
      </Box>
    </Box>
  );
}
