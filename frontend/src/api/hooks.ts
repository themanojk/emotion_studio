import { useQuery } from "@tanstack/react-query";

import { api } from "./client";
import type { components } from "./schema";

export type DatasetStats = components["schemas"]["DatasetStats"];
export type Source = components["schemas"]["SourceOut"];

async function unwrap<T>(p: Promise<{ data?: T; error?: unknown }>): Promise<T> {
  const { data, error } = await p;
  if (error !== undefined || data === undefined) {
    const detail = (error as { detail?: string } | undefined)?.detail;
    throw new Error(detail ?? "Request failed");
  }
  return data;
}

export function useStats(project?: string) {
  return useQuery({
    queryKey: ["stats", project],
    queryFn: () => unwrap(api.GET("/api/v1/stats", { params: { query: { project } } })),
  });
}

export function useSources() {
  return useQuery({
    queryKey: ["sources"],
    queryFn: () => unwrap(api.GET("/api/v1/sources")),
  });
}
