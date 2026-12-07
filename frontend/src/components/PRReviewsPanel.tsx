"use client";

import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, RefreshCw, Github, FileText, AlertTriangle, Clock, CheckCircle2, ExternalLink } from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import type { PRReview } from "@/lib/types";
import { MarkdownRenderer } from "@/components/MarkdownRenderer";

const STATUS_VARIANT: Record<PRReview["status"], string> = {
  completed: "pill-emerald",
  processing: "pill-amber",
  failed: "pill-rose",
  skipped: "border border-orange-300/20 bg-orange-400/5 text-white/75",
};

interface PRReviewsPanelProps {
  repoId: string;
  reviews?: PRReview[];
  onSelectCitation: (
    filePath: string,
    startLine: number,
    endLine: number,
  ) => void;
  className?: string;
}

export default function PRReviewsPanel({
  repoId,
  reviews: propReviews,
  onSelectCitation,
  className,
}: PRReviewsPanelProps) {
  const [reviews, setReviews] = useState<PRReview[] | null>(
    propReviews ?? null,
  );
  const [loading, setLoading] = useState(propReviews === null);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<PRReview | null>(null);
  const [testPrNumber, setTestPrNumber] = useState("");
  const [webhookLoading, setWebhookLoading] = useState(false);

  const fetchReviews = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await api.getRepoReviews(repoId);
      setReviews(data);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load reviews");
      setReviews([]);
    } finally {
      setLoading(false);
    }
  }, [repoId]);

  useEffect(() => {
    if (propReviews !== undefined) {
      setReviews(propReviews);
      setLoading(false);
    } else {
      fetchReviews();
    }
  }, [propReviews, fetchReviews]);

  const statusShort = (sha: string) => sha.slice(0, 7);

  const triggerTestReview = useCallback(async () => {
    const prNum = parseInt(testPrNumber, 10);
    if (!prNum) {
      setError("Please enter a valid PR number");
      return;
    }
    setWebhookLoading(true);
    setError(null);
    try {
      await api.triggerWebhook({
        action: "opened",
        pull_request: { number: prNum },
        repository: { id: repoId },
      } as any);
      setTestPrNumber("");
      await fetchReviews();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to trigger test review");
    } finally {
      setWebhookLoading(false);
    }
  }, [repoId, testPrNumber, fetchReviews]);

  if (selected) {
    return (
      <div className={cn("h-full max-h-full min-h-0 flex-1 flex flex-col overflow-hidden vision-window rounded-[28px]", className)}>
        <div className="flex-shrink-0 border-b border-sky-300/12 bg-white/60 px-3 py-2.5 rounded-t-[28px] backdrop-blur-sm">
            <button
              onClick={() => setSelected(null)}
              className="glass-btn flex items-center gap-2 px-2 py-1 rounded-md text-xs font-semibold text-white/70 hover:text-white"
            >
            <ArrowLeft className="w-3 h-3" />
            Back to reviews
          </button>
        </div>
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          <div className="flex flex-col gap-3">
            <div className="flex items-start gap-3">
              <div className="shrink-0 rounded-[16px] bg-orange-400/20 p-2.5 text-orange-400 shadow-[0_0_12px_rgba(249,115,22,0.2)]">
                <FileText className="w-5 h-5" />
              </div>
              <div>
                <h2 className="font-display text-white">
                  PR #{selected.pr_number} — {selected.pr_title}
                </h2>
                <p className="text-xs text-white/75 mt-1 mono-badge">
                  {selected.repo_id}
                </p>
              </div>
              <div className="ml-auto flex items-center gap-2">
                <a
                  href={selected.pr_url}
                  target="_blank"
                  rel="nofollow noreferrer"
                  className="glass-btn flex items-center gap-1 px-3 py-1.5 rounded-[16px] border text-white"
                >
                  View on GitHub <ExternalLink className="w-3 h-3" />
                </a>
              </div>
            </div>
            <div className="flex items-center gap-2">
              <span
                className={cn(
                  "px-2 py-0.5 rounded-full text-[10px] font-semibold border vision-pill-green",
                  STATUS_VARIANT[selected.status],
                )}
              >
                {selected.status}
              </span>
              <span className="px-2 py-0.5 rounded-full text-[10px] mono-badge text-white/75 border border-white/20 bg-white/10">
                {statusShort(selected.head_sha)}
              </span>
              {selected.github_comment_url && (
                <a
                  href={selected.github_comment_url}
                  target="_blank"
                  rel="nofollow noreferrer"
                  className="glass-btn flex items-center gap-1 px-3 py-1.5 rounded-[16px] border text-white"
                >
                  Review comment <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
            <div className="bg-white/10 border border-white/20 rounded-[20px] p-4 backdrop-blur-md">
              <h3 className="text-xs font-semibold text-white/75 uppercase tracking-wider mb-3">
                Review
              </h3>
              <MarkdownRenderer
                source={selected.review_markdown ?? ""}
                onSelectCitation={onSelectCitation}
              />
              <p className="mt-3 text-[10px] text-white/75 font-mono">
                {selected.created_at}
              </p>
            </div>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className={cn("h-full max-h-full min-h-0 flex-1 flex flex-col overflow-hidden vision-window rounded-[28px]", className)}>
      <div className="flex-shrink-0 border-b border-sky-300/12 bg-white/60 px-3 py-2.5 rounded-t-[28px] backdrop-blur-sm">
        <div className="flex items-center justify-between gap-2">
          <span className="text-[10px] font-semibold text-white/75 tracking-wider uppercase">
            PR Reviews
          </span>
          <button
            onClick={fetchReviews}
            disabled={loading}
            className="glass-btn p-1.5 text-white rounded-full disabled:opacity-40"
            aria-label="Refresh reviews"
          >
            <RefreshCw className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
        {loading ? (
          <div className="h-32 flex flex-col items-center justify-center text-white/60">
            <Clock className="w-6 h-6 mb-2 animate-spin" />
            <p className="text-xs text-white">Loading reviews…</p>
          </div>
        ) : error && reviews === null ? (
          <div className="h-32 flex flex-col items-center justify-center p-6 rounded-[20px] bg-white/10 border border-rose/40 bg-rose/10 text-center vision-window">
            <AlertTriangle className="w-6 h-6 text-rose-400 mb-2" />
            <p className="text-xs text-white">{error}</p>
            <button
              onClick={fetchReviews}
              className="glass-btn mt-3 px-3 py-1 rounded-[12px] text-xs border text-white"
            >
              Retry
            </button>
          </div>
        ) : reviews && reviews.length === 0 ? (
          <div className="h-full flex flex-col items-center justify-center p-8 text-center">
            <div className="w-12 h-12 rounded-full bg-orange-400/10 flex items-center justify-center mb-3 text-orange-400/40 border border-orange-300/20 vision-pill-green">
              <Github className="w-6 h-6" />
            </div>
            <h3 className="text-sm font-semibold text-white mb-2">No PR reviews yet</h3>
            <p className="text-xs text-white/75 max-w-xs mb-6">
              Automated reviews appear here once GitHub webhooks are configured.
            </p>
            <div className="bg-white/10 border border-white/20 rounded-[20px] p-4 text-left w-full max-w-xs backdrop-blur-md">
              <h4 className="text-xs font-semibold text-white mb-3">
                Run Test PR Review
              </h4>
              <div className="flex flex-col gap-2">
                <input
                  type="number"
                  placeholder="PR number"
                  value={testPrNumber}
                  onChange={(e) => setTestPrNumber(e.target.value)}
                  className="w-full px-2 py-1.5 rounded-[12px] bg-white/10 border border-white/20 text-white placeholder-white/50 text-sm focus:outline-none focus:border-orange-400/40 transition-all duration-200 vision-pill-green"
                />
                <button
                  onClick={triggerTestReview}
                  disabled={webhookLoading || !testPrNumber.trim()}
                  className={cn(
                    "glass-btn px-3 py-1.5 rounded-[16px] text-xs font-medium border vision-btn-white",
                    !testPrNumber.trim()
                      ? "border-sky-300/20 text-white/40 bg-transparent"
                      : "",
                  )}
                >
                  {webhookLoading ? "Running..." : "Trigger Review"}
                </button>
              </div>
              <p className="mt-2 text-[10px] text-white/70">
                Sends POST /api/webhooks/github for this repo
              </p>
            </div>
          </div>
        ) : (
          <div className="space-y-2">
            {(reviews ?? []).map((review) => (
              <button
                key={review.id}
                onClick={() => setSelected(review)}
                className={cn(
                  "glass-btn flex items-center gap-3 px-3.5 py-3 rounded-[20px] border text-left hover:border-orange-300/25 transition-all duration-200 group bg-white/[0.04] hover:bg-white/[0.08] border-white/20",
                )}
              >
                <div className="flex items-center gap-2">
                  <span className="shrink-0 rounded-[12px] bg-orange-400/20 p-1.5 text-orange-400 shadow-[0_0_10px_rgba(249,115,22,0.2)]">
                    <Github className="w-3.5 h-3.5" />
                  </span>
                  <span className="text-xs mono-badge font-bold text-orange-400 group-hover:text-orange-300 transition-colors">
                    #{review.pr_number}
                  </span>
                  </div>
                  <div className="flex-1 min-w-0">
                    <h4 className="text-sm font-semibold text-white truncate">
                      {review.pr_title}
                    </h4>
                    <p className="text-[10px] text-white/75 truncate mono-badge">
                      {review.head_sha}
                    </p>
                  </div>
                  <div className="flex items-center gap-2">
                    <span
                      className={cn(
                        "px-2 py-0.5 rounded-full text-[10px] font-semibold vision-pill-green border",
                        STATUS_VARIANT[review.status],
                      )}
                    >
                      {review.status}
                    </span>
                    <span className="text-[10px] mono-badge text-white/75">
                      {statusShort(review.head_sha)}
                    </span>
                </div>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
