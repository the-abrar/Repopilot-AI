import type {
  ChatDone,
  ChatError,
  ChatMessage,
  ChatSource,
  ChatCitations,
  ChatToken,
  FileContentResponse,
  HealthResponse,
  IngestionEvent,
  PRReview,
  Repository,
  RepoTreeResponse,
  SourceCitation,
} from "./types";

const BASE_URL =
  typeof process !== "undefined" && process.env.NEXT_PUBLIC_API_URL
    ? process.env.NEXT_PUBLIC_API_URL
    : "http://localhost:8000";

async function apiFetch<T>(
  input: RequestInfo | URL,
  init?: RequestInit,
): Promise<T> {
  const res = await fetch(input.toString(), {
    cache: "no-store",
    headers: {
      "Content-Type": "application/json",
      Accept: "application/json",
      ...(init?.headers || {}),
    },
    ...init,
  });
  if (!res.ok) {
    const body = await res.text().catch(() => "");
    let detail: string | undefined;
    try {
      detail = JSON.parse(body)?.detail;
    } catch {
      /* ignore */
    }
    const err = new Error(
      detail || `Request failed: ${res.status}`,
    ) as Error & { status?: number; body?: string };
    err.status = res.status;
    err.body = body;
    throw err;
  }
  const text = await res.text();
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export const api = {
  checkHealth: () => apiFetch<HealthResponse>(`${BASE_URL}/health`),
  listRepos: () => apiFetch<Repository[]>(`${BASE_URL}/api/repos`),
  ingestRepo: (
    url: string,
    token?: string | null,
    maxFiles?: number | null,
  ) =>
    apiFetch<Repository>(`${BASE_URL}/api/repos`, {
      method: "POST",
      body: JSON.stringify({
        url,
        github_token: token ?? null,
        max_files: maxFiles ?? null,
      }),
    }),
  getRepo: (id: string) => apiFetch<Repository>(`${BASE_URL}/api/repos/${id}`),
  deleteRepo: (id: string) =>
    apiFetch<void>(`${BASE_URL}/api/repos/${id}`, { method: "DELETE" }),
  getRepoTree: (id: string) =>
    apiFetch<RepoTreeResponse>(`${BASE_URL}/api/repos/${id}/tree`),
  getRepoFile: (id: string, path: string) => {
    const qs = new URLSearchParams({ path }).toString();
    return apiFetch<FileContentResponse>(
      `${BASE_URL}/api/repos/${id}/file?${qs}`,
    );
  },
  getRepoReviews: (id: string) =>
    apiFetch<PRReview[]>(`${BASE_URL}/api/repos/${id}/reviews`),
  triggerWebhook: (payload: any) =>
    apiFetch(`${BASE_URL}/api/webhooks/github`, {
      method: "POST",
      body: JSON.stringify(payload),
    }),
};

export function subscribeIngestionEvents(
  repoId: string,
  onEvent: (event: IngestionEvent) => void,
  onError: (err: unknown) => void,
) {
  const es = new EventSource(`${BASE_URL}/api/repos/${repoId}/status`);

  const handleProgress = (ev: MessageEvent) => {
    try {
      onEvent(JSON.parse(ev.data) as IngestionEvent);
    } catch (e) {
      onError(e);
    }
  };

  es.addEventListener("progress", handleProgress);
  es.onmessage = (ev) => {
    try {
      onEvent(JSON.parse(ev.data) as IngestionEvent);
    } catch (e) {
      onError(e);
    }
  };
  es.onerror = (err) => {
    onError(err);
    es.close();
  };

  return { close: () => es.close() };
}

export interface StreamChatCallbacks {
  onSources?: (sources: SourceCitation[]) => void;
  onToken?: (text: string) => void;
  onCitations?: (citations: { valid?: string[]; invalid?: string[] }) => void;
  onDone?: () => void;
  onError?: (message: string) => void;
}

export async function streamChat(
  repoId: string,
  question: string,
  history: Array<{ role: "user" | "assistant"; content: string }>,
  callbacks: StreamChatCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const baseUrl = (process.env.NEXT_PUBLIC_API_URL !== undefined && process.env.NEXT_PUBLIC_API_URL !== "" ? process.env.NEXT_PUBLIC_API_URL : (typeof window !== "undefined" && window.location.hostname === "localhost" ? "http://localhost:8000" : "")).replace(
    /\/$/,
    "",
  );
  const res = await fetch(`${baseUrl}/api/chat/${repoId}/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    body: JSON.stringify({ question, history }),
    signal,
  });

  if (!res.ok || !res.body) {
    const errText = await res.text().catch(() => `HTTP ${res.status}`);
    callbacks.onError?.(errText || `Request failed (${res.status})`);
    callbacks.onDone?.();
    return;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let currentEvent = "message";
  let doneCalled = false;

  const finish = () => {
    if (!doneCalled) {
      doneCalled = true;
      callbacks.onDone?.();
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");
      const lines = buffer.split("\n");
      buffer = lines.pop() ?? "";

      for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line) {
          currentEvent = "message";
          continue;
        }
        if (line.startsWith(":")) continue;
        if (line.startsWith("event:")) {
          currentEvent = line.slice(6).trim();
          continue;
        }
        if (line.startsWith("data:")) {
          const jsonStr = line.slice(5).trim();
          if (!jsonStr) continue;
          try {
            const payload = JSON.parse(jsonStr);
            if (currentEvent === "sources" && Array.isArray(payload.sources)) {
              callbacks.onSources?.(payload.sources);
            } else if (
              currentEvent === "token" ||
              typeof payload.text === "string"
            ) {
              const tokenText = typeof payload.text === "string" ? payload.text : "";
              if (tokenText) callbacks.onToken?.(tokenText);
            } else if (currentEvent === "citations") {
              callbacks.onCitations?.(payload);
            } else if (currentEvent === "error") {
              callbacks.onError?.(payload.message || "Error generating answer");
            } else if (currentEvent === "done") {
              finish();
            }
          } catch {
            // ignore non-JSON data frames
          }
        }
      }
    }
  } finally {
    finish();
  }
}

