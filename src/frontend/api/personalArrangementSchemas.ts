import type { TaskWorkflowBrowserCategory } from "../models/browserCategories";

export interface PersonalArrangementTransportRequest {
  collapsedColumns: readonly TaskWorkflowBrowserCategory[];
  // -1 creates only when absent; a nonnegative integer updates that revision.
  revision: number;
}

export interface PersonalArrangementTransportResponse {
  workspaceId: string;
  accountId: string;
  personalContext: string;
  collapsedColumns: readonly TaskWorkflowBrowserCategory[];
  // GET uses -1 for a confirmed absent record; stored revisions start at 0.
  revision: number;
}
