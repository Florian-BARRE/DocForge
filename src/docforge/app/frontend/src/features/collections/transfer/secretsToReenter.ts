// ====== Code Summary ======
// The provider keys a finished import brought in blank. An export bundle never carries a key (each
// one is replaced by a redaction marker), so the import stores it empty and names it in the
// transfer's counts snapshot under `secrets_to_reenter`; the import screen lists them for re-entry.

import type { TransferStatus } from "../../../api/transfers";

/** The labels of the keys to re-enter (`pipeline.<node>.<field>`), empty when there are none. */
export function secretsToReenter(transfer: TransferStatus): string[] {
  const value = transfer.counts?.secrets_to_reenter;
  if (!Array.isArray(value)) return [];
  return value.filter((label): label is string => typeof label === "string");
}
