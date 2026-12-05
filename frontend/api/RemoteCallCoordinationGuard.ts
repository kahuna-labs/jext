export class RemoteCallCoordinationGuard {
  private readonly activeCycles = new Map<string, Map<string, symbol>>();

  /**
   * Acquires a marker for an automatic dispatch cycle. The caller must release
   * it when that cycle settles. Explicit actions and recovery bypass this guard.
   *
   * Both identifiers must be stable, non-secret correlation values.
   */
  tryBeginAutomatic(
    contextId: string,
    requestIdentity: string,
  ): (() => void) | null {
    let cycles = this.activeCycles.get(contextId);
    if (cycles === undefined) {
      cycles = new Map<string, symbol>();
      this.activeCycles.set(contextId, cycles);
    }

    if (cycles.has(requestIdentity)) {
      return null;
    }

    const marker = Symbol();
    cycles.set(requestIdentity, marker);

    return () => {
      const currentCycles = this.activeCycles.get(contextId);
      if (
        currentCycles === undefined ||
        currentCycles.get(requestIdentity) !== marker
      ) {
        return;
      }

      currentCycles.delete(requestIdentity);
      if (currentCycles.size === 0) {
        this.activeCycles.delete(contextId);
      }
    };
  }

  /**
   * Runs an automatic cycle and releases its marker on settlement. A null
   * return means the equivalent cycle was suppressed, not that it succeeded.
   */
  dispatchAutomatic<T>(
    contextId: string,
    requestIdentity: string,
    dispatch: () => Promise<T>,
    signal?: AbortSignal,
  ): Promise<T> | null {
    const release = this.tryBeginAutomatic(contextId, requestIdentity);
    if (release === null) {
      return null;
    }

    const onAbort = () => release();
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) release();
    const cleanup = () => {
      signal?.removeEventListener("abort", onAbort);
      release();
    };
    try {
      return dispatch().finally(cleanup);
    } catch (error) {
      cleanup();
      throw error;
    }
  }

  /** Clears a cycle when an independent stimulus supersedes it. */
  clearAutomaticCycle(contextId: string, requestIdentity: string): void {
    const cycles = this.activeCycles.get(contextId);
    if (cycles === undefined) {
      return;
    }

    cycles.delete(requestIdentity);
    if (cycles.size === 0) {
      this.activeCycles.delete(contextId);
    }
  }

  /** Clears markers belonging to a replaced or disposed context. */
  clearContext(contextId: string): void {
    this.activeCycles.delete(contextId);
  }
}
