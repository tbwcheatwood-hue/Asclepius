// React binding for the workspace store. Kept apart from workspace.ts so the
// math worker can import the store without pulling React into its bundle.

import { useSyncExternalStore } from "react";
import { getWorkspace, subscribeWorkspace, type WorkspaceState } from "./workspace";

export function useWorkspace(): WorkspaceState {
  return useSyncExternalStore(subscribeWorkspace, getWorkspace, getWorkspace);
}
