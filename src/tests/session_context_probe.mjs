// Test-only instrumentation: mount the real entry and observe its owners' cleanup.
import "../frontend/main.tsx";
import { sessionCoordinatorBindingStore } from "../frontend/contracts/dependencyInjection";
import { AccessContextCoordinator } from "../frontend/coordinators/AccessContextCoordinator";
import { RemoteCallCoordinationGuard } from "../frontend/api/RemoteCallCoordinationGuard";
import { ProposalMutation } from "../frontend/mutations/ProposalMutation";
import { TaskExecutionMutation } from "../frontend/mutations/TaskExecutionMutation";
import { CollaborationMutation } from "../frontend/mutations/CollaborationMutation";
import { StoryMembershipMutation } from "../frontend/mutations/StoryMembershipMutation";
import { queryClient } from "../frontend/queries/QueryClient";
import { UseWorkspaceUiStore } from "../frontend/state/useWorkspaceUiStore";

const identities = new WeakMap();
let nextId = 0;
const id = value => {
  if (!identities.has(value)) identities.set(value, ++nextId);
  return identities.get(value);
};
window.contextProbe = { bindings: [], disposals: [], clearedGuards: [] };
window.liveProbe = { queryClient, UseWorkspaceUiStore };
sessionCoordinatorBindingStore.subscribe(() => {
  const binding = sessionCoordinatorBindingStore.getSnapshot();
  if (binding !== null) window.contextProbe.bindings.push({ ...binding.session, coordinator: id(binding.coordinator) });
});
for (const [name, owner] of [
  ["coordinator", AccessContextCoordinator], ["proposal", ProposalMutation],
  ["execution", TaskExecutionMutation], ["collaboration", CollaborationMutation],
  ["membership", StoryMembershipMutation],
]) {
  const original = owner.prototype.dispose;
  owner.prototype.dispose = function (...args) {
    window.contextProbe.disposals.push({ name, id: id(this) });
    return original.apply(this, args);
  };
}
const clear = RemoteCallCoordinationGuard.prototype.clearContext;
RemoteCallCoordinationGuard.prototype.clearContext = function (contextId) {
  window.contextProbe.clearedGuards.push(contextId);
  return clear.call(this, contextId);
};
