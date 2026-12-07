export type RepoStatus =
  | "pending"
  | "fetching"
  | "parsing"
  | "embedding"
  | "indexed"
  | "failed";

export type IngestionStage =
  | "fetching"
  | "parsing"
  | "embedding"
  | "indexed"
  | "failed";

export type ReviewStatus = "processing" | "completed" | "failed" | "skipped";

export type ChatRole = "user" | "assistant";

export interface Repository {
  id: string;
  owner: string;
  name: string;
  url: string;
  default_branch: string;
  status: RepoStatus;
  error_message: string | null;
  file_count: number;
  chunk_count: number;
  architecture_mermaid: string | null;
  created_at: string;
  updated_at: string;
}

export interface TreeFileItem {
  file_path: string;
  language: string;
  chunk_count: number;
}

export interface FileContentResponse {
  path: string;
  language: string;
  content: string;
  start: number;
  end: number;
  total_lines: number;
}

export interface SourceCitation {
  id: number;
  file_path: string;
  start_line: number;
  end_line: number;
  symbol_name: string | null;
  language: string;
  rerank_score: number;
}

export interface ChatMessage {
  role: ChatRole;
  content: string;
  id?: string;
}

export interface PRReview {
  id: string;
  repo_id: string;
  pr_number: number;
  head_sha: string;
  pr_title: string;
  pr_url: string;
  status: ReviewStatus;
  review_markdown: string | null;
  github_comment_url: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface IngestionEvent {
  stage: IngestionStage;
  message: string;
  progress: number;
  repo_id: string;
}

export interface HealthResponse {
  status: string;
  environment: string;
  database: boolean;
  embedding_dim: number;
}

export interface RepoCreateRequest {
  url: string;
  github_token?: string | null;
  max_files?: number | null;
}

export interface ChatSource {
  sources?: SourceCitation[];
}

export interface ChatToken {
  text?: string;
  token?: string;
  delta?: string;
}

export interface ChatCitations {
  valid: SourceCitation[];
  invalid: SourceCitation[];
}

export interface ChatDone {
  finish_reason: string;
  answer_chars: number;
}

export interface ChatError {
  message: string;
}

export type ChatStreamEvent =
  | { event: "sources"; data: ChatSource }
  | { event: "token"; data: ChatToken }
  | { event: "citations"; data: ChatCitations }
  | { event: "done"; data: ChatDone }
  | { event: "error"; data: ChatError };

export interface RepoTreeResponse {
  flat: TreeFileItem[];
  tree: unknown;
}

export interface IngestRepoResponse extends Repository {}

export interface ChatStreamRequest {
  question: string;
  history: ChatMessage[];
}
