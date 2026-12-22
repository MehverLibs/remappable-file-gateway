// SPDX-FileCopyrightText: 2026 Mehver (https://github.com/Mehver)
// SPDX-License-Identifier: BSD-3-Clause AND LicenseRef-MITNC-1.0

import type { HashAlgorithm } from "./api";

/** Session-only hash results owned by the browser queue. */
export interface CachedHashes {
  values: Partial<Record<HashAlgorithm, string>>;
  failures: Partial<Record<HashAlgorithm, string>>;
}

export type HashCache = Map<string, CachedHashes>;
