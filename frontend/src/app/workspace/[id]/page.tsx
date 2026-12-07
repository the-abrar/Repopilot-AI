"use client";

import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { useParams, useRouter } from "next/navigation";
import Link from "next/link";
import {
  ArrowLeft,
  Code2,
  Layers,
  GitPullRequest,
  FolderTree,
  MessageSquare,
  Network,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import type { PRReview, Repository } from "@/lib/types";
import FileTreeSidebar from "@/components/FileTreeSidebar";
import ChatInterface from "@/components/ChatInterface";
import PRReviewsPanel from "@/components/PRReviewsPanel";
import dynamic from "next/dynamic";

const CodeCitationViewer = dynamic(
  () => import("@/components/CodeCitationViewer"),
  { ssr: false, loading: () => null },
);

const ArchitectureDiagram = dynamic(
  () => import("@/components/ArchitectureDiagram"),
  { ssr: false, loading: () => null },
);

type Pane = "code" | "architecture" | "reviews";
type MobileView = "chat" | Pane | "files";

interface ActiveFile {
  path: string;
  content: string;
  language: string;
  start?: number;
  end?: number;
  totalLines: number;
}

const PANES: { key: Pane; label: string; icon: ReactNode }[] = [
  { key: "code", label: "Code", icon: <Code2 className="w-4 h-4" /> },
  { key: "architecture", label: "Map", icon: <Layers className="w-4 h-4" /> },
  { key: "reviews", label: "PRs", icon: <GitPullRequest className="w-4 h-4" /> },
];

const RAIL_ICONS: { key: Pane | "chat"; icon: ReactNode }[] = [
  { key: "code", icon: <FolderTree className="w-5 h-5" /> },
  { key: "chat", icon: <MessageSquare className="w-5 h-5" /> },
  { key: "architecture", icon: <Network className="w-5 h-5" /> },
  { key: "reviews", icon: <GitPullRequest className="w-5 h-5" /> },
];

export default function WorkspacePage() {
  const router = useRouter();
  const idParam = useParams<{ id: string }>().id;
  const repoId = typeof idParam === "string" ? idParam : idParam?.[0] ?? "";
  const [repo, setRepo] = useState<Repository | null>(null);
  const [reviews, setReviews] = useState<PRReview[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pane, setPane] = useState<Pane>("code");
  const [mobileView, setMobileView] = useState<MobileView>("chat");
  const [activeFile, setActiveFile] = useState<ActiveFile | null>(null);
  const [viewError, setViewError] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [windowWidth, setWindowWidth] = useState<number | null>(null);

  useEffect(() => {
    if (!idParam) return;
    let cancelled = false;
    setLoading(true);
    (async () => {
      try {
        const [r, rv] = await Promise.all([
          api.getRepo(repoId),
          api.getRepoReviews(repoId),
        ]);
        if (!cancelled) {
          setRepo(r);
          setReviews(rv);
        }
      } catch (e) {
        setError(e instanceof Error ? e.message : "Failed to load workspace");
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [repoId]);

  useEffect(() => {
    const handleResize = () => setWindowWidth(window.innerWidth);
    handleResize();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  const isMobile = windowWidth != null && windowWidth < 768;
  const isTablet = windowWidth != null && windowWidth >= 768 && windowWidth < 1280;

  const openFile = useCallback(
    async (filePath: string) => {
      setPane("code");
      setMobileView("code");
      setViewError(null);
      setActiveFile(null);
      setSidebarOpen(false);
      try {
        const file = await api.getRepoFile(repoId, filePath);
        setActiveFile({
          path: file.path,
          content: file.content,
          language: file.language,
          start: file.start,
          end: file.end,
          totalLines: file.total_lines,
        });
      } catch (e) {
        setViewError(e instanceof Error ? e.message : "Failed to load file");
      }
    },
    [repoId],
  );

  const handleRetry = () => {
    setError(null);
    router.refresh();
  };

  const isIndexed = repo?.status === "indexed";
  const reviewCount = isIndexed ? (reviews?.length ?? 0) : 0;

  if (loading) {
    return (
      <div className="h-screen flex items-center justify-center bg-[#F2F9F5]">
        <div className="flex flex-col items-center gap-3 text-orange-300/60">
          <div className="w-8 h-8 border-4 border-orange-400/30 border-t-orange-400 rounded-full animate-spin" />
          <p className="text-sm">Loading workspace…</p>
        </div>
      </div>
    );
  }

  if (!repo) {
    return (
      <div className="h-screen flex flex-col items-center justify-center bg-[#F2F9F5] p-6 text-center">
        <h2 className="text-lg font-semibold text-white mb-2">
          {error ?? "Workspace not found"}
        </h2>
      <button
        onClick={handleRetry}
        className="glass-btn vision-btn-white px-6 py-2.5 rounded-[20px] font-semibold"
      >
        Try again
      </button>
      <button
        onClick={() => router.push("/")}
        className="glass-btn mt-4 px-4 py-2 rounded-[20px] text-orange-300/80 text-sm"
      >
        Back to repositories
      </button>
      </div>
    );
  }

  const Tab = ({
    tabKey,
    label,
    icon,
    badge,
    active,
    onClick,
  }: {
    tabKey: Pane;
    label: string;
    icon: ReactNode;
    badge?: number;
    active: boolean;
    onClick: () => void;
  }) => (
    <button
      onClick={onClick}
      className={cn(
        "glass-btn flex items-center gap-2 px-2.5 py-1.5 rounded-xl text-xs font-medium border whitespace-nowrap",
          active
            ? "bg-orange-500/30 text-white font-semibold border-transparent shadow-md"
            : "text-white/75 hover:text-white",
      )}
    >
      {icon}
      <span className="hidden sm:inline">{label}</span>
      {badge !== undefined && badge > 0 && (
          <span className="px-1.5 py-0.5 rounded-full text-[10px] font-bold bg-orange-400 text-white shadow-[0_0_12px_rgba(249,115,22,0.6)]">
          {badge}
        </span>
      )}
    </button>
  );

  const renderRightPane = () => (
    <aside
      className={cn(
        "vision-window rounded-[26px] overflow-hidden flex flex-col h-full min-h-0 flex-1 shrink-0",
      )}
    >
      {pane === "code" ? (
        <CodeCitationViewer
          filePath={activeFile?.path ?? null}
          language={activeFile?.language ?? null}
          content={activeFile?.content ?? null}
          highlightStart={activeFile?.start}
          highlightEnd={activeFile?.end}
          totalLines={activeFile?.totalLines ?? null}
        />
      ) : pane === "architecture" ? (
        <ArchitectureDiagram
          mermaidSource={repo.architecture_mermaid ?? null}
          className="h-full"
        />
      ) : (
        <PRReviewsPanel
          repoId={repoId}
          reviews={reviews ?? undefined}
          onSelectCitation={openFile}
          className="h-full"
        />
      )}
    </aside>
  );

  return (
    <div className={cn("h-[100dvh] max-h-[100dvh] overflow-hidden flex flex-col relative", isMobile ? "pb-16" : "")}>
      {/* Floating Top Glass Capsule */}
      <div className={cn(
        "vision-capsule mx-2 sm:mx-4 mt-2 sm:mt-3 px-3 py-2 flex items-center justify-between gap-2 shrink-0 z-50 rounded-full",
      )}>
        <div className="flex items-center gap-2 shrink-0">
          <Link href="/">
            <button className="glass-btn p-1.5 text-white rounded-full" aria-label="Go back to repositories">
              <ArrowLeft className="w-4 h-4" />
            </button>
          </Link>
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-1.5">
              <span className="truncate max-w-[150px] sm:max-w-[260px] text-sm font-display text-white font-semibold tracking-tight">
                {repo.owner}/{repo.name}
              </span>
              <span className="w-1.5 h-1.5 rounded-full bg-orange-400 animate-breathe" />
            </div>
            <div className="hidden sm:inline-flex items-center gap-2">
              <span className="px-2 py-0.5 rounded-full text-[10px] mono-badge vision-pill-green text-white border-orange-300/30 border">
                {repo.default_branch}
              </span>
            </div>
          </div>
        </div>

        <div className="hidden md:flex items-center gap-2">
          {PANES.map((p) => (
            <Tab
              key={p.key}
              tabKey={p.key}
              label={p.label}
              icon={p.icon}
              badge={p.key === "reviews" ? reviewCount : undefined}
              active={pane === p.key}
              onClick={() => setPane(p.key)}
            />
          ))}
        </div>

        <div className="flex items-center gap-2">
          <button
            onClick={() => setSidebarOpen(true)}
            className="glass-btn p-1.5 text-white rounded-full"
            aria-label="Open file explorer"
          >
            <FolderTree className="w-4 h-4" />
          </button>
          <button
            onClick={() => {
              const next = pane === "reviews" ? "code" : "reviews";
              setPane(next);
              if (isMobile) setMobileView(next as MobileView);
            }}
            className="glass-btn p-1.5 text-white rounded-full"
            aria-label="Switch pane"
          >
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>
      </div>

      {/* Mobile Bottom Nav (< md) */}
      {isMobile && (
        <div className="fixed bottom-3 left-3 right-3 z-30 vision-capsule rounded-full px-2 py-1.5 flex items-center justify-around shadow-xl">
          {[
            { key: "chat" as MobileView, label: "Chat", icon: <MessageSquare className="w-4 h-4" /> },
            { key: "code", label: "Code", icon: <Code2 className="w-4 h-4" /> },
            { key: "architecture", label: "Map", icon: <Layers className="w-4 h-4" /> },
            { key: "reviews", label: "PRs", icon: <GitPullRequest className="w-4 h-4" /> },
            { key: "files", label: "Files", icon: <FolderTree className="w-4 h-4" /> },
          ].map((b) => (
            <button
              key={b.key}
              onClick={() =>
                b.key === "files" ? setSidebarOpen(true) : setMobileView(b.key as MobileView)
              }
              className={cn(
                "glass-btn flex flex-col items-center gap-0.5 px-2.5 py-1 rounded-full text-[10px] font-medium tracking-tight border",
                mobileView === b.key
                  ? "bg-orange-500/30 text-white font-semibold border-transparent shadow-md"
                  : "text-white/75 hover:text-white",
              )}
            >
              {b.icon}
              <span className="text-[10px] font-medium tracking-tight">{b.label}</span>
            </button>
          ))}
        </div>
      )}

      {/* Main */}
      <div className="flex-1 min-h-0 max-h-full overflow-hidden flex flex-col">
        {/* Center & Right */}
        <div className="flex-1 min-h-0 max-h-full overflow-hidden flex flex-col md:flex-row items-stretch gap-3 px-3 sm:px-4 pb-16 md:pb-4 min-w-0">
          {/* Left Column - FileTreeSidebar (xl+) */}
          <div className="hidden xl:flex w-64 shrink-0 h-full min-h-0 flex flex-col gap-3 px-3">
            <div className="vision-window rounded-[26px] overflow-hidden flex flex-col h-full max-h-full min-h-0">
              <FileTreeSidebar
                repoId={repoId}
                activeFilePath={activeFile?.path ?? null}
                onSelectFile={openFile}
                className="flex-1 h-full"
              />
            </div>
          </div>

          {/* Center Chat Window */}
          {isMobile ? (
            mobileView === "chat" ? (
              <div className="flex-1 min-w-0 h-full min-h-0 flex flex-col vision-window rounded-[26px] overflow-hidden">
                {viewError && (
                  <div className="absolute inset-0 z-20 flex items-center justify-center bg-white/[0.02] backdrop-blur-sm p-4">
                    <div className="vision-window rounded-[24px] p-4 border-rose/30 bg-rose/5 text-center max-w-md">
                      <ShieldAlert className="w-5 h-5 mx-auto text-rose-500 mb-3" />
                      <p className="text-white">{viewError}</p>
                    </div>
                  </div>
                )}
                <ChatInterface
                  repoId={repoId}
                  onSelectCitation={openFile}
                  className="h-full flex-1 min-h-0"
                />
              </div>
            ) : null
          ) : (
            <div className="flex-1 min-w-0 h-full min-h-0 flex flex-col vision-window rounded-[26px] overflow-hidden">
              {viewError && (
                <div className="absolute inset-0 z-20 flex items-center justify-center bg-white/[0.02] backdrop-blur-sm p-4">
                  <div className="vision-window rounded-[24px] p-4 border-rose/30 bg-rose/5 text-center max-w-md">
                    <ShieldAlert className="w-5 h-5 mx-auto text-rose-500 mb-3" />
                    <p className="text-white">{viewError}</p>
                  </div>
                </div>
              )}
              <ChatInterface
                repoId={repoId}
                onSelectCitation={openFile}
                className="h-full flex-1 min-h-0"
              />
            </div>
          )}

          {/* Right Inspection Window */}
          {isMobile ? (
            mobileView !== "chat" ? (
              <aside className="w-full h-full min-h-0 flex flex-col vision-window rounded-[26px] overflow-hidden">
                {renderRightPane()}
              </aside>
            ) : null
          ) : (
            <aside className="w-full md:w-[46%] xl:w-[45%] shrink-0 h-full min-h-0 flex flex-col vision-window rounded-[26px] overflow-hidden">
              {renderRightPane()}
            </aside>
          )}
        </div>

        {/* Mobile/Tablet slide-over drawer */}
        {sidebarOpen && (
          <>
            <div
              className="fixed inset-0 z-40 bg-[#080C16]/88 backdrop-blur-2xl"
              onClick={() => setSidebarOpen(false)}
            />
            <div className="fixed inset-y-0 left-0 z-50 w-72 p-3 vision-window rounded-[28px] overflow-hidden flex flex-col h-full shadow-2xl border-white/20 bg-[#080C16]/88 backdrop-blur-2xl">
                <button
                  onClick={() => setSidebarOpen(false)}
                  className="glass-btn mb-2 p-1 text-white rounded-full"
                  aria-label="Close file explorer"
                >
                <X className="w-4 h-4" />
              </button>
              <FileTreeSidebar
                repoId={repoId}
                activeFilePath={activeFile?.path ?? null}
                onSelectFile={openFile}
                className="flex-1 h-full"
              />
            </div>
          </>
        )}
      </div>
    </div>
  );
}
