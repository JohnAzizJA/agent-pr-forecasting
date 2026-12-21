import { useEffect, useState } from "react";

import { fetchHealth, type Health } from "../api";

// Shows whether the backend is reachable, from its health endpoint.
export function BackendStatus() {
  const [health, setHealth] = useState<Health | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    fetchHealth()
      .then(setHealth)
      .catch((reason: unknown) => setError(String(reason)));
  }, []);

  if (error) {
    return <span className="status status-down" title={error}>Backend unreachable</span>;
  }
  if (!health) {
    return <span className="status">Checking backend…</span>;
  }
  if (health.status === "ok") {
    return (
      <span className="status status-ok" title={`AIDev revision ${health.data_revision}`}>
        Backend ok
      </span>
    );
  }
  return (
    <span className="status status-down" title={health.detail}>
      Backend settings missing
    </span>
  );
}
