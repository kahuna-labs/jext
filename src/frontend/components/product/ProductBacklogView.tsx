import { productOrganizationActions } from "../../api/productContracts";
import * as React from "react";
import { productHorizonTone, workCardActionSx, workCardMetaSx, workCardTitleSx } from "../viewStyling";
import { Controller, useForm } from "react-hook-form";
import { proposalGuardStatus, useProposalLedger, useProposalMutation, useCollaborationMutation } from "../../coordinators/SessionBootstrapCoordinator";
import {
  Alert,
  Box,
  Breadcrumbs,
  Button,
  ButtonBase,
  Card,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  Menu,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from "@mui/material";
import type { MenuProps, SelectChangeEvent } from "@mui/material";
import { DndContext, DragOverlay, KeyboardSensor, PointerSensor, closestCorners, pointerWithin,
  useDraggable, useDroppable, useSensor, useSensors } from "@dnd-kit/core";
import type { CollisionDetection, DragEndEvent, DragStartEvent } from "@dnd-kit/core";
import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData } from "@tanstack/react-query";

import {
  ProductBacklogInterface,
  type ClientResult,
  type PersonaResult,
} from "../../api/ProductBacklogInterface";
import type { ProductHierarchyTransportPage, WorkItemTransportProjection } from "../../api/workSchemas";
import { DeliveryScopeInterface } from "../../api/DeliveryScopeInterface";
import { CollaborationInterface } from "../../api/CollaborationInterface";
import { PlanProposalInterface } from "../../api/PlanProposalInterface";
import type { ProposalAffectedStory, ProposalExpectedRevision } from "../../api/recoverableCommandContracts";
import type { ProposalDraft } from "../../mutations/ProposalMutation";
import type { ProductHorizonBrowserCategory } from "../../models/browserCategories";
import type {
  AcceptedWorkspaceDeliveryContextBrowserProjection,
  CanonicalWorkItemBrowserProjection,
} from "../../models/browserProjections";
import { UseWorkspaceUiStore } from "../../state/useWorkspaceUiStore";
import { ProductMoveMutation } from "../../mutations/ProductMoveMutation";
import { productQueryKeys } from "../../queries/QueryClient";
import { SharedObjectPopup, type ProductCreateTarget } from "../work/SharedObjectPopup";

type ProductChoice = Readonly<{
  id: string;
  name?: string;
  goal?: string;
  summary?: string;
}>;

type ProductChoices = Readonly<{
  actorId: string;
  sessionId: string;
  workspaceId: string;
  products: readonly ProductChoice[];
}>;

type ProductBacklogViewProps = Readonly<{
  productChoices?: ProductChoices;
  initialProductId?: string;
  /** Identifiers supplied by the Product authorization contract, never inferred from a readable object. */
  actionIds?: ProductActionIdentifiers;
}>;

type ProductActionIdentifiers = Readonly<{
  handoff: Readonly<Partial<Record<"epic" | "story" | "task", string>>>;
  removeProposal: string;
}>;

type Subview = "overview" | "prioritization" | "storyboard" | "personas";

type MenuState =
  | Readonly<{ kind: "initiatives"; anchor: HTMLElement }>
  | Readonly<{ kind: "storyboard"; anchor: HTMLElement }>
  | Readonly<{
      kind: "object";
      anchor: HTMLElement;
      object: CanonicalWorkItemBrowserProjection;
    }>;

type Persona = PersonaResult["personas"][number];
type PersonaForm = { name: string; description: string; attributes: string };
type PersonaDraft = Readonly<{ kind: "create" | "edit"; productId: string; personaId: string | null;
  revision: number | null; initial: Partial<PersonaForm> }>;
const personaFields = ["name", "description", "attributes"] as const;
function validPersonaJson(value: unknown): boolean {
  if (value === null || typeof value === "string" || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (Array.isArray(value)) return value.every(validPersonaJson);
  return typeof value === "object" && value !== null && Object.values(value).every(validPersonaJson);
}
type ProductWorkItem = CanonicalWorkItemBrowserProjection &
  Pick<WorkItemTransportProjection, "proposal" | "admissions">;

const horizons: readonly ProductHorizonBrowserCategory[] = [
  "now",
  "next",
  "later",
  "done",
];

const horizonLabels: Record<ProductHorizonBrowserCategory, string> = {
  now: "Now",
  next: "Next",
  later: "Later",
  done: "Done",
};

class ProductReadError extends Error {
  constructor(
    readonly status: Exclude<ClientResult<never>["status"], "confirmed">,
    readonly detail?: unknown,
  ) {
    super(`Product read ${status}`);
  }
}

function confirmed<T>(result: ClientResult<T>): T {
  if (result.status !== "confirmed") {
    throw new ProductReadError(result.status, result.error);
  }
  return result.data;
}

function readErrorText(error: unknown): string {
  if (error instanceof ProductReadError) {
    switch (error.status) {
      case "rejected":
        return error.detail === 401 || error.detail === 403 ? "Access was denied." : "The request was rejected.";
      case "unavailable":
        return "The requested information is unavailable.";
      case "uncertain":
        return "The request outcome is uncertain.";
      case "failed":
        return "The request failed.";
    }
  }
  return "The request failed.";
}

function sameIdentity(
  current: AcceptedWorkspaceDeliveryContextBrowserProjection | null,
  origin: AcceptedWorkspaceDeliveryContextBrowserProjection,
): boolean {
  return (
    current !== null &&
    current.actorId === origin.actorId &&
    current.sessionId === origin.sessionId &&
    current.workspaceId === origin.workspaceId
  );
}

function itemLabel(item: Pick<WorkItemTransportProjection, "id" | "title" | "workKey">): string {
  if (item.title !== undefined) return item.title;
  if (item.workKey !== undefined) return item.workKey;
  return item.id;
}

function itemKey(item: Pick<WorkItemTransportProjection, "objectType" | "id">): string {
  return JSON.stringify([item.objectType, item.id]);
}

function WorkCard({
  item,
  selected,
  proposalStatus,
  onCard,
  onMenu,
  draggable,
  beforeTarget,
}: {
  item: ProductWorkItem;
  selected: boolean;
  proposalStatus: "pending" | "uncertain" | null;
  draggable: boolean;
  beforeTarget: boolean;
  onCard(
    event: React.MouseEvent<HTMLElement>,
    object: CanonicalWorkItemBrowserProjection,
  ): void;
  onMenu(
    event: React.MouseEvent<HTMLElement>,
    object: CanonicalWorkItemBrowserProjection,
  ): void;
}): React.ReactElement {
  const drag = useDraggable({ id: `drag:${itemKey(item)}`, disabled: !draggable });
  const drop = useDroppable({ id: `before:${itemKey(item)}`, disabled: !beforeTarget,
    data: { kind: "before", objectType: item.objectType, parentId: item.parentId,
      horizon: item.horizon, beforeObjectId: item.id } });
  return (
    <Box ref={drop.setNodeRef} sx={{ borderTop: "3px solid", borderColor: drop.isOver ? "primary.main" : "transparent", minWidth: 0 }}>
    <Card
      ref={drag.setNodeRef}
      variant="outlined"
      sx={{
        bgcolor: item.horizon === undefined ? "background.paper" : productHorizonTone[item.horizon].surface,
        borderColor: selected ? "primary.main" : item.horizon === undefined ? "divider" : productHorizonTone[item.horizon].edge,
        borderWidth: selected ? 2 : 1,
        borderRadius: "5px",
        minWidth: 0,
        opacity: drag.isDragging ? 0.55 : 1,
        "& .MuiTypography-caption": workCardMetaSx,
      }}
    >
      <Stack direction="row" alignItems="stretch">
        <ButtonBase
          {...(draggable ? { ...drag.listeners, ...drag.attributes } : {})}
          onClick={(event) => onCard(event, item)}
          aria-pressed={selected} title={itemLabel(item)}
          sx={{ flex: 1, minWidth: 0, textAlign: "left", alignItems: "stretch" }}
        >
          <Box sx={{ p: 1, minWidth: 0, width: "100%" }}>
            {item.workKey !== undefined && (
              <Typography variant="caption" display="block" color="text.secondary">
                {item.workKey}
              </Typography>
            )}
            <Typography variant="body2" sx={workCardTitleSx}>{itemLabel(item)}</Typography>
            {item.objectType === "story" && item.proposal != null && (
              <Typography variant="caption" display="block">Proposed</Typography>
            )}
            {proposalStatus !== null && (
              <Typography variant="caption" display="block">
                {proposalStatus === "pending" ? "Proposal pending" : "Proposal outcome uncertain"}
              </Typography>
            )}
            {item.objectType === "story" && item.admissions !== undefined && item.admissions.length > 0 && (
              <Typography variant="caption" display="block">Admitted</Typography>
            )}
            {item.horizon !== undefined && (
              <Typography variant="caption" display="block">
                {horizonLabels[item.horizon]}
              </Typography>
            )}
            {item.completed !== undefined && (
              <Typography variant="caption" display="block">
                {item.completed ? "Completed" : "Not completed"}
              </Typography>
            )}
            {item.provisionalStoryPoints !== undefined && (
              <Typography variant="caption" display="block">
                Provisional Story points:{" "}
                {item.provisionalStoryPoints === null
                  ? "Unestimated"
                  : item.provisionalStoryPoints}
              </Typography>
            )}
            {item.derivedTaskPoints !== undefined && (
              <Typography variant="caption" display="block">
                Task-derived points:{" "}
                {item.derivedTaskPoints.points === null
                  ? "Unavailable"
                  : item.derivedTaskPoints.points}
                {" · "}
                {item.derivedTaskPoints.unestimatedTaskCount} unestimated
                {" · "}
                {item.derivedTaskPoints.complete ? "complete" : "incomplete"}
              </Typography>
            )}
          </Box>
        </ButtonBase>
        <Button
          size="small"
          aria-label={`Actions for ${itemLabel(item)}`}
          title="Work item actions"
          onPointerDown={(event) => event.stopPropagation()}
          onClick={(event) => onMenu(event, item)}
          sx={{ ...workCardActionSx, alignSelf: "flex-start" }}
        >
          ⋮
        </Button>
      </Stack>
    </Card>
    </Box>
  );
}

function StoryTaskBranch({ story, productId, context, productApi, assertOrigin, onInspect }: {
  story: ProductWorkItem;
  productId: string;
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
  productApi: ProductBacklogInterface;
  assertOrigin: (productId: string, signal: AbortSignal) => void;
  onInspect: (item: CanonicalWorkItemBrowserProjection) => void;
}): React.ReactElement {
  const [expanded, setExpanded] = React.useState(false);
  const branch = useInfiniteQuery({
    queryKey: productQueryKeys.branch(context, productId,
      { branchType: "story", branchId: story.id, filters: {}, pageSize: 10 }),
    enabled: expanded,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }): Promise<ProductHierarchyTransportPage> => {
      assertOrigin(productId, signal);
      const result = await productApi.readHierarchy({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId, branchType: "story", branchId: story.id, pageSize: 10,
        ...(pageParam === null ? {} : { continuation: pageParam }) });
      assertOrigin(productId, signal);
      return confirmed(result);
    },
    getNextPageParam: (page) => page.continuation ?? undefined,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const tasks = branch.data?.pages.flatMap((page) => page.items)
    .filter((item) => item.objectType === "task" && item.parentId === story.id) ?? [];
  return <Box sx={{ pl: 1 }}>
    <Button size="small" aria-expanded={expanded}
      onClick={() => setExpanded((value) => !value)}>
      {expanded ? "Hide" : "Show"} Tasks for {itemLabel(story)}
    </Button>
    {expanded && <Stack spacing={0.5}>
      {branch.isPending && <Typography variant="caption">Loading Tasks…</Typography>}
      {branch.isError && <Alert severity="warning" action={<Button color="inherit" disabled={branch.isFetching}
        onClick={() => { if (branch.isFetchNextPageError) void branch.fetchNextPage(); else void branch.refetch(); }}>Retry</Button>}>
        {readErrorText(branch.error)}{branch.data !== undefined && " Previously loaded Tasks may be stale."}
      </Alert>}
      {branch.data !== undefined && tasks.length === 0 && <Typography variant="caption">
        {branch.hasNextPage ? "No Tasks in the loaded items; more work is available." : "No Tasks in this Story."}
      </Typography>}
      {tasks.map((task) => <Button key={itemKey(task)} variant="outlined" size="small"
        sx={{ justifyContent: "flex-start", textAlign: "left" }} onClick={() => onInspect({ ...task,
          actorId: context.actorId, workspaceId: context.workspaceId })}>
        <Box><Typography variant="body2">{itemLabel(task)}</Typography>
          {task.workflowStatus !== undefined && <Typography variant="caption" display="block">{task.workflowStatus.replace("_", " ")}
            {task.completionPercentage !== undefined && ` · ${task.completionPercentage}%`}</Typography>}
          {task.taskPoints !== undefined && <Typography variant="caption" display="block">Task points: {task.taskPoints ?? "Unestimated"}</Typography>}
        </Box>
      </Button>)}
      {branch.hasNextPage && <Button size="small" disabled={branch.isFetching} onClick={() => void branch.fetchNextPage()}>
        {branch.isFetchingNextPage ? "Loading…" : `Load more Tasks for ${itemLabel(story)}`}
      </Button>}
    </Stack>}
  </Box>;
}

type PlacementTarget = Readonly<{ kind: "cell" | "before"; objectType: "epic" | "story";
  parentId: string; horizon: ProductHorizonBrowserCategory; beforeObjectId: string | null }>;

function PlacementCell({ objectType, parentId, horizon, enabled, children }: {
  objectType: "epic" | "story"; parentId: string; horizon: ProductHorizonBrowserCategory; enabled: boolean; children: React.ReactNode;
}): React.ReactElement {
  const drop = useDroppable({ id: `cell:${JSON.stringify([objectType, parentId, horizon])}`,
    disabled: !enabled, data: { kind: "cell", objectType, parentId, horizon, beforeObjectId: null } });
  return <Box ref={drop.setNodeRef} sx={{ minHeight: 44, outline: drop.isOver ? "2px solid" : "none", outlineColor: "primary.main" }}>{children}</Box>;
}

const placementCollision: CollisionDetection = (args) => {
  const candidates = pointerWithin(args);
  const hits = args.pointerCoordinates === null ? closestCorners(args) : candidates;
  const before = hits.filter((hit) => String(hit.id).startsWith("before:"));
  return before.length > 0 ? before : hits;
};

export function ProductBacklogView({
  productChoices,
  initialProductId,
  actionIds,
}: ProductBacklogViewProps): React.ReactElement {
  const context = UseWorkspaceUiStore((state) => state.acceptedContext);
  const [retainedProductId, setRetainedProductId] = React.useState<string | null>(initialProductId ?? null);

  if (context === null) {
    return <Alert severity="info">A confirmed workspace is required.</Alert>;
  }

  if (
    productChoices === undefined ||
    productChoices.actorId !== context.actorId ||
    productChoices.sessionId !== context.sessionId ||
    productChoices.workspaceId !== context.workspaceId
  ) {
    return <Alert severity="warning">Product choices are unavailable.</Alert>;
  }

  return (
    <ProductBacklogContent
      key={JSON.stringify([context.actorId, context.sessionId, context.workspaceId])}
      context={context}
      choices={productChoices.products}
      initialProductId={retainedProductId ?? undefined}
      onProductSelection={setRetainedProductId}
      actionIds={actionIds}
    />
  );
}

function ProductBacklogContent({
  context,
  choices,
  initialProductId,
  onProductSelection,
  actionIds,
}: {
  context: AcceptedWorkspaceDeliveryContextBrowserProjection;
  choices: readonly ProductChoice[];
  initialProductId?: string;
  onProductSelection: (productId: string) => void;
  actionIds?: ProductActionIdentifiers;
}): React.ReactElement {
  const proposalLedger = useProposalLedger();
  const proposalMutation = useProposalMutation();
  const collaborationMutation = useCollaborationMutation();
  const queryClient = useQueryClient();
  const productApi = React.useMemo(() => new ProductBacklogInterface(), []);
  const planApi = React.useMemo(() => new PlanProposalInterface(), []);
  const deliveryApi = React.useMemo(() => new DeliveryScopeInterface(), []);
  const collaborationApi = React.useMemo(() => new CollaborationInterface(), []);
  const popupRef = React.useRef<React.ElementRef<typeof SharedObjectPopup>>(null);
  const popupOpen = React.useRef(false);
  const choicesRef = React.useRef(choices);
  choicesRef.current = choices;

  const initialProduct = choices.some((choice) => choice.id === initialProductId)
    ? initialProductId ?? null : null;
  const [productId, setProductId] = React.useState<string | null>(initialProduct);
  const productIdRef = React.useRef<string | null>(initialProduct);
  const [subview, setSubview] = React.useState<Subview>("overview");
  const [initiativeId, setInitiativeId] = React.useState<string | null>(null);
  const [search, setSearch] = React.useState("");
  const [priorityDone, setPriorityDone] = React.useState(false);
  const [storyboardDone, setStoryboardDone] = React.useState(false);
  const [selected, setSelected] = React.useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [menu, setMenu] = React.useState<MenuState | null>(null);
  const [personaId, setPersonaId] = React.useState<string | null>(null);
  const [personaFilter, setPersonaFilter] = React.useState("");
  const personaForm = useForm<PersonaForm>({ defaultValues: { name: "", description: "", attributes: "{}" } });
  const [personaDraft, setPersonaDraft] = React.useState<PersonaDraft | null>(null);
  const personaDraftRef = React.useRef<PersonaDraft | null>(null);
  const [personaPending, setPersonaPending] = React.useState(false);
  const personaPendingRef = React.useRef(false);
  const [personaUncertain, setPersonaUncertain] = React.useState(false);
  const personaUncertainRef = React.useRef(false);
  const [personaFeedback, setPersonaFeedback] = React.useState<string | null>(null);
  const [personaDiscard, setPersonaDiscard] = React.useState(false);
  const personaAfterDiscard = React.useRef<(() => void) | null>(null);
  const [proposalFeedback, setProposalFeedback] = React.useState<string | null>(null);
  const preparingProposals = React.useRef(new Set<string>());
  const [handoffSource, setHandoffSource] = React.useState<ProductWorkItem | null>(null);
  const [handoffProjectId, setHandoffProjectId] = React.useState("");
  const [handoffSprintId, setHandoffSprintId] = React.useState("");
  const [handoffRecipientId, setHandoffRecipientId] = React.useState("");
  const [handoffReason, setHandoffReason] = React.useState("");
  const [handoffSubmitting, setHandoffSubmitting] = React.useState(false);
  const handoffSubmittingRef = React.useRef(false);
  const taskHandoffSelection = React.useRef({ source: handoffSource, projectId: handoffProjectId,
    sprintId: handoffSprintId, recipientId: handoffRecipientId, reason: handoffReason });
  taskHandoffSelection.current = { source: handoffSource, projectId: handoffProjectId,
    sprintId: handoffSprintId, recipientId: handoffRecipientId, reason: handoffReason };
  const [organizationFeedback, setOrganizationFeedback] = React.useState<string | null>(null);
  const [dragIds, setDragIds] = React.useState<readonly string[]>([]);
  const [moveDraft, setMoveDraft] = React.useState<Readonly<{
    objectType: "epic" | "story"; objectId: string; parentId: string; horizon: ProductHorizonBrowserCategory;
  }> | null>(null);
  const sensors = useSensors(useSensor(PointerSensor, { activationConstraint: { distance: 5 } }), useSensor(KeyboardSensor));
  const handoffDefaultApplied = React.useRef(false);

  const product =
    productId === null ? undefined : choices.find((choice) => choice.id === productId);
  const activeProductId = product === undefined ? null : product.id;
  const organization = React.useMemo(
    () => new ProductMoveMutation(productApi, queryClient),
    [productApi, queryClient, context.actorId, context.sessionId, context.workspaceId, activeProductId],
  );
  const organizationState = React.useSyncExternalStore(
    organization.subscribe, organization.getSnapshot, organization.getSnapshot,
  );
  const lastBoundHierarchy = React.useRef<Readonly<{
    organization: ProductMoveMutation; pages: readonly ProductHierarchyTransportPage[];
  }> | null>(null);

  const assertOrigin = React.useCallback(
    (originProductId: string, signal: AbortSignal): void => {
      if (
        signal.aborted ||
        productIdRef.current !== originProductId ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)
      ) {
        throw new DOMException("The Product request is obsolete", "AbortError");
      }
    },
    [context],
  );

  const hierarchy = useInfiniteQuery({
    queryKey: productQueryKeys.hierarchy(context, activeProductId),
    enabled: activeProductId !== null,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }): Promise<ProductHierarchyTransportPage> => {
      if (activeProductId === null) {
        throw new Error("A Product selection is required");
      }
      const originProductId = activeProductId;
      assertOrigin(originProductId, signal);
      const result = await productApi.readHierarchy({
        actorId: context.actorId,
        workspaceId: context.workspaceId,
        productId: originProductId,
        ...(pageParam === null ? {} : { continuation: pageParam }),
      });
      assertOrigin(originProductId, signal);
      return confirmed(result);
    },
    getNextPageParam: (lastPage) =>
      lastPage.continuation === null ? undefined : lastPage.continuation,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const storyboardHierarchy = useInfiniteQuery({
    queryKey: productQueryKeys.branch(context, activeProductId ?? "", {
      branchType: "initiative", branchId: initiativeId, filters: {}, pageSize: 50,
    }),
    enabled: activeProductId !== null && subview === "storyboard" && initiativeId !== null,
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam, signal }): Promise<ProductHierarchyTransportPage> => {
      if (activeProductId === null || initiativeId === null) throw new Error("An Initiative is required");
      assertOrigin(activeProductId, signal);
      const result = await productApi.readHierarchy({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId: activeProductId, branchType: "initiative", branchId: initiativeId,
        ...(pageParam === null ? {} : { continuation: pageParam }) });
      assertOrigin(activeProductId, signal);
      return confirmed(result);
    },
    getNextPageParam: (page) => page.continuation ?? undefined,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const personaProduct = hierarchy.data?.pages[0]?.product;
  const personaReadAllowed = activeProductId !== null && hierarchy.isSuccess && !hierarchy.isFetching && !hierarchy.isError &&
    personaProduct?.revision !== undefined && personaProduct.controls?.some(control =>
      control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
      control.resourceId === activeProductId && control.resourceRevision === personaProduct.revision &&
      control.action === "persona_read" && control.field === null && control.relationship === null && control.decision === "allowed") === true;
  const personaList = useQuery({
    queryKey: [
      "product-backlog",
      "personas",
      context.actorId,
      context.sessionId,
      context.workspaceId,
      activeProductId,
    ],
    enabled: personaReadAllowed && (subview === "personas" || subview === "storyboard"),
    queryFn: async ({ signal }): Promise<PersonaResult> => {
      if (activeProductId === null) {
        throw new Error("A Product selection is required");
      }
      const originProductId = activeProductId;
      assertOrigin(originProductId, signal);
      const result = await productApi.persona({
        actorId: context.actorId,
        workspaceId: context.workspaceId,
        productId: originProductId,
        action: "list",
      });
      assertOrigin(originProductId, signal);
      return confirmed(result);
    },
    retry: false,
    refetchOnWindowFocus: false,
  });

  const personaDetail = useQuery({
    queryKey: [
      "product-backlog",
      "persona",
      context.actorId,
      context.sessionId,
      context.workspaceId,
      activeProductId,
      personaId,
    ],
    enabled: personaReadAllowed && subview === "personas" && personaId !== null,
    queryFn: async ({ signal }): Promise<Persona> => {
      if (activeProductId === null || personaId === null) {
        throw new Error("A Product and Persona selection are required");
      }
      const originProductId = activeProductId;
      const originPersonaId = personaId;
      assertOrigin(originProductId, signal);
      const result = await productApi.persona({
        actorId: context.actorId,
        workspaceId: context.workspaceId,
        productId: originProductId,
        action: "read",
        personaId: originPersonaId,
      });
      assertOrigin(originProductId, signal);
      const data = confirmed(result);
      const matching = data.personas.filter((item) => item.id === originPersonaId);
      if (matching.length !== 1) {
        throw new Error("Persona result does not match the requested identity");
      }
      const persona = matching[0];
      if (persona === undefined) {
        throw new Error("The requested Persona is missing");
      }
      return persona;
    },
    retry: false,
    refetchOnWindowFocus: false,
  });

  const handoffProjects = useQuery({
    queryKey: ["product-handoff-projects", context.actorId, context.sessionId, context.workspaceId,
      activeProductId, handoffSource?.objectType, handoffSource?.id, handoffSource?.revision],
    enabled: activeProductId !== null && handoffSource !== null,
    retry: false,
    queryFn: async ({ signal }) => {
      if (activeProductId === null || handoffSource === null || handoffSource.objectType === "initiative") {
        throw new Error("A handoff source is required");
      }
      const productId = activeProductId;
      assertOrigin(productId, signal);
      const result = await planApi.readHandoffProjects({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId, sourceType: handoffSource.objectType, sourceId: handoffSource.id });
      assertOrigin(productId, signal);
      return confirmed(result);
    },
  });

  const handoffSprints = useInfiniteQuery({
    queryKey: ["product-handoff-sprints", context.actorId, context.sessionId, context.workspaceId,
      activeProductId, handoffSource?.objectType, handoffSource?.id, handoffSource?.revision, handoffProjectId],
    enabled: activeProductId !== null && handoffSource !== null && handoffProjectId !== "",
    initialPageParam: null as string | null,
    retry: false,
    queryFn: async ({ pageParam, signal }) => {
      if (activeProductId === null || handoffSource === null || handoffSource.objectType === "initiative" || !handoffProjectId) {
        throw new Error("A handoff destination is required");
      }
      const productId = activeProductId;
      assertOrigin(productId, signal);
      const result = confirmed(await planApi.readHandoffSprints({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId, sourceType: handoffSource.objectType, sourceId: handoffSource.id,
        projectId: handoffProjectId, kind: "sprints", ...(pageParam === null ? {} : { continuation: pageParam }) }));
      assertOrigin(productId, signal);
      if (result.kind !== "sprints" || result.sourceRevision !== handoffSource.revision) {
        throw new Error("The handoff source changed");
      }
      return result;
    },
    getNextPageParam: (lastPage) => lastPage.continuation ?? undefined,
  });

  const acceptedPages = hierarchy.data?.pages;
  React.useEffect(() => {
    if (activeProductId === null || acceptedPages === undefined || acceptedPages.length === 0 ||
        hierarchy.isFetching || hierarchy.isError ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)) return;
    const snapshot = organization.getSnapshot();
    if (snapshot.ledger?.editingPausedForStaleView || snapshot.lanePending ||
        (snapshot.ledger?.pendingMoves.length ?? 0) > 0) return;
    if (lastBoundHierarchy.current?.organization === organization && lastBoundHierarchy.current.pages === acceptedPages) return;
    organization.bindHierarchy({ actorId: context.actorId, workspaceId: context.workspaceId,
      productId: activeProductId }, acceptedPages);
    lastBoundHierarchy.current = { organization, pages: acceptedPages };
  }, [organization, activeProductId, acceptedPages, hierarchy.isFetching, hierarchy.isError,
    context.actorId, context.workspaceId, context.sessionId, organizationState.lanePending,
    organizationState.ledger?.pendingMoves.length, organizationState.ledger?.editingPausedForStaleView]);

  const pages = organizationState.scope?.productId === activeProductId
    ? organizationState.pages : acceptedPages;
  const productDetails = pages?.[0]?.product;
  const rootItems = React.useMemo<readonly ProductWorkItem[]>(
    () =>
      pages === undefined
        ? []
        : pages.flatMap((page) =>
            page.items.map((item) => {
              const cell = organizationState.loadedCells.find((entry) =>
                entry.objectType === item.objectType && entry.objectIds.includes(item.id));
              return {
              ...item,
              ...(cell === undefined ? {} : { parentId: cell.parentId, horizon: cell.horizon }),
              actorId: context.actorId,
              workspaceId: context.workspaceId,
              };
            }),
          ),
    [context.actorId, context.workspaceId, pages, organizationState.loadedCells],
  );
  const branchItems = React.useMemo<readonly ProductWorkItem[]>(() =>
    (storyboardHierarchy.data?.pages ?? []).flatMap((page) => page.items).map((item) => {
      const cell = organizationState.loadedCells.find((entry) =>
        entry.objectType === item.objectType && entry.objectIds.includes(item.id));
      return { ...item, ...(cell === undefined ? {} : { parentId: cell.parentId, horizon: cell.horizon }),
        actorId: context.actorId, workspaceId: context.workspaceId };
    }), [storyboardHierarchy.data, organizationState.loadedCells, context.actorId, context.workspaceId]);
  const items = subview === "storyboard"
    ? [...rootItems.filter((item) => item.objectType === "initiative"),
       ...branchItems.filter((item) => item.objectType !== "initiative")]
    : rootItems;
  const initiatives = rootItems.filter((item) => item.objectType === "initiative").sort((left, right) => {
    const order = organizationState.initiativeOrder;
    const a = order.indexOf(left.id), b = order.indexOf(right.id);
    return a < 0 || b < 0 ? 0 : a - b;
  });
  function orderedCards(type: "epic" | "story"): ProductWorkItem[] {
    const entries = items.filter((item) => item.objectType === type);
    const ordered = organizationState.loadedCells.filter((cell) => cell.objectType === type)
      .flatMap((cell) => cell.objectIds)
      .flatMap((id) => entries.filter((item) => item.id === id));
    const included = new Set(ordered.map((item) => item.id));
    return [...ordered, ...entries.filter((item) => !included.has(item.id))];
  }
  const epics = orderedCards("epic");
  const stories = orderedCards("story");

  function currentAction(item: ProductWorkItem, action: string | undefined, field: string | null = null): boolean {
    if (action === undefined || action.length === 0 || action.trim() !== action ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) ||
        productIdRef.current !== activeProductId ||
        hierarchy.isFetching || hierarchy.isError || organizationState.scope?.productId !== activeProductId ||
        (subview === "storyboard" && (storyboardHierarchy.isFetching || storyboardHierarchy.isError)) ||
        organizationState.ledger?.editingPausedForStaleView ||
        organizationState.ledger?.pendingMoves.some((move) => move.objectIds.includes(item.id) ||
          (item.parentId !== undefined && move.objectIds.includes(item.parentId)))) return false;
    return item.controls.some((control) => control.actorId === context.actorId &&
      control.workspaceId === context.workspaceId && control.resourceId === item.id &&
      control.resourceRevision === item.revision && control.action === action &&
      control.field === field && control.relationship === null && control.decision === "allowed");
  }

  const affectedStories = useInfiniteQuery({
    queryKey: ["product-handoff-stories", context.actorId, context.sessionId, context.workspaceId,
      activeProductId, handoffSource?.id, handoffSource?.revision, handoffProjectId, handoffSprintId],
    enabled: activeProductId !== null && handoffSource?.objectType === "epic" &&
      handoffProjectId !== "" && handoffSprintId !== "",
    initialPageParam: null as string | null,
    retry: false,
    queryFn: async ({ pageParam, signal }) => {
      if (activeProductId === null || handoffSource?.objectType !== "epic" || !handoffProjectId || !handoffSprintId) {
        throw new Error("An Epic and Sprint are required");
      }
      const productId = activeProductId;
      assertOrigin(productId, signal);
      const result = confirmed(await planApi.readHandoffSprints({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId, sourceType: "epic", sourceId: handoffSource.id, projectId: handoffProjectId,
        sprintId: handoffSprintId, kind: "affectedStories", ...(pageParam === null ? {} : { continuation: pageParam }) }));
      assertOrigin(productId, signal);
      if (result.kind !== "affectedStories" || result.sourceRevision !== handoffSource.revision) {
        throw new Error("The Epic handoff source changed");
      }
      return result;
    },
    getNextPageParam: (lastPage) => lastPage.continuation ?? undefined,
  });

  const liveHandoffSource = handoffSource === null ? undefined : items.find((item) =>
    item.id === handoffSource.id && item.objectType === handoffSource.objectType && item.revision === handoffSource.revision);
  const handoffIsCurrent = liveHandoffSource !== undefined && liveHandoffSource.objectType !== "initiative" &&
    currentAction(liveHandoffSource, actionIds?.handoff[liveHandoffSource.objectType]) &&
    (liveHandoffSource.objectType === "task" || liveHandoffSource.horizon === "now");
  React.useEffect(() => {
    if (handoffSource === null || !handoffIsCurrent || handoffDefaultApplied.current || handoffProjects.isFetching ||
        handoffProjects.isError || handoffProjects.data?.complete !== true) return;
    handoffDefaultApplied.current = true;
    const eligible = handoffProjects.data.projects.filter((project) => project.eligible);
    const preferred = [handoffSource.defaultProjectId, context.projectId].find((id) =>
      id != null && eligible.some((project) => project.projectId === id));
    setHandoffProjectId(preferred ?? "");
  }, [handoffSource, handoffIsCurrent, handoffProjects.data, handoffProjects.isFetching, handoffProjects.isError, context.projectId]);
  const selectedHandoffProject = handoffProjects.data?.projects.find((project) =>
    project.projectId === handoffProjectId && project.eligible);
  const sprintPages = handoffSprints.data?.pages ?? [];
  const sprintPagesOrdered = sprintPages.length > 0 && sprintPages.every((page, index) =>
    page.kind === "sprints" && page.requestContinuation === (index === 0 ? null : sprintPages[index - 1].continuation) &&
    (index === sprintPages.length - 1 ? page.complete && page.continuation === null : !page.complete && page.continuation !== null));
  const sprintChoices = sprintPages.flatMap((page) => page.kind === "sprints" ? page.sprints : []);
  const sprintPagesComplete = sprintPagesOrdered && new Set(sprintChoices.map((sprint) => sprint.id)).size === sprintChoices.length &&
    new Set(sprintPages.map((page) => page.requestContinuation)).size === sprintPages.length;
  const selectedHandoffSprint = sprintChoices.find((sprint) => sprint.id === handoffSprintId && sprint.eligible);
  const taskHandoffKey = ["product-task-handoff", context.actorId, context.sessionId, context.workspaceId,
    activeProductId, handoffSource?.id, handoffSource?.revision, handoffProjectId, handoffSprintId] as const;
  const taskHandoff = useQuery({
    queryKey: taskHandoffKey,
    enabled: activeProductId !== null && handoffSource?.objectType === "task" && selectedHandoffProject !== undefined &&
      selectedHandoffSprint !== undefined && sprintPagesComplete && handoffIsCurrent,
    retry: false,
    queryFn: async ({ signal }) => {
      if (activeProductId === null || handoffSource?.objectType !== "task" || !handoffProjectId || !handoffSprintId) throw new Error("Task handoff scope is incomplete");
      const product = activeProductId, source = handoffSource;
      const scope = { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
        projectId: handoffProjectId, sprintId: handoffSprintId };
      assertOrigin(product, signal);
      const item = await deliveryApi.readObject(scope, "task", source.id);
      assertOrigin(product, signal);
      if (item.revision !== source.revision) throw new Error("The Task changed; reopen handoff.");
      const task: CanonicalWorkItemBrowserProjection = { ...item, actorId: scope.actorId, workspaceId: scope.workspaceId,
        deliveryScope: { sessionId: scope.sessionId, projectId: scope.projectId, sprintId: scope.sprintId } };
      const control = task.controls.find(value => value.actorId === scope.actorId && value.workspaceId === scope.workspaceId &&
        value.resourceId === task.id && value.resourceRevision === task.revision && value.action === "handoff" &&
        value.field === null && value.relationship === null && value.decision === "allowed");
      if (control === undefined) throw new Error("Task handoff permission is unavailable.");
      const choices = await collaborationApi.readEligibleRecipients({ ...scope, taskId: task.id, taskRevision: task.revision });
      assertOrigin(product, signal);
      return { scope, task, control, choices };
    },
  });
  const taskHandoffPath = handoffSource?.objectType === "task" && handoffProjectId && handoffSprintId ? {
    workspace_id: context.workspaceId, project_id: handoffProjectId, sprint_id: handoffSprintId, task_id: handoffSource.id,
  } : null;
  const taskHandoffGuarded = taskHandoffPath !== null && collaborationMutation?.getLedger().entries.some(entry =>
    entry.workspaceId === taskHandoffPath.workspace_id && entry.projectId === taskHandoffPath.project_id &&
    entry.sprintId === taskHandoffPath.sprint_id && entry.taskId === taskHandoffPath.task_id && entry.handoffPending) === true;

  const epicPages = affectedStories.data?.pages ?? [];
  const epicPagesComplete = epicPages.length > 0 && new Set(epicPages.map((page) => page.requestContinuation)).size === epicPages.length && epicPages.every((page, index) =>
    page.kind === "affectedStories" && page.requestContinuation === (index === 0 ? null : epicPages[index - 1].continuation) &&
    (index === epicPages.length - 1 ? page.complete && page.continuation === null : !page.complete && page.continuation !== null));
  const epicStories = epicPages.flatMap((page) => page.kind === "affectedStories" ? page.stories : []);
  const eligibleEpicStories = epicStories.filter((story) => story.eligible === true);
  const epicEvidenceComplete = epicPagesComplete && eligibleEpicStories.length > 0 &&
    epicStories.every((story) => story.eligible !== null && (story.eligible !== true || story.proposal !== undefined)) &&
    new Set(epicStories.map((story) => story.storyId)).size === epicStories.length &&
    epicPages.every((page) => page.kind === "affectedStories" && page.sprintRevision === selectedHandoffSprint?.revision);
  const handoffReady = handoffIsCurrent && liveHandoffSource !== undefined &&
    handoffProjects.data?.complete === true && !handoffProjects.isFetching && !handoffProjects.isError &&
    selectedHandoffProject !== undefined && sprintPagesComplete && !handoffSprints.isFetching && !handoffSprints.isError &&
    selectedHandoffSprint !== undefined && !handoffSubmitting &&
    (liveHandoffSource.objectType === "task" ? collaborationMutation !== null && !taskHandoffGuarded &&
      !taskHandoff.isFetching && !taskHandoff.isError && !queryClient.getQueryState(taskHandoffKey)?.isInvalidated && taskHandoff.data !== undefined &&
      taskHandoff.data.choices.recipients.some(recipient => recipient.accountId === handoffRecipientId) && handoffReason.trim().length > 0
      : proposalMutation !== null && (liveHandoffSource.objectType === "story"
      ? liveHandoffSource.proposal !== undefined && proposalGuardStatus(proposalLedger, context.workspaceId, liveHandoffSource.id) === null
      : liveHandoffSource.objectType === "epic" && epicEvidenceComplete && !affectedStories.isFetching && !affectedStories.isError &&
        eligibleEpicStories.every((story) => proposalGuardStatus(proposalLedger, context.workspaceId, story.storyId) === null)));

  function openHandoff(source: ProductWorkItem): void {
    if (source.objectType === "initiative" ||
        (source.objectType !== "task" && source.horizon !== "now") ||
        !currentAction(source, actionIds?.handoff[source.objectType]) ||
        (source.objectType === "story" && proposalGuardStatus(proposalLedger, context.workspaceId, source.id) !== null)) return;
    setMenu(null);
    setHandoffSource(source);
    setProposalFeedback(null);
    setHandoffProjectId("");
    setHandoffSprintId("");
    setHandoffRecipientId(""); setHandoffReason("");
    handoffDefaultApplied.current = false;
  }

  function submitHandoff(): void {
    if (!handoffReady || handoffSubmittingRef.current || activeProductId === null ||
        liveHandoffSource === undefined || selectedHandoffSprint === undefined) return;
    const source = liveHandoffSource;
    if (source.objectType === "task") {
      const evidence = taskHandoff.data, path = taskHandoffPath;
      if (evidence === undefined || path === null || collaborationMutation === null) return;
      const originProduct = activeProductId, recipientId = handoffRecipientId, reason = handoffReason;
      handoffSubmittingRef.current = true; setHandoffSubmitting(true); setProposalFeedback(null);
      const stillCurrent = () => {
        const current = taskHandoffSelection.current;
        return productIdRef.current === originProduct && sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) &&
          current.source?.objectType === "task" && current.source.id === source.id && current.source.revision === source.revision &&
          current.projectId === path.project_id && current.sprintId === path.sprint_id &&
          current.recipientId === recipientId && current.reason === reason;
      };
      void collaborationMutation.submitHandoff(context.actorId, path, evidence.control, {
        actorId: evidence.choices.actorId, sessionId: evidence.choices.sessionId, workspaceId: evidence.choices.workspaceId,
        projectId: evidence.choices.projectId, sprintId: evidence.choices.sprintId, taskId: evidence.choices.taskId,
        taskRevision: evidence.choices.taskRevision, recipientIds: evidence.choices.recipients.map(item => item.accountId),
      }, { recipientId, reason, revision: evidence.task.revision }, evidence.task).then(() => {
        if (!stillCurrent()) return;
        const feedback = collaborationMutation.getFeedback(context.actorId, path, "handoff");
        if (feedback?.phase === "confirmed") setHandoffSource(current => current?.id === source.id && current.revision === source.revision ? null : current);
        else setProposalFeedback(feedback?.phase === "uncertain" ? "The handoff outcome is uncertain. Keep this selection while it is resolved." : "Task handoff did not complete. Check the current Task and recipient.");
      }).catch(() => { if (stillCurrent()) setProposalFeedback("Task handoff could not be submitted."); })
        .finally(() => { handoffSubmittingRef.current = false; setHandoffSubmitting(false); });
      return;
    }
    if (proposalMutation === null) return;
    const origin = { actorId: context.actorId, workspaceId: context.workspaceId, productId: activeProductId,
      projectId: handoffProjectId, sprintId: handoffSprintId };
    let draft: ProposalDraft;
    if (source.objectType === "story" && source.proposal !== undefined) {
      const prior = source.proposal;
      const formerDestinations = prior === null ? [] : [{ workspaceId: context.workspaceId,
        storyId: source.id, proposalId: prior.proposalId, projectId: prior.projectId,
        sprintId: prior.sprintId, revision: prior.revision }];
      const revisions: [ProposalExpectedRevision, ...ProposalExpectedRevision[]] = [
        { resourceType: "story", resourceId: source.id, revision: source.revision },
        { resourceType: "sprint", resourceId: handoffSprintId, revision: selectedHandoffSprint.revision },
      ];
      if (prior !== null) revisions.push({ resourceType: "story_proposal", resourceId: prior.proposalId, revision: prior.revision });
      const intent = { productId: activeProductId, storyId: source.id,
        destinationProjectId: handoffProjectId, destinationSprintId: handoffSprintId };
      draft = { origin: { ...origin, sourceType: "story", sourceId: source.id,
        affectedStoryIds: [source.id], formerDestinations }, proposal: prior === null
          ? { operationKind: "proposal.story.create", intent, expectedRevisions: revisions }
          : { operationKind: "proposal.story.move", intent: { ...intent, formerProposalId: prior.proposalId,
              formerSprintId: prior.sprintId }, expectedRevisions: revisions } };
    } else if (source.objectType === "epic" && epicEvidenceComplete) {
      const revisions: [ProposalExpectedRevision, ...ProposalExpectedRevision[]] = [
        { resourceType: "epic", resourceId: source.id, revision: source.revision },
        { resourceType: "sprint", resourceId: handoffSprintId, revision: selectedHandoffSprint.revision },
      ];
      const formerDestinations: ProposalDraft["origin"]["formerDestinations"][number][] = [];
      const affected = eligibleEpicStories.map((story): ProposalAffectedStory => {
        revisions.push({ resourceType: "story", resourceId: story.storyId, revision: story.revision });
        if (story.proposal == null) return { storyId: story.storyId, storyRevision: story.revision,
          formerProposalId: null, formerProposalRevision: null, formerSprintId: null };
        revisions.push({ resourceType: "story_proposal", resourceId: story.proposal.proposalId, revision: story.proposal.revision });
        formerDestinations.push({ workspaceId: context.workspaceId, storyId: story.storyId, ...story.proposal });
        return { storyId: story.storyId, storyRevision: story.revision, formerProposalId: story.proposal.proposalId,
          formerProposalRevision: story.proposal.revision, formerSprintId: story.proposal.sprintId };
      });
      if (affected.length === 0) return;
      draft = { origin: { ...origin, sourceType: "epic", sourceId: source.id,
        affectedStoryIds: affected.map((story) => story.storyId), formerDestinations }, affectedStoryPages: epicPages,
        proposal: { operationKind: "proposal.epic.handoff", intent: { productId: activeProductId, epicId: source.id,
          destinationProjectId: handoffProjectId, destinationSprintId: handoffSprintId,
          affectedStories: affected as [ProposalAffectedStory, ...ProposalAffectedStory[]] }, expectedRevisions: revisions } };
    } else return;
    handoffSubmittingRef.current = true;
    setHandoffSubmitting(true);
    setProposalFeedback(null);
    const originIsCurrent = () => productIdRef.current === origin.productId &&
      sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context);
    void proposalMutation.submit(draft).then(() => {
      if (originIsCurrent()) setHandoffSource((current) =>
        current?.id === source.id && current.revision === source.revision && current.objectType === source.objectType ? null : current);
    }).catch(() => {
      if (originIsCurrent()) setProposalFeedback("The proposal did not complete. Check affected Story status before retrying.");
    })
      .finally(() => { handoffSubmittingRef.current = false; setHandoffSubmitting(false); });
  }

  function removeProposal(story: ProductWorkItem): void {
    const proposal = story.proposal;
    if (activeProductId === null || story.objectType !== "story" || proposal == null ||
        proposal.eligible !== true || proposalMutation === null ||
        !currentAction(story, actionIds?.removeProposal) ||
        proposalGuardStatus(proposalLedger, context.workspaceId, story.id) !== null ||
        preparingProposals.current.has(story.id)) return;
    preparingProposals.current.add(story.id);
    setProposalFeedback(null);
    const former = { workspaceId: context.workspaceId, proposalId: proposal.proposalId,
      storyId: story.id, projectId: proposal.projectId, sprintId: proposal.sprintId,
      revision: proposal.revision };
    const originProductId = activeProductId;
    void proposalMutation.submit({
      origin: { actorId: context.actorId, workspaceId: context.workspaceId, productId: activeProductId,
        sourceType: "story", sourceId: story.id, affectedStoryIds: [story.id], formerDestinations: [former] },
      proposal: { operationKind: "proposal.story.remove", intent: { productId: activeProductId,
        storyId: story.id, formerProposalId: proposal.proposalId, formerSprintId: proposal.sprintId },
        expectedRevisions: [
          { resourceType: "story", resourceId: story.id, revision: story.revision },
          { resourceType: "story_proposal", resourceId: proposal.proposalId, revision: proposal.revision },
        ] },
    }).catch(() => {
      if (productIdRef.current === originProductId && sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)) {
        setProposalFeedback("Proposal removal did not complete. Check its status before retrying.");
      }
    })
      .finally(() => preparingProposals.current.delete(story.id));
  }

  function recoverProposal(storyId: string): void {
    const submission = proposalMutation?.getSubmission(context.workspaceId, storyId);
    if (proposalMutation === null || submission == null ||
        proposalGuardStatus(proposalLedger, context.workspaceId, storyId) !== "uncertain") return;
    setProposalFeedback(null);
    void proposalMutation.recover(submission).catch(() =>
      setProposalFeedback("The proposal outcome is still unavailable."));
  }

  function retryProposal(storyId: string): void {
    const submission = proposalMutation?.getSubmission(context.workspaceId, storyId);
    if (proposalMutation === null || submission == null ||
        proposalGuardStatus(proposalLedger, context.workspaceId, storyId) !== "uncertain") return;
    setProposalFeedback(null);
    void proposalMutation.retry(submission).catch(() =>
      setProposalFeedback("The proposal outcome is still uncertain."));
  }

  function afterPopupClose(): void {
    popupOpen.current = false;
  }

  function continueAfterPopup(action: () => void): void {
    if (!popupOpen.current) {
      action();
      return;
    }
    const popup = popupRef.current;
    if (popup === null) throw new Error("The shared object popup is not mounted");
    void popup.requestClose().then((result) => {
      if (result === "closed") action();
    });
  }

  // 
  function guardPersonaDraft(action: () => void): void {
    if (personaPendingRef.current || personaUncertainRef.current) {
      setPersonaFeedback("A Persona change is pending or awaiting confirmation."); return;
    }
    if (personaDraftRef.current !== null && personaForm.formState.isDirty) {
      personaAfterDiscard.current = action; setPersonaDiscard(true); return;
    }
    personaDraftRef.current = null; setPersonaDraft(null); personaForm.reset(); action();
  }

  function selectProduct(event: SelectChangeEvent<string>): void {
    const requestedId = event.target.value;
    if (!choices.some((choice) => choice.id === requestedId)) return;
    if (requestedId === productId) return;
    if (organizationState.lanePending || (organizationState.ledger?.pendingMoves.length ?? 0) > 0 ||
        organizationState.ledger?.editingPausedForStaleView) return;

    guardPersonaDraft(() => continueAfterPopup(() => {
      if (
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) ||
        !choicesRef.current.some((choice) => choice.id === requestedId)
      ) {
        return;
      }
      productIdRef.current = requestedId;
      setProductId(requestedId);
      onProductSelection(requestedId);
      setSubview("overview");
      setInitiativeId(null);
      setSearch("");
      setSelected(new Set());
      setMenu(null);
      setPersonaId(null);
      setPersonaFilter("");
      setHandoffSource(null);
      setHandoffProjectId("");
      setHandoffSprintId("");
      setMoveDraft(null);
      setDragIds([]);
    }));
  }

  function reloadOrganization(): void {
    if (activeProductId === null) return;
    const originProductId = activeProductId;
    void organization.reloadView().then(() => {
      if (!sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) ||
          productIdRef.current !== originProductId) return;
      const refreshed = organization.getSnapshot();
      if (refreshed.scope?.productId !== originProductId || refreshed.ledger?.editingPausedForStaleView) return;
      const pageParams = refreshed.pages.map((_, index) => index === 0 ? null : refreshed.pages[index - 1].continuation);
      lastBoundHierarchy.current = { organization, pages: refreshed.pages };
      queryClient.setQueryData(productQueryKeys.hierarchy(context, originProductId), { pages: refreshed.pages, pageParams });
    }).catch(() => undefined);
  }

  // 
  function openInspectedObject(object: CanonicalWorkItemBrowserProjection): void {
    if (activeProductId === null || object.actorId !== context.actorId || object.workspaceId !== context.workspaceId) return;
    const originProductId = activeProductId;
    continueAfterPopup(() => {
      if (
        productIdRef.current !== originProductId ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)
      ) {
        return;
      }
      const popup = popupRef.current;
      if (popup === null) throw new Error("The shared object popup is not mounted");
      popupOpen.current = true;
      popup.open({
        actorId: context.actorId,
        sessionId: context.sessionId,
        workspaceId: context.workspaceId,
        productId: originProductId,
        objectType: object.objectType,
        objectId: object.id,
        revision: object.revision,
        ...(object.parentId === undefined ? {} : { parentId: object.parentId }),
      });
    });
  }

  function inspect(object: CanonicalWorkItemBrowserProjection): void {
    if (items.some((item) => item.id === object.id && item.objectType === object.objectType)) openInspectedObject(object);
  }

  function card(
    event: React.MouseEvent<HTMLElement>,
    object: CanonicalWorkItemBrowserProjection,
  ): void {
    if (event.ctrlKey || event.metaKey || event.shiftKey) {
      const key = itemKey(object);
      setSelected((previous) => {
        const next = new Set(previous);
        if (next.has(key)) next.delete(key);
        else next.add(key);
        return next;
      });
      return;
    }
    inspect(object);
  }

  // 
  function loadMore(): void {
    if (subview === "storyboard") {
      if (storyboardHierarchy.hasNextPage && !storyboardHierarchy.isFetching) void storyboardHierarchy.fetchNextPage();
      return;
    }
    const lastPage = pages === undefined ? undefined : pages[pages.length - 1];
    if (
      lastPage === undefined ||
      lastPage.continuation === null ||
      hierarchy.isFetching
    ) {
      return;
    }
    void hierarchy.fetchNextPage();
  }

  // 
  function openProductPrioritization(): void {
    setMenu(null);
    setSubview("prioritization");
  }

  // 
  function openStoryboard(initiative: CanonicalWorkItemBrowserProjection): void {
    if (
      initiative.objectType !== "initiative" ||
      initiative.actorId !== context.actorId ||
      initiative.workspaceId !== context.workspaceId ||
      !initiatives.some((item) => item.id === initiative.id)
    ) {
      return;
    }
    setMenu(null);
    setInitiativeId(initiative.id);
    setSubview("storyboard");
  }

  // 
  function openPersonas(): void {
    setMenu(null);
    setSubview("personas");
  }

  // 
  function returnToOverview(): void {
    guardPersonaDraft(() => { setMenu(null); setPersonaId(null); setSubview("overview"); });
  }

  // 
  function selectStoryboardInitiative(event: SelectChangeEvent<string>): void {
    const requestedId = event.target.value;
    if (initiatives.some((item) => item.id === requestedId)) {
      setInitiativeId(requestedId);
    }
  }

  // 
  function findStories(event: React.ChangeEvent<HTMLInputElement>): void {
    setSearch(event.target.value);
  }

  // 
  function openSubviewMenu(event: React.MouseEvent<HTMLElement>): void {
    if (subview === "prioritization") {
      setMenu({ kind: "initiatives", anchor: event.currentTarget });
    } else if (subview === "storyboard") {
      setMenu({ kind: "storyboard", anchor: event.currentTarget });
    }
  }

  // 
  function openObjectMenu(
    event: React.MouseEvent<HTMLElement>,
    object: CanonicalWorkItemBrowserProjection,
  ): void {
    event.stopPropagation();
    setMenu({ kind: "object", anchor: event.currentTarget, object });
  }

  // 
  const closeMenu: NonNullable<MenuProps["onClose"]> = () => {
    setMenu(null);
  };

  // 
  function toggleDoneVisibility(): void {
    if (subview === "prioritization") {
      setPriorityDone((value) => !value);
    } else if (subview === "storyboard") {
      setStoryboardDone((value) => !value);
    }
  }

  // 
  function personaProductControl(field: string | null): boolean {
    if (activeProductId === null || hierarchy.isFetching || hierarchy.isError ||
        organizationState.ledger?.editingPausedForStaleView || !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)) return false;
    const state = queryClient.getQueryState<InfiniteData<ProductHierarchyTransportPage>>(productQueryKeys.hierarchy(context, activeProductId));
    const product = state?.data?.pages[0]?.product;
    return state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated && product?.revision !== undefined &&
      product.controls?.some(control => control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
        control.resourceId === activeProductId && control.resourceRevision === product.revision && control.action === "persona_manage" &&
        control.field === field && control.relationship === null && control.decision === "allowed") === true;
  }

  function personaDetailCurrent(): boolean {
    if (activeProductId === null || personaId === null) return false;
    const state = queryClient.getQueryState(productQueryKeys.persona(context, activeProductId, personaId));
    return state?.status === "success" && state.fetchStatus === "idle" && !state.isInvalidated;
  }

  function personaControl(persona: Persona, field: string | null): boolean {
    return persona.controls.some(control => control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
      control.resourceId === persona.id && control.resourceRevision === persona.revision && control.action === "persona_manage" &&
      control.field === field && control.relationship === null && control.decision === "allowed");
  }

  function addPersona(): void {
    if (activeProductId === null || !personaProductControl(null) || !personaFields.every(field => personaProductControl(field))) return;
    const draft: PersonaDraft = { kind: "create", productId: activeProductId, personaId: null, revision: null,
      initial: { name: "", description: "", attributes: "{}" } };
    personaDraftRef.current = draft; setPersonaDraft(draft); setPersonaId(null); setPersonaFeedback(null);
    personaForm.reset({ name: "", description: "", attributes: "{}" });
  }

  function editPersona(): void {
    const persona = personaDetail.data;
    if (activeProductId === null || personaId === null || persona === undefined || persona.id !== personaId ||
        !personaDetailCurrent() || personaDetail.isFetching || personaDetail.isError || !personaProductControl(null) || !personaControl(persona, null)) return;
    const initial: Partial<PersonaForm> = {};
    if (persona.name !== undefined) initial.name = persona.name;
    if (persona.description !== undefined) initial.description = persona.description;
    if (persona.attributes !== undefined) initial.attributes = JSON.stringify(persona.attributes, null, 2);
    const draft: PersonaDraft = { kind: "edit", productId: activeProductId, personaId, revision: persona.revision, initial };
    personaDraftRef.current = draft; setPersonaDraft(draft); setPersonaFeedback(null);
    personaForm.reset({ name: initial.name ?? "", description: initial.description ?? "", attributes: initial.attributes ?? "{}" });
  }

  async function personaSave(values: PersonaForm): Promise<void> {
    const draft = personaDraftRef.current;
    if (draft === null || personaPendingRef.current || personaUncertainRef.current || productIdRef.current !== draft.productId ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) || !personaProductControl(null)) return;
    const currentPersona = draft.kind === "edit" ? personaDetail.data : undefined;
    if (draft.kind === "edit" && (currentPersona === undefined || currentPersona.id !== draft.personaId ||
        currentPersona.revision !== draft.revision || !personaDetailCurrent() || personaDetail.isFetching || personaDetail.isError || !personaControl(currentPersona, null))) {
      setPersonaFeedback("The Persona or its permission changed; reopen the draft."); return;
    }
    const fields: Record<string, import("../../models/browserCategories").BrowserJsonValue> = {};
    for (const field of personaFields) {
      const permitted = draft.kind === "create" ? personaProductControl(field) :
        currentPersona !== undefined && Object.hasOwn(draft.initial, field) && personaControl(currentPersona, field);
      if (!permitted || draft.kind === "edit" && values[field] === draft.initial[field]) continue;
      if (field === "attributes") {
        try {
          const parsed: unknown = JSON.parse(values.attributes);
          if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed) || !validPersonaJson(parsed)) throw new Error();
          fields.attributes = parsed as import("../../models/browserCategories").BrowserJsonValue;
        } catch { setPersonaFeedback("Attributes must be a JSON object."); return; }
      } else fields[field] = values[field];
    }
    if (Object.keys(fields).length === 0 || draft.kind === "create" && personaFields.some(field => !Object.hasOwn(fields, field))) {
      setPersonaFeedback("There are no permitted changes to save."); return;
    }
    const snapshot = { ...values }, savedProduct = draft.productId;
    personaPendingRef.current = true; setPersonaPending(true); setPersonaFeedback(null);
    try {
      const result = await productApi.persona({ actorId: context.actorId, workspaceId: context.workspaceId, productId: savedProduct,
        action: draft.kind === "create" ? "create" : "update", fields, submittedDraft: fields,
        ...(draft.personaId === null ? {} : { personaId: draft.personaId, expectedRevision: draft.revision! }) });
      if (result.status !== "confirmed" || result.data.saved === undefined) {
        if (result.status === "uncertain") { personaUncertainRef.current = true; setPersonaUncertain(true); }
        if (personaDraftRef.current === draft) setPersonaFeedback(result.status === "uncertain" ? "Save outcome is uncertain; your draft is retained." : "Persona could not be saved; your draft is retained.");
        return;
      }
      const receipt = result.data.saved;
      if (draft.kind === "edit" && receipt.id !== draft.personaId || receipt.changedFields.some(field => !Object.hasOwn(fields, field)) ||
          new Set(receipt.changedFields).size !== receipt.changedFields.length || receipt.changedFields.length !== Object.keys(fields).length) {
        personaUncertainRef.current = true; setPersonaUncertain(true); setPersonaFeedback("The saved Persona could not be matched; your draft is retained."); return;
      }
      if (!sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context)) return;
      void queryClient.invalidateQueries({ queryKey: productQueryKeys.personas(context, savedProduct), exact: true });
      void queryClient.invalidateQueries({ queryKey: productQueryKeys.persona(context, savedProduct, receipt.id), exact: true });
      if (personaDraftRef.current !== draft || productIdRef.current !== savedProduct) return;
      const newer = personaFields.some(field => personaForm.getValues(field) !== snapshot[field]);
      const unsent = draft.kind === "edit" && personaFields.some(field => Object.hasOwn(draft.initial, field) &&
        snapshot[field] !== draft.initial[field] && !Object.hasOwn(fields, field));
      for (const field of personaFields) if (receipt.changedFields.includes(field) && personaForm.getValues(field) === snapshot[field])
        personaForm.resetField(field, { defaultValue: snapshot[field] });
      if (newer || unsent) {
        const initial = { ...draft.initial };
        for (const field of personaFields) if (receipt.changedFields.includes(field)) initial[field] = snapshot[field];
        const next: PersonaDraft = { kind: "edit", productId: savedProduct, personaId: receipt.id, revision: receipt.revision, initial };
        personaDraftRef.current = next; setPersonaDraft(next); setPersonaId(receipt.id);
        setPersonaFeedback(unsent ? "Saved permitted fields; other draft values were retained." : "Saved; newer draft values were retained.");
      } else { personaDraftRef.current = null; setPersonaDraft(null); setPersonaId(receipt.id); setPersonaFeedback("Persona saved."); }
    } catch {
      personaUncertainRef.current = true; setPersonaUncertain(true);
      if (personaDraftRef.current === draft) setPersonaFeedback("Save outcome is uncertain; your draft is retained.");
    } finally { personaPendingRef.current = false; setPersonaPending(false); }
  }

  function openPersona(id: string): void {
    if (personaList.data?.personas.some((persona) => persona.id === id)) {
      guardPersonaDraft(() => { setPersonaFeedback(null); setPersonaId(id); });
    }
  }

  function renderCard(item: ProductWorkItem): React.ReactElement {
    return (
      <WorkCard
        key={itemKey(item)}
        item={item}
        selected={selected.has(itemKey(item))}
        proposalStatus={item.objectType === "story"
          ? proposalGuardStatus(proposalLedger, context.workspaceId, item.id) : null}
        onCard={card}
        onMenu={openObjectMenu}
        draggable={canDrag(item)}
        beforeTarget={dragIds.length > 0 && (item.objectType === "epic" || item.objectType === "story") &&
          dragIds.some((id) => items.some((source) => source.id === id && source.objectType === item.objectType)) &&
          !dragIds.includes(item.id) && !pendingMoveIds.has(item.id) && item.parentId !== undefined && item.horizon !== undefined &&
          canDropInto(item.objectType, item.parentId, item.horizon)}
      />
    );
  }

  function renderStory(item: ProductWorkItem): React.ReactElement {
    return <Box key={itemKey(item)}>
      {renderCard(item)}
      {activeProductId !== null && <StoryTaskBranch key={JSON.stringify([activeProductId, item.id])}
        story={item} productId={activeProductId} context={context} productApi={productApi}
        assertOrigin={assertOrigin} onInspect={openInspectedObject} />}
    </Box>;
  }

  const visiblePriorityHorizons = horizons.filter(
    (horizon) => horizon !== "done" || priorityDone,
  );
  const visibleStoryHorizons = horizons.filter(
    (horizon) => horizon !== "done" || storyboardDone,
  );
  const storyboardEpics = epics.filter((epic) => epic.parentId === initiativeId);
  const storyboardEpicIds = new Set(storyboardEpics.map((epic) => epic.id));
  const searchTerm = search.trim().toLocaleLowerCase();
  const personaChoices = !personaReadAllowed || personaList.isError ? undefined : personaList.data?.personas;
  const selectedPersona = personaChoices?.some((persona) => persona.id === personaFilter)
    ? personaFilter : "";
  const matchingStories = stories.filter(
    (story) =>
      story.parentId !== undefined &&
      storyboardEpicIds.has(story.parentId) &&
      (selectedPersona === "" || story.personaId === selectedPersona) &&
      (searchTerm.length === 0 ||
        [story.title, story.workKey, story.id].some(
          (value) =>
            value !== undefined && value.toLocaleLowerCase().includes(searchTerm),
        )),
  );
  const visibleStories = matchingStories.filter(
    (story) =>
      story.horizon === undefined ||
      visibleStoryHorizons.includes(story.horizon),
  );
  const showDone = subview === "prioritization" ? priorityDone : storyboardDone;
  const menuObject = menu?.kind === "object"
    ? items.find((item) => item.id === menu.object.id && item.objectType === menu.object.objectType)
    : undefined;

  const traversal = subview === "prioritization"
    ? initiatives.flatMap((initiative) => visiblePriorityHorizons.flatMap((horizon) =>
        epics.filter((epic) => epic.parentId === initiative.id && epic.horizon === horizon)))
    : subview === "storyboard" ? storyboardEpics.flatMap((epic) => visibleStoryHorizons.flatMap((horizon) =>
        visibleStories.filter((story) => story.parentId === epic.id && story.horizon === horizon))) : [];
  const pendingMoveIds = new Set(organizationState.ledger?.pendingMoves.flatMap((move) => move.objectIds) ?? []);

  function productCreateTarget(parentType: ProductCreateTarget["parentType"], parentId: string,
                               horizon?: ProductHorizonBrowserCategory): ProductCreateTarget | null {
    if (activeProductId === null || productIdRef.current !== activeProductId ||
        !sameIdentity(UseWorkspaceUiStore.getState().acceptedContext, context) ||
        organization.getSnapshot().ledger?.editingPausedForStaleView || organization.getSnapshot().lanePending ||
        (organization.getSnapshot().ledger?.pendingMoves.length ?? 0) > 0) return null;
    const state = queryClient.getQueryState<InfiniteData<ProductHierarchyTransportPage>>(productQueryKeys.hierarchy(context, activeProductId));
    if (state?.status !== "success" || state.fetchStatus !== "idle" || state.isInvalidated || state.data === undefined) return null;
    const parent = parentType === "product" ? state.data.pages[0]?.product :
      state.data.pages.flatMap(page => page.items).find(item => item.objectType === parentType && item.id === parentId);
    if (parent === undefined || parent.revision === undefined || !Array.isArray(parent.controls) ||
        parentType === "product" && parentId !== activeProductId || parentType === "initiative" && horizon === "done") return null;
    const childType = { product: "initiative", initiative: "epic", epic: "story", story: "task" } as const;
    if ((parentType === "initiative" || parentType === "epic") && horizon === undefined) return null;
    if (!parent.controls.some(control => control.actorId === context.actorId && control.workspaceId === context.workspaceId &&
        control.resourceId === parentId && control.resourceRevision === parent.revision && control.action === "product_content_create" &&
        control.field === null && control.relationship === null && control.decision === "allowed")) return null;
    return { actorId: context.actorId, sessionId: context.sessionId, workspaceId: context.workspaceId,
      productId: activeProductId, parentType, parentId, parentRevision: parent.revision, childType: childType[parentType],
      ...(horizon === undefined ? {} : { horizon }), controls: parent.controls };
  }

  function contextualCreate(parentType: ProductCreateTarget["parentType"], parentId: string,
                            horizon?: ProductHorizonBrowserCategory): void {
    if (productCreateTarget(parentType, parentId, horizon) === null) return;
    setMenu(null);
    continueAfterPopup(() => {
      const target = productCreateTarget(parentType, parentId, horizon);
      const popup = popupRef.current;
      if (target === null || popup === null) return;
      try { popup.openProductCreate(target); popupOpen.current = true; }
      catch { setOrganizationFeedback("The creation draft is unavailable."); }
    });
  }

  function canMove(item: ProductWorkItem): boolean {
    if ((item.objectType !== "epic" && item.objectType !== "story") ||
        item.parentId === undefined || item.horizon === undefined || pendingMoveIds.has(item.id) || organizationState.lanePending ||
        !rootItems.some((root) => root.id === item.id && root.objectType === item.objectType && root.revision === item.revision)) return false;
    return currentAction(item, productOrganizationActions.moveSource);
  }

  function canDrag(item: ProductWorkItem): boolean {
    return canMove(item) && (subview === "prioritization" ? item.objectType === "epic" :
      subview === "storyboard" && item.objectType === "story");
  }

  function canPlace(item: ProductWorkItem, parentId: string, horizon: ProductHorizonBrowserCategory): boolean {
    return canMove(item) &&
      (item.parentId === parentId || currentAction(item, productOrganizationActions.moveSource,
        item.objectType === "epic" ? "initiativeId" : "epicId")) &&
      (item.horizon === horizon || currentAction(item, productOrganizationActions.moveSource, "horizon"));
  }

  function canRank(item: ProductWorkItem): boolean {
    return currentAction(item, productOrganizationActions.rankInitiative) &&
      currentAction(item, productOrganizationActions.rankInitiative, "rank");
  }

  function canDropInto(type: "epic" | "story", parentId: string, horizon: ProductHorizonBrowserCategory): boolean {
    if (dragIds.length === 0 || pendingMoveIds.has(parentId) ||
        !dragIds.every((id) => items.some((item) => item.id === id && item.objectType === type &&
          canDrag(item) && canPlace(item, parentId, horizon)))) return false;
    const parent = items.find((item) => item.id === parentId && item.objectType === (type === "epic" ? "initiative" : "epic"));
    return parent !== undefined && currentAction(parent, productOrganizationActions.moveDestination);
  }

  function sendMove(sourceIds: readonly string[], target: PlacementTarget, visibleIds: readonly string[]): boolean {
    if (activeProductId === null || sourceIds.length === 0 ||
        organizationState.lanePending || organizationState.ledger?.editingPausedForStaleView) return false;
    const sources = sourceIds.map((id) => items.find((item) => item.id === id && item.objectType === target.objectType));
    const parentType = target.objectType === "epic" ? "initiative" : "epic";
    const destination = items.find((item) => item.id === target.parentId && item.objectType === parentType);
    const actions = { source: productOrganizationActions.moveSource, destination: productOrganizationActions.moveDestination };
    if (destination === undefined || pendingMoveIds.has(destination.id) || !currentAction(destination, actions.destination) ||
        sources.some((source) => source === undefined || !canPlace(source, target.parentId, target.horizon)) ||
        new Set(sourceIds).size !== sourceIds.length) return false;
    if (target.beforeObjectId !== null && (sourceIds.includes(target.beforeObjectId) || pendingMoveIds.has(target.beforeObjectId) ||
        !items.some((item) => item.id === target.beforeObjectId && item.objectType === target.objectType &&
          item.parentId === target.parentId && item.horizon === target.horizon))) return false;
    const moved = sources as ProductWorkItem[];
    const before = target.beforeObjectId === null ? undefined : items.find((item) => item.id === target.beforeObjectId && item.objectType === target.objectType);
    if (target.beforeObjectId !== null && before === undefined) return false;
    const input = { actorId: context.actorId, workspaceId: context.workspaceId, productId: activeProductId,
      sourceBranchIds: [...new Set(moved.map((item) => item.parentId!))], destinationBranchId: target.parentId,
      visibleTraversalIds: visibleIds, command: { objectIds: [...sourceIds], destinationParentId: target.parentId,
        horizon: target.horizon, beforeObjectId: target.beforeObjectId,
        expectedRevisions: [...moved, destination, ...(before === undefined ? [] : [before])]
          .map((item) => ({ objectId: item.id, revision: item.revision })) } };
    try {
      setOrganizationFeedback(null);
      void organization.enqueueMove(input).catch(() => setOrganizationFeedback("The Product move did not complete. Check the current hierarchy before retrying."));
      setSelected(new Set());
      return true;
    } catch {
      setOrganizationFeedback("The selected move is no longer available.");
      return false;
    }
  }

  function dragStart(event: DragStartEvent): void {
    const source = traversal.find((item) => `drag:${itemKey(item)}` === event.active.id);
    if (source === undefined || !canDrag(source)) { setDragIds([]); return; }
    const selectedSource = selected.has(itemKey(source));
    setDragIds(traversal.filter((item) => item.objectType === source.objectType && canDrag(item) &&
      (selectedSource ? selected.has(itemKey(item)) : item.id === source.id)).map((item) => item.id));
  }

  function dragEnd(event: DragEndEvent): void {
    const sourceIds = dragIds;
    setDragIds([]);
    const source = traversal.find((item) => `drag:${itemKey(item)}` === event.active.id);
    const target = event.over?.data.current;
    if (source === undefined || !sourceIds.includes(source.id) || target === undefined ||
        (target.kind !== "cell" && target.kind !== "before") || target.objectType !== source.objectType ||
        typeof target.parentId !== "string" || !horizons.includes(target.horizon) ||
        !(target.beforeObjectId === null || typeof target.beforeObjectId === "string")) return;
    sendMove(sourceIds, target as PlacementTarget, traversal.map((item) => item.id));
  }

  function orderInitiative(initiative: ProductWorkItem, direction: "up" | "down"): void {
    if (activeProductId === null || organizationState.lanePending ||
        (organizationState.ledger?.pendingMoves.length ?? 0) > 0) return;
    const index = initiatives.findIndex((item) => item.id === initiative.id);
    const sibling = initiatives[index + (direction === "up" ? -1 : 1)];
    if (index < 0 || sibling === undefined || !canRank(initiative) || !canRank(sibling)) return;
    try {
      setOrganizationFeedback(null);
      void organization.enqueueLaneOrder({ actorId: context.actorId, workspaceId: context.workspaceId,
        productId: activeProductId, initiativeId: initiative.id,
        command: { direction, revision: initiative.revision, expectedSibling: { objectId: sibling.id, revision: sibling.revision } } })
        .catch(() => setOrganizationFeedback("The Initiative order change did not complete. Check the current hierarchy before retrying."));
    } catch { setOrganizationFeedback("Initiative ordering is no longer available."); }
  }

  return (
    <DndContext sensors={sensors} collisionDetection={placementCollision} onDragStart={dragStart}
      onDragEnd={dragEnd} onDragCancel={() => setDragIds([])}>
    <Box sx={{ px: { xs: 1.5, sm: 3 }, py: 2, minWidth: 0, bgcolor: "background.default" }}>
      <Stack spacing={2}>
        <Stack direction="row" alignItems="center" gap={1.5} useFlexGap flexWrap="wrap">
          <FormControl size="small" sx={{ width: "min(100%, 240px)" }}>
            <InputLabel id="product-backlog-product-label">Product</InputLabel>
            <Select
              labelId="product-backlog-product-label"
              label="Product"
              value={product === undefined ? "" : product.id}
              onChange={selectProduct}
            >
              {choices.map ( (choice) => (
                <MenuItem key={choice.id} value={choice.id}>
                  {choice.name ?? choice.id}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
          <Breadcrumbs aria-label="Product Backlog navigation" sx={{ flex: "1 1 220px", minWidth: 0 }}>
            <Button size="small" sx={{ px: 0.5 }} onClick={returnToOverview}>Product Backlog</Button>
            {product !== undefined && (
              <Button size="small" sx={{ px: 0.5 }} onClick={returnToOverview}>{productDetails?.name ?? product.name ?? product.id}</Button>
            )}
          </Breadcrumbs>
        </Stack>

        {product !== undefined && (
          <>
            <Typography variant="h5" component="h1">{productDetails?.name ?? product.name ?? product.id}</Typography>

            {proposalFeedback !== null && <Alert severity="warning" onClose={() => setProposalFeedback(null)}>{proposalFeedback}</Alert>}
            {organizationFeedback !== null && <Alert severity="warning" onClose={() => setOrganizationFeedback(null)}>{organizationFeedback}</Alert>}

            {(organizationState.lanePending || (organizationState.ledger?.pendingMoves.length ?? 0) > 0) && (
              <Alert severity="info">Product changes are pending. Placement is provisional until confirmed.
                {!organizationState.provisionalComplete && " Some provisional placement cannot be shown."}
              </Alert>
            )}
            {organizationState.ledger?.editingPausedForStaleView && (
              <Alert severity="warning" action={<Button color="inherit" onClick={reloadOrganization}>Reload</Button>}>
                {organizationState.lastOutcome?.status === "confirmed"
                  ? "The change was confirmed, but Product editing is paused until the hierarchy is current."
                  : "Product editing is paused while the hierarchy is stale. Reloading does not confirm an uncertain change."}
                {organizationState.refreshError !== null && " The last reload failed."}
              </Alert>
            )}
            {!organizationState.ledger?.editingPausedForStaleView && organizationState.lastOutcome?.status === "confirmed" &&
              <Alert severity="success">Product change confirmed.</Alert>}
            {!organizationState.ledger?.editingPausedForStaleView && organizationState.lastOutcome?.status === "uncertain" &&
              <Alert severity="warning">The earlier Product change remains unconfirmed; the hierarchy has been reloaded.</Alert>}

            {hierarchy.isPending && <Typography>Loading Product hierarchy…</Typography>}
            {hierarchy.isError && (
              <Alert
                severity="warning"
                action={
                  <Button
                    color="inherit"
                    onClick={() => {
                      if (hierarchy.isFetchNextPageError) void hierarchy.fetchNextPage();
                      else void hierarchy.refetch();
                    }}
                    disabled={hierarchy.isFetching}
                  >
                    Retry
                  </Button>
                }
              >
                {readErrorText(hierarchy.error)}
                {pages !== undefined && " Previously loaded hierarchy may be stale."}
              </Alert>
            )}

            {subview === "overview" && (
              <Stack spacing={2.5}>
                <Box sx={{ display: "grid", gridTemplateColumns: { xs: "minmax(0, 1fr)", sm: "132px minmax(0, 1fr)" },
                  columnGap: 2, rowGap: { xs: 0.5, sm: 1 }, overflowWrap: "anywhere" }}>
                  <Typography variant="subtitle2" color="text.secondary">Goal</Typography>
                  <Typography>{productDetails?.goal ?? product.goal ?? "Unavailable"}</Typography>
                  <Typography variant="subtitle2" color="text.secondary">Summary</Typography>
                  <Typography>{productDetails?.summary ?? product.summary ?? "Unavailable"}</Typography>
                </Box>
                <Stack direction="row" alignItems="center" justifyContent="space-between" gap={1} useFlexGap flexWrap="wrap" sx={{
                  px: 2, py: 1.5, bgcolor: "background.paper", border: 1, borderColor: "divider", borderRadius: "8px",
                }}>
                  <Typography variant="body2" color="text.secondary">Manage the audiences your Stories are written for.</Typography>
                  <Button variant="outlined" onClick={openPersonas}>Personas</Button>
                </Stack>
                <Box sx={{ border: 1, borderColor: "divider", borderRadius: "8px", bgcolor: "background.paper" }}>
                  <Stack direction="row" alignItems="center" justifyContent="space-between" gap={1} useFlexGap flexWrap="wrap"
                    sx={{ bgcolor: "action.hover", px: 2, py: 1.25, borderRadius: "8px 8px 0 0" }}>
                    <Typography variant="h6">Initiatives</Typography>
                    <Stack direction="row" gap={1} useFlexGap flexWrap="wrap">
                      <Button size="small" disabled={activeProductId === null || productCreateTarget("product", activeProductId) === null}
                        onClick={() => { if (activeProductId !== null) contextualCreate("product", activeProductId); }}>Add Initiative</Button>
                      <Button size="small" variant="outlined" onClick={openProductPrioritization}>Prioritization</Button>
                    </Stack>
                  </Stack>
                  {pages !== undefined && initiatives.length === 0 && (
                    <Typography sx={{ p: 2 }}>No Initiatives in the loaded items.</Typography>
                  )}
                  {initiatives.map((initiative) => (
                    <Stack key={itemKey(initiative)} direction={{ xs: "column", sm: "row" }}
                      alignItems={{ xs: "stretch", sm: "center" }} gap={1.5}
                      sx={{ borderTop: 1, borderColor: "divider", px: 2, py: 1.25 }}>
                      <Box sx={{ flex: "1 1 auto", minWidth: 0, borderLeft: "3px solid", borderColor: "primary.main",
                        pl: 1.25, "& .MuiCard-root": { borderColor: "transparent" } }}>
                        {renderCard(initiative)}
                      </Box>
                      <Button size="small" variant="outlined" onClick={() => openStoryboard(initiative)}
                        sx={{ alignSelf: { xs: "flex-start", sm: "center" }, flexShrink: 0 }}>
                        Open Storyboard
                      </Button>
                    </Stack>
                  ))}
                </Box>
              </Stack>
            )}

            {subview === "prioritization" && (
              <Stack spacing={1}>
                <Stack direction="row" alignItems="center" justifyContent="space-between">
                  <Typography variant="h6">Prioritization</Typography>
                  <Button onClick={openSubviewMenu}>Options</Button>
                </Stack>
                {priorityDone && (
                  <Button
                    onClick={() => setPriorityDone(false)}
                    sx={{ alignSelf: "flex-end" }}
                  >
                    Hide Done
                  </Button>
                )}
                {pages !== undefined && (
                  <Box sx={{ overflow: "auto", maxHeight: "76vh", border: 1, borderColor: "divider", borderRadius: "8px" }}>
                    <Box sx={{ minWidth: 136 + visiblePriorityHorizons.length * 164,
                      "--priority-columns": `136px repeat(${visiblePriorityHorizons.length}, minmax(164px, 1fr))` }}>
                      <Box sx={{ display: "grid", gridTemplateColumns: "var(--priority-columns)", position: "sticky", top: 0, zIndex: 1 }}>
                        <Typography variant="subtitle2" sx={{ px: 1.25, py: 1.5, bgcolor: "#eceef4" }}>Initiatives</Typography>
                        {visiblePriorityHorizons.map((horizon) => (
                          <Typography key={horizon} variant="subtitle2" sx={{ px: 1.25, py: 1.5,
                            bgcolor: productHorizonTone[horizon].surface, borderLeft: 1,
                            borderColor: productHorizonTone[horizon].edge }}>{horizonLabels[horizon]}</Typography>
                        ))}
                      </Box>
                      {initiatives.map((initiative) => (
                        <Box
                          key={itemKey(initiative)}
                          sx={{
                            display: "grid",
                            gridTemplateColumns: "var(--priority-columns)",
                            borderTop: 1,
                            borderColor: "divider",
                          }}
                        >
                          <Box sx={{ p: 0.75, bgcolor: "background.paper", minWidth: 0 }}>
                            {renderCard(initiative)}
                            <Stack direction="row">
                              {(["up", "down"] as const).map((direction) => {
                                const index = initiatives.findIndex((item) => item.id === initiative.id);
                                const sibling = initiatives[index + (direction === "up" ? -1 : 1)];
                                return <Button key={direction} size="small" aria-label={`Move ${itemLabel(initiative)} ${direction}`}
                                  disabled={sibling === undefined || organizationState.lanePending ||
                                    (organizationState.ledger?.pendingMoves.length ?? 0) > 0 ||
                                    !canRank(initiative) || !canRank(sibling)}
                                  onClick={() => orderInitiative(initiative, direction)}>{direction === "up" ? "↑" : "↓"}</Button>;
                              })}
                            </Stack>
                            <Button size="small" onClick={() => openStoryboard(initiative)}>
                              Storyboard
                            </Button>
                          </Box>
                          {visiblePriorityHorizons.map((horizon) => (
                            <Box
                              key={horizon}
                              component="section"
                              aria-label={`${itemLabel(initiative)} ${horizonLabels[horizon]}`}
                              sx={{
                                p: 1,
                                bgcolor: `color-mix(in srgb, ${productHorizonTone[horizon].surface} 45%, white)`,
                                borderLeft: 1,
                                borderColor: productHorizonTone[horizon].edge,
                              }}
                            >
                              {horizon !== "done" && <Box sx={{ textAlign: "right" }}>
                                <Button size="small" disabled={productCreateTarget("initiative", initiative.id, horizon) === null}
                                  onClick={() => contextualCreate("initiative", initiative.id, horizon)}>Add Epic</Button>
                              </Box>}
                              <PlacementCell objectType="epic" parentId={initiative.id} horizon={horizon} enabled={canDropInto("epic", initiative.id, horizon)}><Stack gap={1}
                                direction="row" useFlexGap flexWrap="wrap" sx={{ "& > div": { width: 140, maxWidth: "100%" } }}>
                                {epics
                                  .filter(
                                    (epic) =>
                                      epic.parentId === initiative.id &&
                                      epic.horizon === horizon,
                                  )
                                  .map(renderCard)}
                              </Stack></PlacementCell>
                            </Box>
                          ))}
                        </Box>
                      ))}
                    </Box>
                  </Box>
                )}
              </Stack>
            )}

            {subview === "storyboard" && (
              <Stack spacing={2}>
                <Stack direction="row" alignItems="center" justifyContent="space-between">
                  <Typography variant="h6">Storyboard</Typography>
                  <Button onClick={openSubviewMenu}>Options</Button>
                </Stack>
                <Stack direction="row" gap={1} useFlexGap flexWrap="wrap"
                  sx={{ "& > .MuiFormControl-root": { flex: "0 1 220px", minWidth: "min(100%, 168px)" } }}>
                <FormControl size="small">
                  <InputLabel id="storyboard-initiative-label">Initiative</InputLabel>
                  <Select
                    labelId="storyboard-initiative-label"
                    label="Initiative"
                    value={
                      initiativeId !== null &&
                      initiatives.some((initiative) => initiative.id === initiativeId)
                        ? initiativeId
                        : ""
                    }
                    onChange={selectStoryboardInitiative}
                  >
                    {initiatives.map((initiative) => (
                      <MenuItem key={initiative.id} value={initiative.id}>
                        {itemLabel(initiative)}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
                <TextField
                  label="Find Stories"
                  value={search}
                  onChange={(event) => findStories(event as React.ChangeEvent<HTMLInputElement>)}
                />
                <FormControl size="small" disabled={!personaReadAllowed || personaList.isFetching || personaList.isError}>
                  <InputLabel id="storyboard-persona-label">Persona</InputLabel>
                  <Select
                    labelId="storyboard-persona-label"
                    label="Persona"
                    value={selectedPersona}
                    onChange={(event: SelectChangeEvent<string>) => setPersonaFilter(event.target.value)}
                  >
                    <MenuItem value="">All personas</MenuItem>
                    {personaChoices?.map((persona) => (
                      <MenuItem key={persona.id} value={persona.id}>
                        {persona.name ?? persona.id}
                      </MenuItem>
                    ))}
                  </Select>
                </FormControl>
                </Stack>
                {(!personaReadAllowed || personaList.isError) && <Typography>Persona choices are unavailable.</Typography>}
                {!personaList.isError && personaChoices?.length === 0 && (
                  <Typography>No Personas available.</Typography>
                )}
                {storyboardHierarchy.isPending && <Typography>Loading Initiative work…</Typography>}
                {storyboardHierarchy.isError && <Alert severity="warning" action={<Button color="inherit"
                  disabled={storyboardHierarchy.isFetching} onClick={() => {
                    if (storyboardHierarchy.isFetchNextPageError) loadMore(); else void storyboardHierarchy.refetch();
                  }}>Retry</Button>}>
                  {readErrorText(storyboardHierarchy.error)}
                  {storyboardHierarchy.data !== undefined && " Previously loaded Initiative work may be stale."}
                </Alert>}
                {storyboardHierarchy.data !== undefined && visibleStories.length === 0 && (
                  <Typography>
                    {storyboardHierarchy.hasNextPage
                      ? "No matching Stories in the loaded items; more work is available."
                      : "No matching Stories in the loaded items."}
                  </Typography>
                )}
                <Box sx={{ display: "flex", overflow: "auto", maxHeight: "70vh", alignItems: "stretch",
                  border: 1, borderColor: "divider", borderRadius: "8px", bgcolor: "background.paper" }}>
                  {storyboardEpics.map((epic) => (
                    <Box
                      key={itemKey(epic)}
                      component="section"
                      aria-label={itemLabel(epic)}
                      sx={{ flex: "0 0 clamp(240px, 26vw, 350px)", minWidth: 0, borderRight: 1, borderColor: "divider",
                        "&:last-child": { borderRight: 0 } }}
                    >
                      <Box sx={{ bgcolor: productHorizonTone[epic.horizon ?? "later"].surface, p: 0.75,
                        borderBottom: 1, borderColor: productHorizonTone[epic.horizon ?? "later"].edge,
                        position: "sticky", top: 0, zIndex: 1,
                        "& .MuiCard-root": { borderColor: "transparent" } }}>
                        {renderCard(epic)}
                      </Box>
                      {visibleStoryHorizons.map((horizon) => (
                        <Box key={horizon} sx={{ p: 1.25, borderBottom: 1, borderColor: "divider",
                          "&:last-child": { borderBottom: 0 } }}>
                          <Typography variant="subtitle2">{horizonLabels[horizon]}</Typography>
                          <Button size="small" disabled={productCreateTarget("epic", epic.id, horizon) === null}
                            onClick={() => contextualCreate("epic", epic.id, horizon)}>Add Story</Button>
                          <PlacementCell objectType="story" parentId={epic.id} horizon={horizon} enabled={canDropInto("story", epic.id, horizon)}><Stack spacing={0.75}>
                            {visibleStories
                              .filter(
                                (story) =>
                                  story.parentId === epic.id && story.horizon === horizon,
                              )
                              .map(renderStory)}
                          </Stack></PlacementCell>
                        </Box>
                      ))}
                      {visibleStories.some(
                        (story) => story.parentId === epic.id && story.horizon === undefined,
                      ) && (
                        <Box sx={{ p: 1.25 }}>
                          <Typography variant="subtitle2">Horizon unavailable</Typography>
                          <Stack spacing={1}>
                            {visibleStories
                              .filter(
                                (story) =>
                                  story.parentId === epic.id && story.horizon === undefined,
                              )
                              .map(renderStory)}
                          </Stack>
                        </Box>
                      )}
                    </Box>
                  ))}
                </Box>
              </Stack>
            )}

            {subview === "personas" && (
              <Stack spacing={1}>
                <Stack direction="row" alignItems="center" justifyContent="space-between">
                  <Typography variant="h6">Personas</Typography>
                  <Stack direction="row" spacing={1}>
                    <Button onClick={addPersona} disabled={!personaProductControl(null) || !personaFields.every(field => personaProductControl(field))}>Add Persona</Button>
                    <Button onClick={returnToOverview}>Overview</Button>
                  </Stack>
                </Stack>
                {personaReadAllowed && personaList.isPending && <Typography>Loading Personas…</Typography>}
                {!personaReadAllowed && <Typography>Persona choices are unavailable.</Typography>}
                {personaReadAllowed && personaList.isError && (
                  <Alert
                    severity="warning"
                    action={
                      <Button
                        color="inherit"
                        disabled={personaList.isFetching}
                        onClick={() => void personaList.refetch()}
                      >
                        Retry
                      </Button>
                    }
                  >
                    {readErrorText(personaList.error)}
                    {personaList.data !== undefined && " Previously loaded Personas may be stale."}
                  </Alert>
                )}
                {personaReadAllowed && personaList.data !== undefined && (
                  personaList.data.personas.length === 0 ? (
                    <Typography>No Personas.</Typography>
                  ) : (
                    personaList.data.personas.map((persona) => (
                      <Button
                        key={persona.id}
                        variant="outlined"
                        onClick={() => openPersona(persona.id)}
                        sx={{ justifyContent: "flex-start" }}
                      >
                        {persona.name ?? persona.id}
                      </Button>
                    ))
                  )
                )}
              </Stack>
            )}

            {subview !== "personas" && (subview === "storyboard" ? storyboardHierarchy.data !== undefined : pages !== undefined) && (
              <Stack direction="row" spacing={1} alignItems="center">
                {(subview === "storyboard" ? storyboardHierarchy.hasNextPage : hierarchy.hasNextPage) && (
                  <>
                    <Typography variant="body2">More Product work is available.</Typography>
                    <Button onClick={loadMore} disabled={subview === "storyboard" ? storyboardHierarchy.isFetching : hierarchy.isFetching}>
                      {(subview === "storyboard" ? storyboardHierarchy.isFetchingNextPage : hierarchy.isFetchingNextPage) ? "Loading…" : "Load more"}
                    </Button>
                  </>
                )}
              </Stack>
            )}
          </>
        )}
      </Stack>

      <Menu
        anchorEl={menu?.anchor ?? null}
        open={menu !== null}
        onClose={closeMenu}
      >
        {menu?.kind === "initiatives" && activeProductId !== null && <MenuItem
          disabled={productCreateTarget("product", activeProductId) === null}
          onClick={() => contextualCreate("product", activeProductId)}>Add Initiative</MenuItem>}
        {menuObject?.objectType === "story" && <MenuItem disabled={productCreateTarget("story", menuObject.id) === null}
          onClick={() => contextualCreate("story", menuObject.id)}>Add Task</MenuItem>}
        {(menu?.kind === "initiatives" || menu?.kind === "storyboard") && (
          <MenuItem
            onClick={() => {
              setMenu(null);
              toggleDoneVisibility();
            }}
          >
            {showDone ? "Hide Done" : "Show Done"}
          </MenuItem>
        )}
        {menu?.kind === "storyboard" && (
          <MenuItem onClick={openProductPrioritization}>Product Prioritization</MenuItem>
        )}
        {menu?.kind === "storyboard" && initiativeId !== null && <MenuItem
          disabled={productCreateTarget("initiative", initiativeId, "now") === null}
          onClick={() => contextualCreate("initiative", initiativeId, "now")}>Add Epic</MenuItem>}
        {menu?.kind === "object" && (
          <MenuItem
            onClick={() => {
              const object = menu.object;
              setMenu(null);
              inspect(object);
            }}
          >
            Inspect
          </MenuItem>
        )}
        {menu?.kind === "object" && menu.object.objectType === "initiative" && (
          <MenuItem
            onClick={() => {
              const object = menu.object;
              setMenu(null);
              openStoryboard(object);
            }}
          >
            Storyboard
          </MenuItem>
        )}
        {menuObject?.objectType === "story" && menuObject.proposal != null && (
          <MenuItem disabled={proposalMutation === null || menuObject.proposal.eligible !== true ||
            !currentAction(menuObject, actionIds?.removeProposal) ||
            proposalGuardStatus(proposalLedger, context.workspaceId, menuObject.id) !== null ||
            preparingProposals.current.has(menuObject.id)} onClick={() => {
              setMenu(null);
              removeProposal(menuObject);
            }}>Remove proposal</MenuItem>
        )}
        {menuObject?.objectType === "story" &&
          proposalGuardStatus(proposalLedger, context.workspaceId, menuObject.id) === "uncertain" && (
          [<MenuItem key="check-proposal" onClick={() => { setMenu(null); recoverProposal(menuObject.id); }}>
            Check proposal outcome</MenuItem>,
          <MenuItem key="retry-proposal" onClick={() => { setMenu(null); retryProposal(menuObject.id); }}>
            Retry proposal</MenuItem>]
        )}
        {menuObject !== undefined && (menuObject.objectType === "epic" || menuObject.objectType === "story") && (
          <MenuItem disabled={!canMove(menuObject)} onClick={() => {
            if (menuObject.parentId === undefined || menuObject.horizon === undefined ||
                (menuObject.objectType !== "epic" && menuObject.objectType !== "story")) return;
            setMoveDraft({ objectType: menuObject.objectType, objectId: menuObject.id,
              parentId: menuObject.parentId, horizon: menuObject.horizon });
            setMenu(null);
          }}>Move or reprioritize</MenuItem>
        )}
        {menuObject !== undefined && menuObject.objectType !== "initiative" && (
          <MenuItem disabled={(menuObject.objectType !== "task" && menuObject.horizon !== "now") ||
            !currentAction(menuObject, actionIds?.handoff[menuObject.objectType]) ||
            (menuObject.objectType === "story" && proposalGuardStatus(proposalLedger, context.workspaceId, menuObject.id) !== null)}
            onClick={() => openHandoff(menuObject)}>Send to Outline</MenuItem>
        )}
      </Menu>

      <Dialog open={moveDraft !== null} onClose={() => setMoveDraft(null)} fullWidth maxWidth="sm" aria-labelledby="product-move-title">
        <DialogTitle id="product-move-title">Move or reprioritize</DialogTitle>
        {moveDraft !== null && <DialogContent dividers><Stack spacing={2}>
          <Typography>Move {itemLabel(items.find((item) => item.id === moveDraft.objectId && item.objectType === moveDraft.objectType) ??
            { id: moveDraft.objectId, actorId: context.actorId, workspaceId: context.workspaceId,
              objectType: moveDraft.objectType, revision: 0, controls: [] })}</Typography>
          <FormControl fullWidth><InputLabel id="product-move-parent">Destination</InputLabel>
            <Select labelId="product-move-parent" label="Destination" value={moveDraft.parentId}
              onChange={(event: SelectChangeEvent<string>) => setMoveDraft({ ...moveDraft, parentId: event.target.value })}>
              {(moveDraft.objectType === "epic" ? initiatives : epics).filter((parent) =>
                currentAction(parent, productOrganizationActions.moveDestination)).map((parent) =>
                <MenuItem key={parent.id} value={parent.id} disabled={!items.some((item) =>
                  item.id === moveDraft.objectId && item.objectType === moveDraft.objectType &&
                  (item.parentId === parent.id || currentAction(item, productOrganizationActions.moveSource,
                    item.objectType === "epic" ? "initiativeId" : "epicId")))}>{itemLabel(parent)}</MenuItem>)}
            </Select>
          </FormControl>
          <FormControl fullWidth><InputLabel id="product-move-horizon">Horizon</InputLabel>
            <Select labelId="product-move-horizon" label="Horizon" value={moveDraft.horizon}
              onChange={(event: SelectChangeEvent<string>) => {
                const horizon = horizons.find((value) => value === event.target.value);
                if (horizon !== undefined) setMoveDraft({ ...moveDraft, horizon });
              }}>{horizons.map((horizon) => <MenuItem key={horizon} value={horizon} disabled={!items.some((item) =>
                item.id === moveDraft.objectId && item.objectType === moveDraft.objectType &&
                (item.horizon === horizon || currentAction(item, productOrganizationActions.moveSource, "horizon")))}>{horizonLabels[horizon]}</MenuItem>)}</Select>
          </FormControl>
        </Stack></DialogContent>}
        <DialogActions><Button onClick={() => setMoveDraft(null)}>Cancel</Button>
          <Button disabled={moveDraft === null || !items.some((item) => item.id === moveDraft.objectId &&
            item.objectType === moveDraft.objectType && canPlace(item, moveDraft.parentId, moveDraft.horizon)) || !items.some((item) => item.id === moveDraft.parentId &&
              item.objectType === (moveDraft.objectType === "epic" ? "initiative" : "epic") &&
              currentAction(item, productOrganizationActions.moveDestination))}
            onClick={() => {
              if (moveDraft !== null && sendMove([moveDraft.objectId], { kind: "cell", objectType: moveDraft.objectType,
                parentId: moveDraft.parentId, horizon: moveDraft.horizon, beforeObjectId: null }, [moveDraft.objectId])) setMoveDraft(null);
            }}>Move to bottom</Button>
        </DialogActions>
      </Dialog>

      <Dialog open={handoffSource !== null} onClose={() => { if (!handoffSubmitting) setHandoffSource(null); }}
        fullWidth maxWidth="sm" aria-labelledby="product-handoff-title">
        <DialogTitle id="product-handoff-title">Send to Outline</DialogTitle>
        <DialogContent dividers>
          <Stack spacing={2}>
            <Typography>Source: {handoffSource === null ? "" : itemLabel(handoffSource)}</Typography>
            {proposalFeedback !== null && <Alert severity="warning">{proposalFeedback}</Alert>}
            {handoffSource?.objectType === "task"
              ? <Typography>Hand off this Task to an eligible person in its current Sprint.</Typography>
              : <Typography>Proposals do not admit work to a Sprint. Admission is a separate action.</Typography>}
            {!handoffIsCurrent && <Alert severity="warning">The source or its permission is no longer current. Close and reopen this dialog.</Alert>}
            {handoffProjects.isPending && <Typography>Loading Projects…</Typography>}
            {handoffProjects.isError && <Alert severity="warning" action={<Button color="inherit" onClick={() => void handoffProjects.refetch()}>Retry</Button>}>{readErrorText(handoffProjects.error)}</Alert>}
            {!handoffProjects.isError && handoffProjects.data?.complete === false && <Alert severity="warning">Project choices are incomplete.</Alert>}
            {!handoffProjects.isError && handoffProjects.data?.complete === true &&
              handoffProjects.data.projects.filter((project) => project.eligible).length === 0 && <Typography>No eligible Projects.</Typography>}
            <FormControl fullWidth disabled={handoffSubmitting || !handoffIsCurrent || handoffProjects.isFetching || handoffProjects.isError || handoffProjects.data?.complete !== true}>
              <InputLabel id="product-handoff-project">Project</InputLabel>
              <Select labelId="product-handoff-project" label="Project" value={handoffProjectId}
                onChange={(event: SelectChangeEvent<string>) => { setHandoffProjectId(event.target.value); setHandoffSprintId(""); setHandoffRecipientId(""); }}>
                <MenuItem value="">Select a Project</MenuItem>
                {handoffProjects.data?.projects.filter((project) => project.eligible).map((project) =>
                  <MenuItem key={project.projectId} value={project.projectId}>{project.name ?? project.projectId}</MenuItem>)}
              </Select>
            </FormControl>
            {handoffProjectId !== "" && handoffSprints.isPending && <Typography>Loading Sprints…</Typography>}
            {handoffProjectId !== "" && handoffSprints.isError && <Alert severity="warning" action={<Button color="inherit" onClick={() => {
              if (handoffSprints.isFetchNextPageError) void handoffSprints.fetchNextPage();
              else void handoffSprints.refetch();
            }}>Retry</Button>}>{readErrorText(handoffSprints.error)}</Alert>}
            <FormControl fullWidth disabled={handoffSubmitting || !handoffIsCurrent || handoffProjectId === "" || handoffSprints.isFetching || handoffSprints.isError}>
              <InputLabel id="product-handoff-sprint">Sprint</InputLabel>
              <Select labelId="product-handoff-sprint" label="Sprint" value={handoffSprintId}
                onChange={(event: SelectChangeEvent<string>) => { setHandoffSprintId(event.target.value); setHandoffRecipientId(""); }}>
                <MenuItem value="">Select a Sprint</MenuItem>
                {sprintChoices.filter((sprint) => sprint.eligible).map((sprint) =>
                  <MenuItem key={sprint.id} value={sprint.id}>{sprint.name ?? sprint.id}</MenuItem>)}
              </Select>
            </FormControl>
            {handoffSprints.hasNextPage && <Button disabled={handoffSprints.isFetching} onClick={() => void handoffSprints.fetchNextPage()}>Load more Sprints</Button>}
            {handoffProjectId !== "" && sprintPagesComplete && sprintChoices.every((sprint) => !sprint.eligible) && <Typography>No eligible Sprints.</Typography>}
            {handoffSource?.objectType === "task" && handoffSprintId !== "" && (
              <>
                {taskHandoff.isFetching && <Typography role="status">Loading Task and eligible recipients…</Typography>}
                {taskHandoff.isError && <Alert severity="warning" action={<Button color="inherit" onClick={() => void taskHandoff.refetch()}>Retry</Button>}>{readErrorText(taskHandoff.error)}</Alert>}
                {taskHandoff.data !== undefined && !taskHandoff.isFetching && !taskHandoff.isError && taskHandoff.data.choices.recipients.length === 0 && <Typography>No eligible recipients.</Typography>}
                {taskHandoffGuarded && <Alert severity="warning">A Task handoff is pending or awaiting resolution.</Alert>}
                <FormControl fullWidth disabled={handoffSubmitting || taskHandoff.data === undefined || taskHandoff.isFetching || taskHandoff.isError || taskHandoffGuarded}>
                  <InputLabel id="task-handoff-recipient">Recipient</InputLabel>
                  <Select labelId="task-handoff-recipient" label="Recipient" value={handoffRecipientId}
                    onChange={(event: SelectChangeEvent<string>) => setHandoffRecipientId(event.target.value)}>
                    <MenuItem value="">Select a recipient</MenuItem>
                    {taskHandoff.data?.choices.recipients.map(recipient => <MenuItem key={recipient.accountId} value={recipient.accountId}>{recipient.label ?? recipient.accountId}</MenuItem>)}
                  </Select>
                </FormControl>
                <TextField label="Reason" value={handoffReason} onChange={event => setHandoffReason(event.target.value)} disabled={handoffSubmitting || taskHandoffGuarded} />
              </>
            )}
            {handoffSource?.objectType === "epic" && handoffSprintId !== "" && (
              <>
                {affectedStories.isPending && <Typography>Loading affected Stories…</Typography>}
                {affectedStories.isError && <Alert severity="warning" action={<Button color="inherit" onClick={() => {
                  if (affectedStories.isFetchNextPageError) void affectedStories.fetchNextPage();
                  else void affectedStories.refetch();
                }}>Retry</Button>}>{readErrorText(affectedStories.error)}</Alert>}
                {affectedStories.hasNextPage && <Button disabled={affectedStories.isFetching} onClick={() => void affectedStories.fetchNextPage()}>Load more affected Stories</Button>}
                {epicPagesComplete && epicStories.every((story) => story.eligible !== null) && eligibleEpicStories.length === 0 &&
                  <Typography>No eligible Stories.</Typography>}
                {epicPagesComplete && !epicEvidenceComplete &&
                  !(epicStories.every((story) => story.eligible !== null) && eligibleEpicStories.length === 0) &&
                  <Alert severity="warning">The complete eligible Story set is unavailable.</Alert>}
              </>
            )}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={handoffSubmitting} onClick={() => setHandoffSource(null)}>Cancel</Button>
          <Button disabled={!handoffReady} onClick={submitHandoff}>{handoffSource?.objectType === "task" ? "Hand off Task" : "Propose"}</Button>
        </DialogActions>
      </Dialog>

      <Dialog
        open={personaId !== null || personaDraft?.kind === "create"}
        onClose={() => guardPersonaDraft(() => setPersonaId(null))}
        fullWidth
        maxWidth="sm"
        aria-labelledby="product-persona-title"
      >
        <DialogTitle id="product-persona-title">
          {personaDraft?.kind === "create" ? "Add Persona" : personaDetail.data?.name ?? personaId}
        </DialogTitle>
        <DialogContent dividers>
          {personaId !== null && personaDetail.isPending && <Typography>Loading Persona…</Typography>}
          {personaId !== null && personaDetail.isError && (
            <Alert
              severity="warning"
              action={
                <Button
                  color="inherit"
                  disabled={personaDetail.isFetching}
                  onClick={() => void personaDetail.refetch()}
                >
                  Retry
                </Button>
              }
            >
              {readErrorText(personaDetail.error)}
              {personaDetail.data !== undefined && " Previously loaded details may be stale."}
            </Alert>
          )}
          {personaFeedback !== null && <Alert severity={personaUncertain ? "warning" : "info"}>{personaFeedback}</Alert>}
          {personaDraft !== null && (
            <Box component="form" id="persona-edit-form" onSubmit={event => { void personaForm.handleSubmit(personaSave)(event); }}>
              <Stack spacing={1}>
                {personaFields.filter(field => personaDraft.kind === "create" || Object.hasOwn(personaDraft.initial, field)).map(field => {
                  const permitted = personaDraft.kind === "create" ? personaProductControl(field) :
                    personaDetail.data !== undefined && personaControl(personaDetail.data, field);
                  return <Controller key={field} control={personaForm.control} name={field} render={({ field: input }) =>
                    <TextField {...input} label={field === "attributes" ? "Attributes (JSON object)" : field === "name" ? "Name" : "Description"}
                      value={input.value ?? ""} fullWidth multiline={field !== "name"} minRows={field === "attributes" ? 3 : undefined}
                      disabled={!permitted || personaPending || personaUncertain || !personaProductControl(null) ||
                        personaDraft.kind === "edit" && !personaDetailCurrent()} />} />;
                })}
              </Stack>
            </Box>
          )}
          {personaDraft === null && personaDetail.data !== undefined && (
            <Stack spacing={1}>
              {personaDetail.data.description !== undefined && (
                <Typography>{personaDetail.data.description}</Typography>
              )}
              {personaDetail.data.attributes !== undefined && (
                <Box component="dl">
                  {Object.entries(personaDetail.data.attributes).map(([key, value]) => (
                    <Box key={key}>
                      <Typography component="dt" variant="subtitle2">
                        {key}
                      </Typography>
                      <Typography component="dd" sx={{ ml: 0, whiteSpace: "pre-wrap" }}>
                        {JSON.stringify(value)}
                      </Typography>
                    </Box>
                  ))}
                </Box>
              )}
            </Stack>
          )}
        </DialogContent>
        <DialogActions>
          {personaDraft === null && personaDetail.data !== undefined && <Button onClick={editPersona}
            disabled={!personaDetailCurrent() || personaDetail.isFetching || personaDetail.isError || !personaProductControl(null) || !personaControl(personaDetail.data, null)}>Edit</Button>}
          {personaDraft !== null && <Button type="submit" form="persona-edit-form" disabled={personaPending || personaUncertain || !personaProductControl(null) || personaDraft.kind === "edit" && !personaDetailCurrent()}>
            {personaPending ? "Saving…" : "Save"}</Button>}
          <Button onClick={() => guardPersonaDraft(() => setPersonaId(null))}>Close</Button>
        </DialogActions>
      </Dialog>
      <Dialog open={personaDiscard} onClose={() => { personaAfterDiscard.current = null; setPersonaDiscard(false); }} aria-labelledby="persona-discard-title">
        <DialogTitle id="persona-discard-title">Discard Persona draft?</DialogTitle>
        <DialogContent>The changes have not been saved.</DialogContent>
        <DialogActions><Button onClick={() => { personaAfterDiscard.current = null; setPersonaDiscard(false); }}>Stay</Button>
          <Button onClick={() => { const next = personaAfterDiscard.current; personaAfterDiscard.current = null; setPersonaDiscard(false);
            personaDraftRef.current = null; setPersonaDraft(null); personaForm.reset(); next?.(); }}>Discard</Button></DialogActions>
      </Dialog>

      <SharedObjectPopup ref={popupRef} onClose={afterPopupClose} />
    </Box>
    <DragOverlay>{dragIds.length > 0 ? <Card sx={{ p: 1 }}>
      {dragIds.length === 1 ? (items.find((item) => item.id === dragIds[0])?.title ?? dragIds[0]) : `${dragIds.length} selected items`}
    </Card> : null}</DragOverlay>
    </DndContext>
  );
}

/*  */
