export type SprintLifecycleBrowserCategory =
  | "draft"
  | "planned"
  | "active"
  | "completed"
  | "cancelled";

export type TaskWorkflowBrowserCategory =
  | "backlog"
  | "in_progress"
  | "review"
  | "done";

export type ProductHorizonBrowserCategory = "now" | "next" | "later" | "done";

export type AccessDecisionBrowserCategory = "allowed" | "denied" | "unavailable";

export type SurfacePostureBrowserCategory = "HIDDEN" | "READ_ONLY" | "FULL_ACCESS";

export type BrowserJsonValue =
  | null
  | boolean
  | number
  | string
  | readonly BrowserJsonValue[]
  | { readonly [key: string]: BrowserJsonValue };
