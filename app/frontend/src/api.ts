// Calls to the backend. Every view story adds its calls here.

export type Health =
  | { status: "ok"; data_revision: string }
  | { status: "config_error"; detail: string };

export async function fetchHealth(): Promise<Health> {
  const response = await fetch("/api/health");
  if (!response.ok) {
    throw new Error(`Backend answered ${response.status}`);
  }
  return (await response.json()) as Health;
}
