import type { SprintLifecycleBrowserCategory } from "../models/browserCategories";
import type { DerivedTaskPointTotalBrowserValue } from "../models/browserProjections";

export interface DeliverySprintContextTransportResponse {
  projectId: string;
  // Omitted when undisclosed; null when the value is unavailable.
  projectName?: string | null;
  sprintId: string;
  teamId: string;
  name: string;
  // Omitted when undisclosed; null when the value is unavailable.
  goal?: string | null;
  state: SprintLifecycleBrowserCategory;
  startDate: string;
  endDate: string;
  admittedTaskPoints?: DerivedTaskPointTotalBrowserValue;
}

export interface DeliverySprintChoicesTransportQuery {
  search?: string;
  continuation?: string;
}

export interface DeliverySprintChoicesTransportPage {
  sprints: readonly DeliverySprintContextTransportResponse[];
  continuation: string | null;
}
