"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { useRouter } from "next/navigation";
import {
  ArrowRight,
  Copy,
  File,
  Github,
  ShieldAlert,
  Trash2,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { formatRelativeTime } from "@/lib/utils";
import { api } from "@/lib/api";
import type { Repository } from "@/lib/types";
import IngestionProgress from "@/components/IngestionProgress";
import { AIAvatar } from "@/components/AIAvatar";

const MAX_FILES_OPTIONS = [10, 15, 25, 40] as const;

export default function Page() {
  const router = useRouter();
  const pasteRef = useRef<HTMLInputElement>(null);

  const [url, setUrl] = useState("");
  const [token, setToken] = useState("");
  const [maxFiles, setMaxFiles] = useState(15);
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [ingesting, setIngesting] = useState(false);
  const [ingestRepoId, setIngestRepoId] = useState<string | null>(null);
  const [repos, setRepos] = useState<Repository[]>([]);
  const [reposLoading, setReposLoading] = useState(false);
  const [health, setHealth] = useState<"ok" | "degraded" | "unknown">("unknown");
  const [deleteConfirmId, setDeleteConfirmId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Backend health indicator
  useEffect(() => {
    let t: ReturnType<typeof setInterval>;
    const poll = async () => {
      try {
        const h = await api.checkHealth();
        setHealth(h.status === "ok" && h.database ? "ok" : "degraded");
      } catch {
        setHealth("degraded");
      }
    };
    poll();
    t = setInterval(poll, 5000);
    return () => clearInterval(t);
  }, []);

  const loadRepos = useCallback(async () => {
    setReposLoading(true);
    setError(null);
    try {
      const data = await api.listRepos();
      setRepos(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load repositories");
    } finally {
      setReposLoading(false);
    }
  }, []);

  useEffect(() => {
    loadRepos();
  }, [loadRepos]);

  const handlePaste = async () => {
    try {
      const text = await navigator.clipboard.readText();
      if (pasteRef.current) pasteRef.current.focus();
      if (text.includes("github.com")) setUrl(text.trim());
    } catch {
      /* clipboard access denied */
    }
  };

  const handleIngest = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      const res = await api.ingestRepo(
        url,
        token || undefined,
        maxFiles > 0 ? maxFiles : undefined,
      );
      setIngestRepoId(res.id);
      setIngesting(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Ingestion failed to start");
    }
  };

  const handleDelete = async (id: string) => {
    if (!window.confirm("Delete this repository and all its indexed data?")) {
      return;
    }
    setDeleteConfirmId(id);
    try {
      await api.deleteRepo(id);
      setRepos((prev) => prev.filter((r) => r.id !== id));
    } catch (e) {
      setError(e instanceof Error ? e.message : "Delete failed");
    } finally {
      setDeleteConfirmId(null);
    }
  };

  const statusVariant = (s: Repository["status"]) => {
    switch (s) {
      case "indexed":
        return "pill-emerald";
      case "failed":
        return "pill-rose";
      default:
        return "pill-amber";
    }
  };

  return (
    <div className="min-h-screen flex flex-col relative">
      {/* Floating Top Vision Capsule */}
      <nav className="vision-capsule rounded-full max-w-4xl mx-auto mt-4 px-5 py-2.5 flex items-center justify-between gap-3 flex-wrap sm:flex-nowrap shrink-0 z-50">
        <div className="flex items-center gap-2.5 shrink-0">
          <div className="w-7 h-7 rounded-[16px] bg-[#080C16]/90 flex items-center justify-center shadow-[0_0_16px_rgba(56,189,248,0.25)]">
            <AIAvatar size="sm" state="idle" />
          </div>
          <span className="text-base font-semibold text-white tracking-tight italic shrink-0">
            RepoPilot AI
          </span>
        </div>
        <div className="hidden md:flex items-center gap-2.5 px-3 py-1 rounded-full border border-orange-400/35 bg-[#120C08]/80 backdrop-blur-xl text-orange-100 shadow-[inset_0_1px_0_rgba(255,255,255,0.18)]">
          <span className="text-[10px] font-semibold text-orange-100">
            repopilot.ai • Spatial Code Intelligence
          </span>
        </div>
        <div className="flex items-center gap-2">
          <div className="flex items-center gap-2 px-3 py-1.5 rounded-full border border-orange-400/35 bg-[#120C08]/80 backdrop-blur-xl text-orange-100 text-xs shadow-[inset_0_1px_0_rgba(255,255,255,0.18)]">
            <span
              className={cn(
                "w-2 h-2 rounded-full transition-colors",
                health === "ok"
                  ? "bg-orange-400 animate-breathe shadow-[0_0_8px_#FB923C]"
                  : health === "degraded"
                  ? "bg-amber-500"
                  : "bg-rose-500",
              )}
            />
            <span className="text-orange-100 font-medium">
              {health === "ok" ? "Online" : "Degraded"}
            </span>
            <span className="w-1 h-1 rounded-full bg-orange-400/30" />
            <span className="text-orange-200 font-medium">
              {repos.length} repositories
            </span>
          </div>
        </div>
      </nav>

      <main className="flex-1 max-w-5xl mx-auto px-4 sm:px-6 py-12 w-full relative">
        {/* Hero Spatial Glass Window */}
        <section className="mb-12">
          <div className="flex flex-col lg:flex-row lg:items-center gap-8">
            <div className="flex-1">
              <h1 className="text-3xl sm:text-5xl heading-display text-white text-balance mb-6">
                Understand any codebase <span className="heading-serif-accent bg-transparent text-amber-300 drop-shadow-[0_2px_16px_rgba(0,0,0,0.95)]">in seconds.</span>
              </h1>
              <p className="text-lg text-white/75 leading-relaxed mb-8 max-w-lg">
                Hybrid AST RAG + Auto PR Reviewer. Index a GitHub repository,
                then ask questions about its architecture, symbols, and code.
              </p>
            </div>
          </div>

          {/* VisionOS Spatial Glass Ingestion Window */}
          <form
            onSubmit={handleIngest}
            className="vision-window rounded-[28px] p-6 sm:p-8 shadow-xl"
          >
            <div className="flex flex-col sm:flex-row gap-4 items-end">
              <div className="flex-1 min-w-[280px] relative group">
                      <label className="block text-[10px] font-semibold text-white/70 mb-2.5 tracking-widest uppercase">
                        GitHub Repository URL
                      </label>
                <div className="flex">
                  <input
                    ref={pasteRef}
                    type="text"
                    value={url}
                    onChange={(e) => setUrl(e.target.value)}
                    placeholder="https://github.com/owner/repo"
                    className={cn(
                      "flex-1 bg-white/20 border border-white/20 rounded-2xl px-5 py-3.5 text-white placeholder-white/50 focus:outline-none focus-within:border-orange-400/60 focus-within:ring-1 focus-within:ring-orange-400/40 transition-all duration-200 disabled:opacity-60",
                      ingesting && "disabled:pointer-events-none",
                    )}
                    disabled={ingesting}
                  />
                  <button
                    type="button"
                    onClick={handlePaste}
                    disabled={ingesting}
                    className="glass-btn ml-3 p-3.5 rounded-2xl text-white disabled:opacity-60 disabled:pointer-events-none"
                    aria-label="Paste from clipboard"
                  >
                    <Copy className="w-5 h-5" />
                  </button>
                </div>
              </div>

                <details
                  className="bg-[#0C0907]/80 backdrop-blur-xl border border-white/15 rounded-2xl p-4 text-sm vision-pill-green text-white"
                  onToggle={() => setAdvancedOpen(!advancedOpen)}
                  open={advancedOpen}
                >
                <summary className="cursor-pointer flex items-center gap-2 text-white hover:text-white/75 transition-colors font-medium list-none">
                  <span className="transition-transform duration-200">
                    {advancedOpen ? "▲" : "▼"}
                  </span>
                  Repository Options
                </summary>
                  {advancedOpen && (
                    <div className="mt-4 flex flex-col sm:flex-row gap-4 pt-4 border-t border-sky-300/10">
                    <div className="flex-1">
                      <label className="block text-[10px] font-semibold text-white/70 mb-2 tracking-widest uppercase">
                        GitHub Personal Access Token
                      </label>
                      <input
                        type="password"
                        value={token}
                        onChange={(e) => setToken(e.target.value)}
                        placeholder="ghp_… (optional, private repos)"
                        className={cn(
                          "w-full bg-black/50 border border-white/20 rounded-xl px-4 py-2.5 text-white placeholder:text-white/45 focus:outline-none focus-within:border-orange-400/60 focus-within:ring-1 focus-within:ring-orange-400/40 transition-all duration-200 disabled:opacity-60",
                          ingesting && "disabled:pointer-events-none",
                        )}
                        disabled={ingesting}
                      />
                      <p className="mt-1.5 text-[10px] text-white/70">
                        Optional. Required for private repositories.
                      </p>
                    </div>
                    <div className="flex-1">
                      <label className="block text-[10px] font-semibold text-white/70 mb-2 tracking-widest uppercase">
                        Max Files
                      </label>
                      <div className="flex gap-2">
                        {MAX_FILES_OPTIONS.map((opt) => (
                            <button
                              key={opt}
                              type="button"
                              onClick={() => setMaxFiles(opt)}
                              disabled={ingesting}
                  className={cn(
                    "glass-btn px-3 py-1.5 rounded-xl text-xs font-medium border",
                    maxFiles === opt
                      ? "bg-orange-500/35 border-orange-400/60 text-white shadow-[0_0_16px_rgba(249,115,22,0.35)]"
                      : "bg-white/[0.07] border-white/15 text-white/80 hover:bg-white/[0.14]",
                    ingesting && "opacity-60 pointer-events-none",
                  )}
                          >
                            {opt} files
                          </button>
                        ))}
                      </div>
                      <p className="mt-1.5 text-[10px] text-white/70">
                        Defaults to 15 for fast free-tier indexing.
                      </p>
                    </div>
                  </div>
                )}
              </details>

              <button
                type="submit"
                disabled={ingesting || !url.trim()}
                className={cn(
                  "glass-btn vision-btn-white px-8 py-3.5 rounded-2xl font-semibold text-sm tracking-wide flex items-center gap-2 whitespace-nowrap disabled:opacity-50 disabled:pointer-events-none",
                  !url.trim() && "opacity-40",
                )}
              >
                <ArrowRight className="w-4 h-4" />
                {ingesting ? "Indexing…" : "Analyze Repo"}
              </button>
            </div>
          </form>

          {error && (
            <div className="mt-6 vision-window rounded-[28px] p-4 border-rose/30 bg-rose/5 flex items-start gap-3">
              <ShieldAlert className="w-5 h-5 text-rose-500 shrink-0 mt-0.5" />
              <div className="text-sm text-rose-900/90 leading-relaxed">
                {error}
              </div>
            </div>
          )}
        </section>

        {ingesting && ingestRepoId ? (
          <IngestionProgress repoId={ingestRepoId} />
        ) : null}

        {/* Responsive Indexed Codebases Grid */}
        <section className="mt-12">
          <div className="flex items-center justify-between mb-8">
            <div>
            <h2 className="text-xl heading-display text-white tracking-tight">
              Indexed Repositories
            </h2>
            <p className="text-sm text-white/70">
              Click a repository to open its workspace.
            </p>
            </div>
          </div>

          {reposLoading && repos.length === 0 && (
            <div className="vision-window rounded-[28px] p-12 text-center">
              <File className="w-10 h-10 mx-auto text-white/40 mb-4" />
              <p className="text-white/70">Loading repositories…</p>
            </div>
          )}

          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
            {repos.map((repo) => (
              <motion.div
                key={repo.id}
                whileHover={{ y: -6 }}
                className={cn(
                  "vision-window rounded-[28px] p-5 group cursor-pointer transition-all duration-300 border",
                  repo.status === "indexed"
                    ? "border-orange-300/20 hover:border-orange-300/40 hover:shadow-[0_0_24px_rgba(249,115,22,0.08)]"
                    : repo.status === "failed"
                    ? "border-rose/30 hover:border-rose/40"
                    : "border-orange-300/12 hover:border-orange-300/25",
                )}
                onClick={() => router.push(`/workspace/${repo.id}`)}
              >
                <div className="flex items-start justify-between gap-3 mb-3">
                  <div className="flex items-center gap-2">
                    <Github className="w-4 h-4 text-white/40 group-hover:text-orange-400 transition-colors" />
                    <span className="text-sm font-display text-white truncate max-w-[140px]">
                      {repo.owner}/{repo.name}
                    </span>
                  </div>
                  {deleteConfirmId === repo.id ? (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          setDeleteConfirmId(null);
                        }}
                        className="glass-btn p-1.5 text-white/50 rounded-full"
                        aria-label="Cancel delete"
                      >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  ) : (
                      <button
                        onClick={(e) => {
                          e.stopPropagation();
                          handleDelete(repo.id);
                        }}
                        className="glass-btn p-1.5 text-white/30 rounded-full"
                        aria-label="Delete repository"
                        disabled={
                          repo.status === "fetching" ||
                          repo.status === "parsing" ||
                          repo.status === "embedding"
                        }
                      >
                      <Trash2 className="w-4 h-4" />
                    </button>
                  )}
                </div>

                <div className="flex items-center gap-3 mb-3">
                  <span className="px-2 py-0.5 rounded-full text-[10px] mono-badge text-white border vision-pill-green border-orange-300/30">
                    {repo.default_branch}
                  </span>
                  <span
                    className={cn(
                      "px-2 py-0.5 rounded-full text-[10px] font-semibold border",
                      statusVariant(repo.status),
                    )}
                  >
                    {repo.status}
                  </span>
                </div>

                <div className="grid grid-cols-2 gap-3 mb-3">
                  <div className="bg-orange-400/15 rounded-xl p-2.5 vision-pill-green border border-orange-300/25">
                    <div className="text-[10px] text-white/75 uppercase tracking-wider font-semibold">
                      Files
                    </div>
                    <div className="text-sm mono-badge text-white">{repo.file_count}</div>
                  </div>
                  <div className="bg-orange-400/15 rounded-xl p-2.5 vision-pill-green border border-orange-300/25">
                    <div className="text-[10px] text-white/75 uppercase tracking-wider font-semibold">
                      Chunks
                    </div>
                    <div className="text-sm mono-badge text-white">{repo.chunk_count}</div>
                  </div>
                </div>

                <div className="flex items-center justify-between pt-3 border-t border-orange-300/12">
                  <span className="text-[10px] text-white/75 mono-badge">
                    {formatRelativeTime(repo.updated_at)}
                  </span>
                  <ArrowRight className="w-3.5 h-3.5 text-white/40 group-hover:text-orange-400 transition-colors" />
                </div>
              </motion.div>
            ))}

            {repos.length === 0 && !reposLoading && (
              <div className="vision-window rounded-[28px] py-16 text-center col-span-3">
                <div className="w-16 h-16 rounded-full bg-orange-400/15 flex items-center justify-center mx-auto mb-4 border border-orange-300/20">
                  <AIAvatar size="lg" state="idle" className="mx-auto" />
                </div>
                <h3 className="text-lg font-semibold text-white mb-2">
                  No repositories yet
                </h3>
                <p className="text-white/70 max-w-xs mx-auto mb-6">
                  Index a GitHub repository above to get started.
                </p>
              </div>
            )}
          </div>
        </section>
      </main>
    </div>
  );
}
