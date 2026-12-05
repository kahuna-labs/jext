import * as React from "react";
import { Alert, Box, Button, Stack, TextField, Typography } from "@mui/material";
import { useForm } from "react-hook-form";

import type { SignInTransportRequest } from "../../api/accountSchemas";
import {
  useAccountSignInMutation,
  useSignInFeedback,
} from "../../mutations/AccountSignInMutation";

type FormValues = {
  email: string;
  password: string;
  totp: string;
};

type Submission = Readonly<{
  attemptId: string;
  phase: "pending" | "settled" | "unresolved";
}>;

export function SignInForm(): React.JSX.Element {
  const mutation = useAccountSignInMutation();
  const feedback = useSignInFeedback(mutation);
  const pendingRef = React.useRef(false);
  const [submission, setSubmission] = React.useState<Submission | null>(null);

  const {
    register,
    handleSubmit,
    formState: { errors },
  } = useForm<FormValues>({
    defaultValues: { email: "", password: "", totp: "" },
  });

  const { ref: emailRef, ...emailField } = register("email", {
    required: "Enter your email address.",
    validate: (value) => {
      const input = document.createElement("input");
      input.type = "email";
      input.value = value;
      return !input.validity.typeMismatch || "Enter a valid email address.";
    },
  });

  const { ref: passwordRef, ...passwordField } = register("password", {
    required: "Enter your password.",
    validate: (value) => value.trim().length > 0 || "Enter your password.",
  });

  const { ref: totpRef, ...totpField } = register("totp", {
    validate: (value) =>
      value === "" || /^[0-9]{6}$/.test(value) || "Enter a six-digit verification code.",
  });

  // 
  const submit = (
    values: Readonly<Omit<SignInTransportRequest, "attemptId">>,
  ): void => {
    if (pendingRef.current) {
      return;
    }

    const request: SignInTransportRequest = {
      email: values.email,
      password: values.password,
      ...(values.totp === undefined || values.totp === ""
        ? {}
        : { totp: values.totp }),
      attemptId: crypto.randomUUID(),
    };
    const { attemptId, ...credentials } = request;

    pendingRef.current = true;
    setSubmission({ attemptId, phase: "pending" });

    const dispatch = async (): Promise<void> => {
      try {
        await mutation.submit(credentials, attemptId);
        setSubmission({ attemptId, phase: "settled" });
      } catch {
        setSubmission({ attemptId, phase: "unresolved" });
      } finally {
        pendingRef.current = false;
      }
    };

    void dispatch();
  };

  const pending = submission?.phase === "pending";
  const confirmed =
    submission !== null &&
    feedback?.attemptId === submission.attemptId &&
    feedback.phase === "confirmed";
  const rejected =
    submission !== null &&
    feedback?.attemptId === submission.attemptId &&
    feedback.phase === "rejected";
  const unavailable =
    submission !== null &&
    feedback?.attemptId === submission.attemptId &&
    feedback.phase === "unavailable";

  return (
    <Box component="form" noValidate onSubmit={handleSubmit(submit)}>
      <Stack spacing={2}>
        <Typography component="h1" variant="h5">
          Sign in
        </Typography>

        <TextField
          {...emailField}
          inputRef={emailRef}
          label="Email"
          type="email"
          autoComplete="username"
          required
          fullWidth
          error={Boolean(errors.email)}
          helperText={errors.email?.message}
        />

        <TextField
          {...passwordField}
          inputRef={passwordRef}
          label="Password"
          type="password"
          autoComplete="current-password"
          required
          fullWidth
          error={Boolean(errors.password)}
          helperText={errors.password?.message}
        />

        <TextField
          {...totpField}
          inputRef={totpRef}
          label="Verification code"
          autoComplete="one-time-code"
          inputProps={{ inputMode: "numeric" }}
          error={Boolean(errors.totp)}
          helperText={errors.totp?.message ?? "Enter the code if your account requires it."}
          fullWidth
        />

        <Button type="submit" variant="contained" disabled={pending}>
          {pending ? "Signing in…" : "Sign in"}
        </Button>

        {/*  */}
        {submission !== null &&
          (pending ? (
            <Alert severity="info" role="status">
              Signing in…
            </Alert>
          ) : confirmed ? (
            <Alert severity="success" role="status">
              Sign-in confirmed.
            </Alert>
          ) : rejected ? (
            <Alert severity="warning" role="status">
              Sign-in was rejected.
            </Alert>
          ) : unavailable ? (
            <Alert severity="warning" role="status">
              Sign-in is unavailable and could not be confirmed.
            </Alert>
          ) : (
            <Alert severity="warning" role="status">
              Sign-in could not be confirmed.
            </Alert>
          ))}
      </Stack>
    </Box>
  );
}

// 
