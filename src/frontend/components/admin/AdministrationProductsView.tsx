import { useEffect, useId, useRef, useState } from "react";
import type { FormEvent, ReactElement } from "react";
import {
  Alert,
  Box,
  Button,
  FormControl,
  InputLabel,
  List,
  ListItem,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import type { SelectChangeEvent } from "@mui/material";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AdministrationDiscoveryInterface,
} from "../../api/AdministrationDiscoveryInterface";
import type {
  AdministrationChoiceScope,
  AdministrationChoicesProjection,
} from "../../api/AdministrationDiscoveryInterface";
import { AccountAdministrationInterface } from "../../api/AccountAdministrationInterface";
import { RemoteCallCoordinationGuard } from "../../api/RemoteCallCoordinationGuard";
import { SharedApiClient } from "../../api/SharedApiClient";
import { invalidateAdministrationAccountChoices } from "../../queries/QueryClient";
import type { AdministrationChangeIntent, ProductOwnerSummaryProjection } from "../../api/AccountAdministrationInterface";
import { AccountAdministrationChangeMutation } from "../../mutations/AccountAdministrationChangeMutation";
import { ProductOwnerSelector } from "./AdministrationProductsView.ProductOwnerSelector";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  ScopedControlAccessBrowserProjection,
} from "../../models/browserProjections";

type Context = Pick<
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  "actorId" | "sessionId" | "workspaceId"
>;

type Props = Readonly<{ context: Context }>;

type ChoiceRead =
  | Readonly<{
      kind: "confirmed";
      value: AdministrationChoicesProjection;
    }>
  | Readonly<{ kind: "denied" }>;

type ProductChoice = NonNullable<
  AdministrationChoicesProjection["products"]
>[number];

type DirectoryRead =
  | Readonly<{
      kind: "confirmed";
      products: readonly ProductChoice[];
      controls: AdministrationChoicesProjection["controls"];
    }>
  | Readonly<{ kind: "denied" }>;

type OwnerRead =
  | Readonly<{ kind: "confirmed"; value: ProductOwnerSummaryProjection }>
  | Readonly<{ kind: "denied" }>;

class ChoiceReadError extends Error {
  constructor(
    kind:
      | "unavailable"
      | "stale"
      | "rejected"
      | "http-failure"
      | "transport-failure"
      | "uncertain",
  ) {
    const messages = {
      unavailable: "Administration choices are unavailable.",
      stale: "Administration choices do not match the requested scope.",
      rejected: "The administration choices request was rejected.",
      "http-failure": "The server could not load administration choices.",
      "transport-failure": "The administration choices request failed in transit.",
      uncertain: "The administration choices request outcome is uncertain.",
    };
    super(messages[kind]);
    this.name = "ChoiceReadError";
  }
}

async function loadChoices(
  discovery: AdministrationDiscoveryInterface,
  scope: AdministrationChoiceScope,
): Promise<ChoiceRead> {
  const outcome = await discovery.choices(scope);

  if (outcome.kind === "denied") {
    return { kind: "denied" };
  }
  if (outcome.kind !== "confirmed") {
    throw new ChoiceReadError(outcome.kind);
  }

  const projection = outcome.value;
  if (
    projection.scope.actorId !== scope.actorId ||
    projection.scope.workspaceId !== scope.workspaceId ||
    projection.scope.resourceType !== scope.resourceType ||
    projection.scope.resourceId !== scope.resourceId ||
    projection.scope.productId !== scope.productId
  ) {
    throw new ChoiceReadError("stale");
  }

  return { kind: "confirmed", value: projection };
}

async function loadDirectory(
  discovery: AdministrationDiscoveryInterface,
  context: Context,
): Promise<DirectoryRead> {
  const result = await loadChoices(discovery, {
    actorId: context.actorId,
    workspaceId: context.workspaceId,
  });
  if (result.kind === "denied") {
    return result;
  }

  const products = result.value.products;
  if (products === undefined) {
    throw new Error("The Product directory projection was not returned.");
  }
  return { kind: "confirmed", products, controls: result.value.controls };
}

type SelectorProps = Parameters<typeof ProductOwnerSelector>[0];
type OwnerInteraction = NonNullable<SelectorProps["interaction"]> & Readonly<{ generation: number }>;
type OwnerSelection = NonNullable<OwnerInteraction["selection"]>;
type ProductDraft =
  | Readonly<{ kind: "create"; name: string; goal: string; summary: string }>
  | Readonly<{ kind: "edit"; productId: string; revision: number; name: string;
      goal: string | undefined; summary: string | undefined }>;

const productTarget = (id: string): string => `product:${id}`;
const createTarget = "create-product";

function allows(
  controls: readonly ScopedControlAccessBrowserProjection[] | undefined,
  context: Context,
  action: string,
  resourceId: string,
  revision: number | null,
  field: string | null = null,
  relationship: string | null = null,
): boolean {
  return controls?.some((control) =>
    control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
    control.resourceId === resourceId && control.action === action &&
    control.field === field && control.relationship === relationship &&
    control.resourceRevision === revision && control.decision === "allowed",
  ) ?? false;
}

async function loadOwners(
  administration: AccountAdministrationInterface,
  context: Context,
  productId: string,
): Promise<OwnerRead> {
  const result = await administration.readOwners(context, productId);
  if (result.kind === "denied") return { kind: "denied" };
  if (result.kind !== "confirmed") {
    const messages = {
      unavailable: "Product owners are unavailable.",
      stale: "The Product ownership response is stale.",
      rejected: "The Product ownership request was rejected.",
      uncertain: "The Product ownership request outcome is uncertain.",
    };
    throw new Error(messages[result.kind]);
  }
  const value = result.value;
  if (result.actorId !== context.actorId || result.sessionId !== context.sessionId ||
      result.workspaceId !== context.workspaceId || value.actorId !== context.actorId ||
      value.sessionId !== context.sessionId || value.workspaceId !== context.workspaceId ||
      value.productId !== productId) {
    throw new Error("The Product ownership response does not match its requested scope.");
  }
  return { kind: "confirmed", value };
}

function ProductsScreen({ context }: Props): ReactElement {
  const [discovery] = useState(() => new AdministrationDiscoveryInterface(new SharedApiClient(), new RemoteCallCoordinationGuard()));
  const [administration] = useState(() => new AccountAdministrationInterface());
  const queryClient = useQueryClient();
  const [mutation] = useState(() => new AccountAdministrationChangeMutation(administration, queryClient));
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [ownerInteraction, setOwnerInteraction] = useState<OwnerInteraction | null>(null);
  const ownerGeneration = useRef(0);
  const [productDraft, setProductDraft] = useState<ProductDraft | null>(null);
  const [pendingTargets, setPendingTargets] = useState<ReadonlySet<string>>(() => new Set());
  const [blockedTargets, setBlockedTargets] = useState<ReadonlySet<string>>(() => new Set());
  const pendingRef = useRef(new Set<string>());
  const [notice, setNotice] = useState<{ target: string; message: string; severity: "success" | "warning" } | null>(null);
  const labelId = useId();

  const { actorId, sessionId, workspaceId } = context;
  const directoryKey = [
    "administration-product-directory",
    actorId,
    sessionId,
    workspaceId,
  ] as const;
  const scopedPrefix = [
    "administration-product-choices",
    actorId,
    sessionId,
    workspaceId,
  ] as const;
  const ownerPrefix = [
    "administration-product-owners",
    actorId,
    sessionId,
    workspaceId,
  ] as const;

  // 
  const directory = useQuery<DirectoryRead, Error>({
    queryKey: directoryKey,
    queryFn: () => loadDirectory(discovery, context),
    retry: false,
  });

  const directoryData = directory.data;
  const selectedProduct =
    directoryData?.kind === "confirmed"
      ? directoryData.products.find((item) => item.id === selectedId)
      : undefined;
  const selectedProductId = selectedProduct?.id ?? null;

  // 
  const scopedChoices = useQuery<ChoiceRead, Error>({
    queryKey: [...scopedPrefix, selectedProductId],
    enabled: selectedProductId !== null,
    queryFn: () => {
      if (selectedProductId === null) {
        throw new Error("A Product must be selected before loading its choices.");
      }
      return loadChoices(discovery, {
        actorId,
        workspaceId,
        resourceType: "product",
        resourceId: selectedProductId,
        productId: selectedProductId,
      });
    },
    retry: false,
  });

  const owners = useQuery<OwnerRead, Error>({
    queryKey: [...ownerPrefix, selectedProductId],
    enabled: selectedProductId !== null,
    queryFn: () => {
      if (selectedProductId === null) {
        throw new Error("A Product must be selected before loading its owners.");
      }
      return loadOwners(administration, context, selectedProductId);
    },
    retry: false,
  });

  useEffect(() => {
    if (directoryData?.kind === "denied") {
      setSelectedId(null);
      setOwnerInteraction(null);
      setProductDraft(null);
      queryClient.removeQueries({ queryKey: scopedPrefix });
      queryClient.removeQueries({ queryKey: ownerPrefix });
      queryClient.removeQueries({ queryKey: ["product-owner-candidates", actorId, sessionId, workspaceId] });
    } else if (directoryData?.kind === "confirmed" && selectedId !== null &&
        !directoryData.products.some((item) => item.id === selectedId)) {
      setSelectedId(null);
      setOwnerInteraction(null);
      setProductDraft((draft) => draft?.kind === "edit" ? null : draft);
    }
  }, [directoryData, selectedId, actorId, sessionId, workspaceId, queryClient]);

  function product(event: SelectChangeEvent<string>): void {
    if (
      directoryData?.kind !== "confirmed" ||
      directory.isError
    ) {
      return;
    }

    const productId = event.target.value;
    setOwnerInteraction(null);
    setProductDraft(null);
    if (productId === "") {
      setSelectedId(null);
      return;
    }

    const selected = directoryData.products.find((item) => item.id === productId);
    if (selected === undefined) {
      throw new Error("The selected Product is not in the current directory.");
    }

    setSelectedId(selected.id);
  }

  const scopedData = scopedChoices.data;
  const scopedProjection =
    scopedData?.kind === "confirmed" ? scopedData.value : undefined;
  useEffect(() => {
    if (scopedData?.kind === "denied" && selectedProductId !== null) {
      setOwnerInteraction(null);
      queryClient.removeQueries({
        queryKey: ["product-owner-candidates", actorId, sessionId, workspaceId, selectedProductId],
        exact: true,
      });
    }
  }, [scopedData, selectedProductId, actorId, sessionId, workspaceId, queryClient]);
  const associations = scopedProjection?.ownerships?.filter(
    (association) => association.productId === selectedProductId,
  );

  const currentProductChoices = selectedProduct !== undefined &&
    directoryData?.kind === "confirmed" && !directory.isFetching && !directory.isError &&
    scopedData?.kind === "confirmed" && !scopedChoices.isFetching && !scopedChoices.isError;
  const canCreate = !blockedTargets.has(createTarget) && directoryData?.kind === "confirmed" && !directory.isFetching && !directory.isError &&
    allows(directoryData.controls, context, "product_create", workspaceId, null) &&
    ["name", "goal", "summary"].every((field) =>
      allows(directoryData.controls, context, "product_create", workspaceId, null, field));
  const canProductAction = (action: string): boolean =>
    currentProductChoices && selectedProduct !== undefined && !blockedTargets.has(productTarget(selectedProduct.id)) &&
    allows(scopedProjection?.controls, context, action, selectedProduct.id, selectedProduct.revision) &&
    (!action.startsWith("product_owner_") ||
      allows(scopedProjection?.controls, context, action, selectedProduct.id, selectedProduct.revision, null, "owner"));
  const canEditField = (field: string): boolean =>
    canProductAction("product_edit") && selectedProduct !== undefined &&
    (field === "name" || (field === "goal" && selectedProduct.goal !== undefined) ||
      (field === "summary" && selectedProduct.summary !== undefined)) &&
    allows(scopedProjection?.controls, context, "product_edit", selectedProduct.id, selectedProduct.revision, field);
  const canAddOwner = canProductAction("product_owner_add");

  async function submitChange(intent: AdministrationChangeIntent, target: string): Promise<boolean> {
    if (pendingRef.current.has(target)) return false;
    pendingRef.current.add(target);
    setPendingTargets(new Set(pendingRef.current));
    setNotice(null);
    const origin = { actorId, sessionId, workspaceId, originKey: target, intent };
    try {
      const result = await mutation.submit(origin);
      if (result.kind !== "confirmed") {
        const messages = {
          denied: "The change was denied.",
          unavailable: "The change is unavailable. Your draft has been retained.",
          stale: "The Product or selection changed. Refresh and review it before trying again.",
          rejected: "The change was rejected. Review the current selection.",
          uncertain: "The change could not be confirmed. Refresh and review the current records before trying again.",
        };
        setBlockedTargets((current) => new Set(current).add(target));
        setNotice({ target, severity: "warning", message: messages[result.kind] });
        return false;
      }
      if (result.actorId !== actorId || result.sessionId !== sessionId || result.workspaceId !== workspaceId) {
        setBlockedTargets((current) => new Set(current).add(target));
        setNotice({ target, severity: "warning", message: "The change confirmation did not match this session." });
        return false;
      }
      try {
        await mutation.reconcile(origin, result);
        setNotice({ target, severity: "success", message: "Change confirmed." });
      } catch {
        setNotice({ target, severity: "warning", message: "Change confirmed, but the refresh failed. Refresh the records before continuing." });
      }
      return true;
    } catch {
      setBlockedTargets((current) => new Set(current).add(target));
      setNotice({ target, severity: "warning", message: "The change could not be submitted for this session. Review the current context and try again." });
      return false;
    } finally {
      pendingRef.current.delete(target);
      setPendingTargets(new Set(pendingRef.current));
    }
  }

  function openOwner(product: Readonly<{ id: string; revision: number }>): void {
    if (!canAddOwner || selectedProduct?.id !== product.id || selectedProduct.revision !== product.revision ||
        pendingRef.current.has(productTarget(product.id))) return;
    setOwnerInteraction({ actorId, sessionId, workspaceId, productId: product.id,
      generation: ++ownerGeneration.current,
      productRevision: product.revision, selection: null });
  }

  function changeOwner(selection: OwnerSelection | null): void {
    setOwnerInteraction((current) => {
      if (current === null || current.productId !== selectedProductId) return current;
      if (selection !== null && (selection.actorId !== actorId || selection.workspaceId !== workspaceId ||
          selection.productId !== current.productId)) return current;
      return { ...current, selection };
    });
  }

  function saveOwner(values: Readonly<{ accountId: string; revision: number }>): void {
    const interaction = ownerInteraction;
    if (!canAddOwner || interaction === null || selectedProduct === undefined ||
        interaction.actorId !== actorId || interaction.sessionId !== sessionId ||
        interaction.workspaceId !== workspaceId || interaction.productId !== selectedProduct.id ||
        interaction.productRevision !== selectedProduct.revision ||
        interaction.selection?.accountId !== values.accountId || interaction.selection.revision !== values.revision) return;
    void submitChange({ operation: "product_owner_add", productId: interaction.productId,
      revision: interaction.productRevision, accountId: values.accountId, candidateRevision: values.revision }, productTarget(interaction.productId))
      .then((confirmed) => {
        if (confirmed) setOwnerInteraction((current) =>
          current?.generation === interaction.generation ? null : current);
      });
  }

  function saveProduct(event: FormEvent<HTMLFormElement>): void {
    event.preventDefault();
    const draft = productDraft;
    if (draft === null || draft.name.trim() === "") return;
    let intent: AdministrationChangeIntent;
    let target: string;
    if (draft.kind === "create") {
      if (!canCreate) return;
      target = createTarget;
      intent = { operation: "product_create", name: draft.name, goal: draft.goal, summary: draft.summary };
    } else {
      if (!canProductAction("product_edit") || selectedProduct?.id !== draft.productId ||
          selectedProduct.revision !== draft.revision) return;
      target = productTarget(draft.productId);
      const fields: { name?: string; goal?: string; summary?: string } = {};
      if (draft.name !== selectedProduct.name) fields.name = draft.name;
      if (draft.goal !== undefined && draft.goal !== selectedProduct.goal) fields.goal = draft.goal;
      if (draft.summary !== undefined && draft.summary !== selectedProduct.summary) fields.summary = draft.summary;
      if (Object.keys(fields).length === 0 || Object.keys(fields).some((field) => !canEditField(field))) return;
      intent = { operation: "product_edit", productId: draft.productId, revision: draft.revision, fields };
    }
    void submitChange(intent, target).then((confirmed) => {
      if (confirmed) setProductDraft((current) => current === draft ? null : current);
    });
  }

  function archiveProduct(): void {
    if (!canProductAction("product_archive") || selectedProduct === undefined || selectedProduct.archived !== false) return;
    void submitChange({ operation: "product_archive", productId: selectedProduct.id,
      revision: selectedProduct.revision }, productTarget(selectedProduct.id));
  }

  function removeOwner(owner: ProductOwnerSummaryProjection["owners"][number]): void {
    if (!canProductAction("product_owner_remove") || selectedProduct === undefined ||
        owners.isFetching || owners.isError || owners.data?.kind !== "confirmed" ||
        !owners.data.value.owners.some((current) => current.associationId === owner.associationId &&
          current.associationRevision === owner.associationRevision && current.accountId === owner.accountId)) return;
    void submitChange({ operation: "product_owner_remove", productId: selectedProduct.id,
      revision: selectedProduct.revision, accountId: owner.accountId,
      associationId: owner.associationId, associationRevision: owner.associationRevision }, productTarget(selectedProduct.id));
  }

  const draftTarget = productDraft?.kind === "edit" ? productTarget(productDraft.productId) : createTarget;
  const draftAllowed = productDraft?.kind === "create" ? canCreate :
    productDraft?.kind === "edit" && selectedProduct?.id === productDraft.productId &&
      selectedProduct.revision === productDraft.revision && canProductAction("product_edit") &&
      (productDraft.name === selectedProduct.name || canEditField("name")) &&
      (productDraft.goal === undefined || productDraft.goal === selectedProduct.goal || canEditField("goal")) &&
      (productDraft.summary === undefined || productDraft.summary === selectedProduct.summary || canEditField("summary"));
  const draftChanged = productDraft?.kind === "create" || (productDraft?.kind === "edit" &&
    selectedProduct !== undefined && (productDraft.name !== selectedProduct.name ||
      (productDraft.goal !== undefined && productDraft.goal !== selectedProduct.goal) ||
      (productDraft.summary !== undefined && productDraft.summary !== selectedProduct.summary)));

  async function refreshProductRecords(productId?: string): Promise<void> {
    const keys: readonly (readonly unknown[])[] = productId !== undefined && productId === selectedProductId
      ? [directoryKey, [...scopedPrefix, productId], [...ownerPrefix, productId]] : [directoryKey];
    await Promise.all(keys.map((key) => invalidateAdministrationAccountChoices(queryClient, key)));
    if (productId !== undefined && productId === selectedProductId) {
      await invalidateAdministrationAccountChoices(queryClient,
        ["product-owner-candidates", actorId, sessionId, workspaceId, productId]);
    }
    if (keys.every((key) => {
      const state = queryClient.getQueryState(key);
      // A concurrent live cue can start another refresh before this check.
      // The individual controls independently remain disabled while fetching
      // or after a failed read, so a successful recovery may release the lock.
      return state?.status === "success";
    })) {
      const target = productId === undefined ? createTarget : productTarget(productId);
      setBlockedTargets((current) => {
        const next = new Set(current);
        next.delete(target);
        return next;
      });
    }
  }

  return (
    <Box component="section" aria-label="Product administration">
      <Stack spacing={2}>
        <Typography variant="h5">Products</Typography>

        {directory.isPending && directory.data === undefined && (
          <Typography role="status">Loading Products…</Typography>
        )}

        {directoryData?.kind === "denied" && (
          <Alert severity="warning">Access to the Product directory was denied.</Alert>
        )}

        {directory.isError && (
          <Alert
            severity="warning"
            action={
              <Button
                color="inherit"
                size="small"
                disabled={directory.isFetching}
                onClick={() => {
                  void directory.refetch({ cancelRefetch: false });
                }}
              >
                Retry
              </Button>
            }
          >
            {directory.error.message}
            {directoryData?.kind === "confirmed"
              ? " Previously loaded Products are stale."
              : ""}
          </Alert>
        )}

        {directoryData?.kind === "confirmed" && (
          <>
            {directoryData.products.length === 0 && !directory.isError && (
              <Typography>No Products were returned.</Typography>
            )}

            <FormControl
              fullWidth
              disabled={directory.isFetching || directory.isError}
            >
              <InputLabel id={labelId}>Product</InputLabel>
              <Select<string>
                labelId={labelId}
                label="Product"
                value={selectedProduct?.id ?? ""}
                onChange={product}
              >
                <MenuItem value="">
                  <em>Select a Product</em>
                </MenuItem>
                {directoryData.products.map((item) => (
                  <MenuItem key={item.id} value={item.id}>
                    {item.name}
                  </MenuItem>
                ))}
              </Select>
            </FormControl>

            {directory.isFetching && (
              <Typography role="status">Refreshing Products…</Typography>
            )}
          </>
        )}

        {canCreate && (
          <Button
            onClick={() => setProductDraft({ kind: "create", name: "", goal: "", summary: "" })}
            disabled={pendingTargets.has(createTarget)}
          >
            Create Product
          </Button>
        )}

        {notice?.target === createTarget && (
          <Alert severity={notice.severity} action={notice.severity === "warning" ?
            <Button color="inherit" size="small" onClick={() => { void refreshProductRecords(); }}>Refresh</Button> : undefined}>
            {notice.message}
          </Alert>
        )}

        {productDraft !== null && (
          <Box component="form" onSubmit={saveProduct} aria-label={productDraft.kind === "create" ? "Create Product" : "Edit Product"}>
            <Stack spacing={1}>
              <Typography variant="h6">{productDraft.kind === "create" ? "Create Product" : "Edit Product"}</Typography>
              <TextField label="Name" required value={productDraft.name}
                disabled={pendingTargets.has(draftTarget) || (productDraft.kind === "edit" && !canEditField("name"))}
                onChange={(event) => setProductDraft((current) => current === null ? null : { ...current, name: event.target.value })} />
              {productDraft.goal !== undefined && (
                <TextField label="Goal" value={productDraft.goal} disabled={pendingTargets.has(draftTarget) || (productDraft.kind === "edit" && !canEditField("goal"))}
                  onChange={(event) => setProductDraft((current) => current === null ? null : { ...current, goal: event.target.value })} />
              )}
              {productDraft.summary !== undefined && (
                <TextField label="Summary" value={productDraft.summary} disabled={pendingTargets.has(draftTarget) || (productDraft.kind === "edit" && !canEditField("summary"))}
                  onChange={(event) => setProductDraft((current) => current === null ? null : { ...current, summary: event.target.value })} />
              )}
              {!draftAllowed && <Alert severity="warning">The Product or its management decision is no longer current. Refresh and review the draft.</Alert>}
              <Stack direction="row" spacing={1}>
                <Button type="submit" variant="contained" disabled={!draftAllowed || !draftChanged || !productDraft.name.trim() || pendingTargets.has(draftTarget)}>Save</Button>
                <Button type="button" onClick={() => setProductDraft(null)}>Cancel</Button>
                {pendingTargets.has(draftTarget) && <Typography role="status">Saving…</Typography>}
              </Stack>
            </Stack>
          </Box>
        )}

        {selectedProduct !== undefined && (
          <Box component="section" aria-label="Selected Product">
            <Stack spacing={1}>
              <Typography variant="h6">{selectedProduct.name}</Typography>
              {selectedProduct.archived !== undefined && <Typography>{selectedProduct.archived ? "Archived" : "Active"}</Typography>}

              {scopedChoices.isPending && scopedChoices.data === undefined && (
                <Typography role="status">Loading Product choices…</Typography>
              )}

              {scopedData?.kind === "denied" && (
                <Alert severity="warning">
                  Access to the selected Product choices was denied.
                </Alert>
              )}

              {scopedChoices.isError && (
                <Alert
                  severity="warning"
                  action={
                    <Button
                      color="inherit"
                      size="small"
                      disabled={scopedChoices.isFetching}
                      onClick={() => {
                        void scopedChoices.refetch({ cancelRefetch: false });
                      }}
                    >
                      Retry
                    </Button>
                  }
                >
                  {scopedChoices.error.message}
                  {scopedProjection !== undefined
                    ? " Previously loaded choices are stale."
                    : ""}
                </Alert>
              )}

              {scopedChoices.isFetching && scopedProjection !== undefined && (
                <Typography role="status">Refreshing Product choices…</Typography>
              )}

              {notice?.target === productTarget(selectedProduct.id) && (
                <Alert severity={notice.severity} action={notice.severity === "warning" ?
                  <Button color="inherit" size="small" onClick={() => { void refreshProductRecords(selectedProduct.id); }}>Refresh</Button> : undefined}>
                  {notice.message}
                </Alert>
              )}

              <Stack direction="row" spacing={1}>
                {canProductAction("product_edit") && ["name", "goal", "summary"].some(canEditField) && (
                  <Button disabled={pendingTargets.has(productTarget(selectedProduct.id))} onClick={() =>
                    setProductDraft({ kind: "edit", productId: selectedProduct.id, revision: selectedProduct.revision,
                      name: selectedProduct.name, goal: selectedProduct.goal, summary: selectedProduct.summary })}>
                    Edit Product
                  </Button>
                )}
                {canProductAction("product_archive") && selectedProduct.archived === false && (
                  <Button disabled={pendingTargets.has(productTarget(selectedProduct.id))} onClick={archiveProduct}>
                    Archive Product
                  </Button>
                )}
              </Stack>

              {(canAddOwner || ownerInteraction?.productId === selectedProduct.id) && (
                <ProductOwnerSelector
                  context={context}
                  product={selectedProduct}
                  interaction={ownerInteraction}
                  onOpen={openOwner}
                  onChange={changeOwner}
                  onCancel={() => setOwnerInteraction(null)}
                  onSave={saveOwner}
                  authorized={canAddOwner}
                  pending={pendingTargets.has(productTarget(selectedProduct.id))}
                />
              )}

              {associations !== undefined && (
                <Box>
                  <Typography variant="subtitle1">
                    Directory ownership associations
                  </Typography>
                  {associations.length === 0 ? (
                    <Typography>No ownership associations were returned.</Typography>
                  ) : (
                    <List dense>
                      {associations.map((association) => {
                        const account = scopedProjection?.accounts?.find(
                          (item) => item.accountId === association.accountId,
                        );
                        return (
                          <ListItem key={association.id}>
                            <Typography>
                              {association.accountId}
                              {account !== undefined && <> — {account.name}</>}
                            </Typography>
                          </ListItem>
                        );
                      })}
                    </List>
                  )}
                </Box>
              )}

              {owners.isPending && (
                <Typography role="status">Loading Product owners…</Typography>
              )}

              {owners.isError && (
                <Alert
                  severity="warning"
                  action={
                    <Button
                      color="inherit"
                      size="small"
                      disabled={owners.isFetching}
                      onClick={() => {
                        void owners.refetch({ cancelRefetch: false });
                      }}
                    >
                      Retry
                    </Button>
                  }
                >
                  {owners.error.message}
                  {owners.data?.kind === "confirmed" ? " Previously loaded owners are stale." : ""}
                </Alert>
              )}

              {owners.data?.kind === "denied" && (
                <Alert severity="warning">Access to Product owners was denied.</Alert>
              )}

              {owners.data?.kind === "confirmed" && (
                <Box>
                  <Typography variant="subtitle1">Product owners</Typography>
                  {owners.data.value.owners.length === 0 ? (
                    <Typography>No Product owners were returned.</Typography>
                  ) : (
                    <List dense>
                      {owners.data.value.owners.map((owner) => (
                        <ListItem key={owner.associationId}>
                          <Typography>{owner.name}</Typography>
                          {canProductAction("product_owner_remove") && !owners.isFetching && !owners.isError && (
                            <Button disabled={pendingTargets.has(productTarget(selectedProduct.id))} onClick={() => removeOwner(owner)}>
                              Remove owner
                            </Button>
                          )}
                        </ListItem>
                      ))}
                    </List>
                  )}
                </Box>
              )}
            </Stack>
          </Box>
        )}

      </Stack>
    </Box>
  );
}

export function AdministrationProductsView({ context }: Props): ReactElement {
  const contextKey = JSON.stringify([
    context.actorId,
    context.sessionId,
    context.workspaceId,
  ]);
  return <ProductsScreen key={contextKey} context={context} />;
}

/*  */
