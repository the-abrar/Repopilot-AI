"use client";

import { useEffect, useRef, useState } from "react";
import { ArrowRight, CheckCircle2, AlertCircle, RefreshCw } from "lucide-react";
import { AnimatePresence, motion } from "framer-motion";
import { useRouter } from "next/navigation";
import { cn } from "@/lib/utils";
import { subscribeIngestionEvents } from "@/lib/api";
import type { IngestionEvent } from "@/lib/types";

const STEPS: { key: Extract<IngestionEvent["stage"], "fetching" | "parsing" | "embedding" | "indexed">; label: string }[] = [
  { key: "fetching", label: "Fetching Tree" },
  { key: "parsing", label: "AST Parsing" },
  { key: "embedding", label: "Vector Embeddings" },
  { key: "indexed", label: "Architecture Map" },
];

const STAGE_INDEX: Record<IngestionEvent["stage"], number> = {
  fetching: 0,
  parsing: 1,
  embedding: 2,
  indexed: 3,
  failed: -1,
};

export default function IngestionProgress({
  repoId,
  onComplete,
}: {
  repoId: string;
  onComplete?: () => void;
}) {
  const router = useRouter();
  const [stage, setStage] = useState<IngestionEvent["stage"]>("fetching");
  const [progress, setProgress] = useState(0);
  const [message, setMessage] = useState("Initializing indexing…");
  const [error, setError] = useState<string | null>(null);
  const [currentStep, setCurrentStep] = useState(0);
  const redirected = useRef(false);

  const stepIndex = STAGE_INDEX[stage];
  const activeIndex = stepIndex >= 0 ? stepIndex : currentStep;

  useEffect(() => {
    const { close } = subscribeIngestionEvents(
      repoId,
      (event) => {
        setStage(event.stage);
        setProgress(Math.round(event.progress * 100));
        setMessage(event.message);
        if (event.stage === "indexed") {
          setCurrentStep(3);
          setError(null);
          if (!redirected.current) {
            redirected.current = true;
            onComplete?.();
            router.push(`/workspace/${repoId}`);
          }
        } else if (event.stage === "failed") {
          setError(event.message || "Ingestion failed");
        } else {
          setCurrentStep(STAGE_INDEX[event.stage]);
        }
      },
      (err) => {
        setError(err instanceof Error ? err.message : "Connection error");
      },
    );
    return () => close();
  }, [repoId, router, onComplete]);

  if (stage === "indexed" && redirected.current) {
    return null;
  }

  return (
    <section className="flex flex-col gap-4">
      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        exit={{ opacity: 0, y: -10 }}
        className={cn(
          "vision-window rounded-[28px] p-6 sm:p-8 flex flex-col gap-4",
          error && "border-rose/30 bg-rose/5",
        )}
      >
        <div className="flex items-center justify-between gap-3">
          <h2 className="text-sm font-semibold text-white tracking-tight uppercase letter-spacing-tight">
            Live Ingestion Progress
          </h2>
          {error ? (
            <button
              onClick={() => {
                setError(null);
                setStage("fetching");
                setProgress(0);
                setCurrentStep(0);
                redirected.current = false;
              }}
              className="glass-btn p-2 text-rose-500 rounded-full"
              aria-label="Retry ingestion"
            >
              <RefreshCw className="w-4 h-4" />
            </button>
          ) : null}
        </div>

        <div className="flex items-center gap-2 px-1">
          {STEPS.map((step, i) => {
            const completed = i < activeIndex;
            const active = i === activeIndex && !error;
            return (
              <motion.div
                key={step.key}
                initial={{ opacity: 0, scale: 0.8 }}
                animate={{ opacity: 1, scale: 1 }}
                className="flex items-center gap-2"
              >
                <div
                  className={cn(
                    "flex h-8 w-8 items-center justify-center rounded-full text-xs font-mono font-bold transition-all",
                    completed
                      ? "bg-white text-[#120C08] font-semibold border border-orange-300/30 shadow-[0_0_16px_rgba(249,115,22,0.2)]"
                      : active
                      ? "bg-orange-500/30 text-white border border-orange-400/40 animate-pulse shadow-[0_0_16px_rgba(249,115,22,0.3)]"
                      : "bg-orange-400/15 border border-orange-300/25 text-orange-400/40",
                  )}
                >
                  {completed ? (
                    <CheckCircle2 className="w-3.5 h-3.5 fill-current" />
                  ) : active ? (
                    <RefreshCw className="w-3.5 h-3.5 fill-current animate-spin" />
                  ) : (
                    <ArrowRight className="w-3.5 h-3.5 fill-current" />
                  )}
                </div>
                <span className={cn(
                  "text-xs font-medium transition-colors whitespace-nowrap",
                  completed
                    ? "text-[#120C08]/90"
                    : active
                    ? "text-orange-400"
                    : "text-orange-300/50",
                )}>
                  {step.label}
                </span>
                {i < STEPS.length - 1 && (
                  <ArrowRight className="w-2.5 h-2.5 text-orange-300/20 shrink-0" />
                )}
              </motion.div>
            );
          })}
        </div>

        <div className="h-2 w-full rounded-full bg-orange-400/10 overflow-hidden border border-orange-300/12 relative">
          <motion.div
            className="h-full rounded-full bg-gradient-to-r from-orange-400 via-amber-500 to-orange-700 shadow-[0_0_20px_rgba(249,115,22,0.4)] overflow-hidden relative before:absolute before:inset-0 before:bg-gradient-to-r before:[mask-image:linear-gradient(90deg,transparent,rgba(255,255,255,0.7),transparent)] before:animate-[sweep_3s_infinite]"
            style={{ width: `${Math.max(progress, activeIndex / 3 * 100)}%` }}
            transition={{ type: "spring", stiffness: 300, damping: 30 }}
          />
        </div>

        <div className="text-xs font-mono text-orange-300/50">
          {error ? `Error: ${error}` : message}
        </div>
      </motion.div>

      <AnimatePresence>
        {error && (
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -10 }}
            className="vision-window rounded-[28px] p-4 flex items-start gap-3 border-rose/30 bg-rose/5"
          >
            <AlertCircle className="w-5 h-5 text-rose-500 shrink-0 mt-0.5" />
            <div className="text-sm text-rose-900/90 leading-relaxed">
              {error}
            </div>
          </motion.div>
        )}
      </AnimatePresence>
    </section>
  );
}
