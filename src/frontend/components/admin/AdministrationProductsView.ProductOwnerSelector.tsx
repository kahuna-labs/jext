import { useEffect, useId, useState } from "react";
import type { FormEvent, ReactElement } from "react";
import { SharedApiClient } from "../../api/SharedApiClient";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import {
  Alert,
  Box,
  Button,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  Typography,
} from "@mui/material";
import type { SelectChangeEvent } from "@mui/material";
import { useQuery } from "@tanstack/react-query";
import {
  AdministrationDiscoveryInterface,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  BoundaryOutcome,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  ProductOwnerCandidateRuntimeReadModel,
} from "../../models/browserProjections";
import type { AdministrationProductsView } from "./AdministrationProductsView";

type Product = Readonly<{
  id: string;
  revision: number;
}>;

type OwnerSelection = Readonly<{
  actorId: string;
  workspaceId: string;
  productId: string;
  accountId: string;
  revision: number;
}>;

type OwnerInteraction = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  productId: string;
  productRevision: number;
  selection: OwnerSelection | null;
}>;

type Props = Readonly<{
  context: Parameters<typeof AdministrationProductsView>[0]["context"];
  product: Product;
  interaction: OwnerInteraction | null;
  onOpen: (product: Product) => void;
  onChange: (selection: OwnerSelection | null) => void;
  onCancel: () => void;
  onSave: (values: Readonly<{ accountId: string; revision: number }>) => void;
  authorized: boolean;
  pending: boolean;
}>;

type ReadFailureKind = Exclude<BoundaryOutcome<never>["kind"], "confirmed">;

class CandidateReadFailure extends Error {
  constructor(readonly kind: ReadFailureKind) {
    super(
      {
        denied: "Access to owner candidates was denied.",
        unavailable: "Owner candidates are unavailable.",
        stale: "The owner candidate result no longer matches its requested scope.",
        rejected: "The owner candidate request was rejected.",
        "http-failure": "The server could not load owner candidates.",
        "transport-failure": "The owner candidate request failed in transit.",
        uncertain: "The owner candidate request outcome is uncertain.",
      }[kind],
    );
    this.name = "CandidateReadFailure";
  }
}

async function readCandidates(
  discovery: AdministrationDiscoveryInterface,
  actorId: string,
  workspaceId: string,
  productId: string,
): Promise<ProductOwnerCandidateRuntimeReadModel> {
  const outcome = await discovery.choices({ actorId, workspaceId, productId });
  if (outcome.kind !== "confirmed") {
    throw new CandidateReadFailure(outcome.kind);
  }

  const result = outcome.value;
  if (
    result.scope.actorId !== actorId ||
    result.scope.workspaceId !== workspaceId ||
    result.scope.productId !== productId
  ) {
    throw new CandidateReadFailure("stale");
  }

  const candidates = result.productOwnerCandidates;
  if (candidates === undefined) {
    throw new Error("The Product owner candidate projection was not returned.");
  }
  if (
    candidates.actorId !== actorId ||
    candidates.workspaceId !== workspaceId ||
    candidates.productId !== productId
  ) {
    throw new CandidateReadFailure("stale");
  }

  return candidates;
}

// AdministrationProductsView must mount this controlled selector under a
// matching owner-add decision and bind its parent-owned interaction and save.
export function ProductOwnerSelector({
  context,
  product,
  interaction,
  onOpen,
  onChange,
  onCancel,
  onSave,
  authorized,
  pending,
}: Props): ReactElement {
  const [discovery] = useState(() => new AdministrationDiscoveryInterface(new SharedApiClient(), new RemoteCallCoordinationGuard()));
  const labelId = useId();
  const { actorId, sessionId, workspaceId } = context;

  const interactionMatches =
    interaction !== null &&
    interaction.actorId === actorId &&
    interaction.sessionId === sessionId &&
    interaction.workspaceId === workspaceId &&
    interaction.productId === product.id;
  const currentInteraction = interactionMatches ? interaction : null;
  const productRevisionMatches =
    currentInteraction !== null &&
    currentInteraction.productRevision === product.revision;

  // 
  const query = useQuery({
    queryKey: [
      "product-owner-candidates",
      actorId,
      sessionId,
      workspaceId,
      product.id,
    ],
    queryFn: () =>
      readCandidates(discovery, actorId, workspaceId, product.id),
    enabled: currentInteraction !== null,
    retry: false,
  });

  const denied =
    query.isError &&
    query.error instanceof CandidateReadFailure &&
    query.error.kind === "denied";
  const visibleCandidates =
    currentInteraction === null || denied ? undefined : query.data;
  const selection = currentInteraction?.selection ?? null;

  let selectionMatchesOrigin = false;
  let selectedCandidate:
    | ProductOwnerCandidateRuntimeReadModel["candidates"][number]
    | undefined;
  if (selection !== null) {
    const selected = selection;
    selectionMatchesOrigin =
      selected.actorId === actorId &&
      selected.workspaceId === workspaceId &&
      selected.productId === product.id;
    if (selectionMatchesOrigin && visibleCandidates !== undefined) {
      selectedCandidate = visibleCandidates.candidates.find(
        (candidate) =>
          candidate.accountId === selected.accountId &&
          candidate.revision === selected.revision,
      );
    }
  }

  useEffect(() => {
    if (interaction !== null && !interactionMatches) {
      onCancel();
    }
  }, [interaction, interactionMatches, onCancel]);

  useEffect(() => {
    if (currentInteraction === null || selection === null) {
      return;
    }
    if (
      !selectionMatchesOrigin ||
      denied ||
      (query.isSuccess && !query.isFetching && selectedCandidate === undefined)
    ) {
      onChange(null);
    }
  }, [
    currentInteraction,
    selection,
    selectionMatchesOrigin,
    denied,
    query.isSuccess,
    query.isFetching,
    selectedCandidate,
    onChange,
  ]);

  const choicesCurrent =
    currentInteraction !== null &&
    productRevisionMatches &&
    authorized &&
    !pending &&
    query.isSuccess &&
    !query.isFetching;

  function open(openedProduct: Product): void {
    if (currentInteraction === null) {
      onOpen(openedProduct);
    }
  }

  // 
  function change(event: SelectChangeEvent<string>): void {
    if (!choicesCurrent || query.data === undefined) {
      return;
    }

    const candidate = query.data.candidates.find(
      (item) => item.accountId === event.target.value,
    );
    if (candidate === undefined) {
      throw new Error("The selected account is not a current owner candidate.");
    }

    onChange({
      actorId,
      workspaceId,
      productId: product.id,
      accountId: candidate.accountId,
      revision: candidate.revision,
    });
  }

  function save(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    if (!choicesCurrent || selectedCandidate === undefined) {
      return;
    }

    onSave({
      accountId: selectedCandidate.accountId,
      revision: selectedCandidate.revision,
    });
  }

  return (
    <Box component="form" onSubmit={save}>
      <Stack spacing={1}>
        <FormControl fullWidth disabled={!authorized || pending || (
          currentInteraction !== null && !productRevisionMatches
        )}>
          <InputLabel id={labelId}>Product owner</InputLabel>
          <Select<string>
            labelId={labelId}
            label="Product owner"
            value={selectedCandidate?.accountId ?? ""}
            onOpen={() => open(product)}
            onChange={change}
          >
            {visibleCandidates?.candidates.map((candidate) => (
              <MenuItem
                key={candidate.accountId}
                value={candidate.accountId}
                disabled={!choicesCurrent}
              >
                {candidate.name}
              </MenuItem>
            ))}
            {visibleCandidates === undefined && (
              <MenuItem disabled value="">
                {query.isError && currentInteraction !== null
                  ? "Candidates unavailable"
                  : "Loading owner candidates…"}
              </MenuItem>
            )}
            {visibleCandidates !== undefined &&
              visibleCandidates.candidates.length === 0 && (
                <MenuItem disabled value="">
                  No eligible owner candidates
                </MenuItem>
              )}
          </Select>
        </FormControl>

        {currentInteraction !== null && !productRevisionMatches && (
          <Alert severity="warning">
            The Product changed. Cancel and reopen the owner selection to review
            its current revision.
          </Alert>
        )}

        {currentInteraction !== null && query.isFetching && (
          <Typography role="status">
            {query.data === undefined
              ? "Loading owner candidates…"
              : "Refreshing owner candidates…"}
          </Typography>
        )}

        {currentInteraction !== null && query.isError && (
          <Alert
            severity="warning"
            action={
              <Button
                color="inherit"
                size="small"
                disabled={query.isFetching}
                onClick={() => {
                  void query.refetch({ cancelRefetch: false });
                }}
              >
                Retry
              </Button>
            }
          >
            {query.error.message}
            {visibleCandidates !== undefined
              ? " Previously loaded candidates are stale."
              : ""}
          </Alert>
        )}

        {currentInteraction !== null &&
          query.isSuccess &&
          !query.isFetching &&
          query.data.candidates.length === 0 && (
            <Typography>No eligible owner candidates were returned.</Typography>
          )}

        {currentInteraction !== null && (
          <Stack direction="row" spacing={1}>
            <Button
              type="submit"
              variant="contained"
              disabled={!choicesCurrent || selectedCandidate === undefined}
            >
              Save
            </Button>
            <Button type="button" onClick={onCancel}>
              Cancel
            </Button>
            {pending && <Typography role="status">Saving…</Typography>}
          </Stack>
        )}
      </Stack>
    </Box>
  );
}

/*  */
