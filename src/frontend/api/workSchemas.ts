import type {
  BrowserJsonValue,
  ProductHorizonBrowserCategory,
  TaskWorkflowBrowserCategory,
} from "../models/browserCategories";
import type {
  DerivedTaskPointTotalBrowserValue,
  ScopedControlAccessBrowserProjection,
} from "../models/browserProjections";
import type { ProductPersonaTransportProjection } from "./productContracts";

export interface ProductHierarchyFilters {
  horizon?: ProductHorizonBrowserCategory;
  search?: string;
}

export interface ProductHierarchyTransportQuery {
  branchType?: "product" | "initiative" | "epic" | "story" | "task";
  branchId?: string;
  /** JSON-encoded ProductHierarchyFilters. */
  filters?: string;
  pageSize?: number;
  continuation?: string;
}

export interface DeliveryWorkTransportQuery {
  collection: "board_tasks" | "outline_stories";
  continuation?: string;
}

export interface DisclosedWorkProposal {
  proposalId: string;
  storyId: string;
  projectId: string;
  sprintId: string;
  revision: number;
  projectRevision?: number;
  sprintRevision?: number;
  eligible: boolean | null;
}

/** A separately disclosed admitted Story/Sprint association, not a proposal. */
export interface DisclosedStoryAdmission {
  storyId: string;
  projectId?: string;
  sprintId?: string;
}

export interface MembershipRevision {
  resourceType: "story" | "sprint" | "task" | "story_proposal" | "sprint_story_membership" | "sprint_task_membership";
  resourceId: string;
  revision: number;
}

export interface WorkItemTransportProjection {
  productId?: string;
  objectType: "initiative" | "epic" | "story" | "task";
  id: string;
  revision: number;
  parentId?: string;
  workKey?: string;
  title?: string;
  description?: string;
  notes?: string;
  businessValue?: string;
  narrative?: string;
  acceptanceCriteria?: string;
  completionCriteria?: string;
  personaId?: string | null;
  personaChoicesControl?: ScopedControlAccessBrowserProjection;
  defaultProjectId?: string | null;
  productComplete?: boolean;
  epic?: Readonly<{ id: string; workKey?: string; title?: string }>;
  rank?: string | number | null;
  horizon?: ProductHorizonBrowserCategory;
  ownerId?: string | null;
  workflowStatus?: TaskWorkflowBrowserCategory;
  completionPercentage?: number;
  completed?: boolean;
  blocked?: boolean;
  reassignmentPending?: boolean;
  taskPoints?: number | null;
  provisionalStoryPoints?: number | null;
  derivedTaskPoints?: DerivedTaskPointTotalBrowserValue;
  /** Omitted if undisclosed; null is a disclosed absence of a proposal. */
  proposal?: DisclosedWorkProposal | null;
  /** Omitted when admission associations are unavailable or undisclosed. */
  admissions?: readonly DisclosedStoryAdmission[];
  membershipRevisions?: readonly MembershipRevision[];
  controls: readonly ScopedControlAccessBrowserProjection[];
  restrictions?: readonly Readonly<{
    action: string;
    field: string | null;
    relationship: string | null;
    restrictions: readonly string[];
  }>[];
}

export type ProductHierarchyPersona = ProductPersonaTransportProjection;

/** Fields separately disclosed for the Product selected by productId. */
export interface ProductHierarchyProduct {
  revision?: number;
  controls?: readonly ScopedControlAccessBrowserProjection[];
  name?: string;
  goal?: string;
  summary?: string;
}

export interface ProductHierarchyTransportPage {
  actorId: string;
  workspaceId: string;
  productId: string;
  selection: Readonly<{
    branchType: NonNullable<ProductHierarchyTransportQuery["branchType"]> | null;
    branchId: string | null;
    filters: ProductHierarchyFilters;
    pageSize: number;
  }>;
  product?: ProductHierarchyProduct;
  items: readonly WorkItemTransportProjection[];
  personas?: readonly ProductHierarchyPersona[];
  derivedTaskPoints: DerivedTaskPointTotalBrowserValue;
  complete: boolean;
  continuation: string | null;
}

export interface PlanningAvailableWorkQuery {
  projectId?: string;
  initiativeId?: string;
  epicId?: string;
  filters?: string;
  search?: string;
  collection?: string;
  pageSize?: number;
  continuation?: string;
}

export interface PlanningAvailableWorkTransportPage {
  actorId: string;
  workspaceId: string;
  selection: Readonly<{
    projectId: string | null;
    initiativeId: string | null;
    epicId: string | null;
    filters: Readonly<Record<string, BrowserJsonValue>>;
    search: string;
    collection: string | null;
    pageSize: number;
  }>;
  entries: readonly Readonly<{
    item: WorkItemTransportProjection;
    proposalSources?: readonly Readonly<{ projectId: string; control: ScopedControlAccessBrowserProjection; projectControl: ScopedControlAccessBrowserProjection }>[];
    rank?: string | number | null;
    proposal?: DisclosedWorkProposal | null;
  }>[];
  complete: boolean;
  continuation: string | null;
}

export interface DeliveryWorkTransportPage {
  items: readonly WorkItemTransportProjection[];
  continuation: string | null;
  derivedTaskPoints: DerivedTaskPointTotalBrowserValue | null;
}

export interface ProposedWorkTransportQuery { continuation?: string }

export interface ProposedWorkTransportResponse {
  actorId: string;
  workspaceId: string;
  projectId: string;
  sprintId: string;
  items: readonly Readonly<{
    proposalId: string;
    proposalRevision: number;
    storyId: string;
    storyRevision: number;
    projectId: string;
    sprintId: string;
    projectRevision?: number;
    sprintRevision?: number;
    eligible: boolean | null;
    story: WorkItemTransportProjection;
    provisionalPoints?: number | null;
    controls: readonly ScopedControlAccessBrowserProjection[];
    proposalRemoval?: Readonly<{
      productId: string;
      sourceControl: ScopedControlAccessBrowserProjection;
      projectControl: ScopedControlAccessBrowserProjection;
    }>;
  }>[];
  provisionalPoints: number | null;
  unestimatedStoryCount: number | null;
  provisionalTotalComplete: boolean;
  complete: boolean;
  continuation: string | null;
}

export type TaskContentFields = Readonly<{
  title?: string;
  description?: string;
  completionCriteria?: string;
}>;
export type TaskContentTransportRequest = Readonly<{
  fields: TaskContentFields;
  expectedRevision: number;
}>;
export type TaskContentTransportResponse = Readonly<{
  taskId: string;
  projectId: string;
  sprintId: string;
  changedFields: TaskContentFields;
  revision: number;
  activityId: string;
}>;
export type TaskCreateTransportRequest = Readonly<{
  fields: Readonly<{
    workKey: string;
    title: string;
    description: string;
    completionCriteria: string;
  }>;
  expectedStoryRevision: number;
}>;
export type TaskCreateTransportResponse = Readonly<{
  taskId: string;
  storyId: string;
  projectId: string;
  sprintId: string;
  revision: number;
  membership: Readonly<{
    taskId: string;
    storyId: string;
    sprintId: string;
    revision: number;
  }> | null;
}>;
export type TaskEstimateTransportRequest = Readonly<{
  points: number | null;
  expectedRevision: number;
}>;
export type TaskEstimateTransportResponse = Readonly<{
  taskId: string;
  projectId: string;
  sprintId: string;
  points: number | null;
  revision: number;
}>;

export interface ProductPlacementTransportRequest {
  objectIds: readonly string[];
  destinationParentId: string;
  horizon: ProductHorizonBrowserCategory;
  beforeObjectId: string | null;
  // Includes moved objects, destination parent and any before target.
  expectedRevisions: readonly Readonly<{
    objectId: string;
    revision: number;
  }>[];
}

export interface ProductPlacementTransportResponse {
  items: readonly Readonly<{
    id: string;
    parentId: string;
    horizon: ProductHorizonBrowserCategory;
    rank: string | number | null;
    revision: number;
    defaultProjectId?: string | null;
  }>[];
  groups: readonly Readonly<{
    parentId: string;
    horizon: ProductHorizonBrowserCategory;
    role: "source" | "destination" | "source_and_destination";
  }>[];
  activityId: string;
  affectedObjectIds: readonly string[];
}

export interface InitiativeLaneOrderTransportRequest {
  direction: "up" | "down";
  revision: number;
  expectedSibling: Readonly<{ objectId: string; revision: number }>;
}

export interface InitiativeLaneOrderTransportResponse {
  direction: "up" | "down";
  initiatives: readonly Readonly<{
    id: string;
    revision: number;
  }>[];
  activityId: string;
  affectedObjectIds: readonly string[];
}
