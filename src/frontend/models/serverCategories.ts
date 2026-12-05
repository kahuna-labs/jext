export type JsonValue =
  | null
  | boolean
  | number
  | string
  | JsonValue[]
  | { [key: string]: JsonValue };

export const SprintLifecycleServerCategory = {
  DRAFT: "draft",
  PLANNED: "planned",
  ACTIVE: "active",
  COMPLETED: "completed",
  CANCELLED: "cancelled",
} as const;

export type SprintLifecycleServerCategory =
  (typeof SprintLifecycleServerCategory)[keyof typeof SprintLifecycleServerCategory];

export const TaskWorkflowServerCategory = {
  BACKLOG: "backlog",
  IN_PROGRESS: "in_progress",
  REVIEW: "review",
  DONE: "done",
} as const;

export type TaskWorkflowServerCategory =
  (typeof TaskWorkflowServerCategory)[keyof typeof TaskWorkflowServerCategory];

export const ProductHorizonServerCategory = {
  NOW: "now",
  NEXT: "next",
  LATER: "later",
  DONE: "done",
} as const;

export type ProductHorizonServerCategory =
  (typeof ProductHorizonServerCategory)[keyof typeof ProductHorizonServerCategory];

export const WorkMessageFlagServerCategory = {
  BLOCKER: "blocker",
  REASSIGNMENT: "reassignment",
  REVIEW: "review",
} as const;

export type WorkMessageFlagServerCategory =
  (typeof WorkMessageFlagServerCategory)[keyof typeof WorkMessageFlagServerCategory];

export const AccessDecisionServerCategory = {
  ALLOWED: "allowed",
  DENIED: "denied",
  UNAVAILABLE: "unavailable",
} as const;

export type AccessDecisionServerCategory =
  (typeof AccessDecisionServerCategory)[keyof typeof AccessDecisionServerCategory];
