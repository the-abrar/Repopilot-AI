"use client";

import { useCallback, useEffect, useState } from "react";
import { Plus, Minus, RotateCw, Copy } from "lucide-react";
import mermaid from "mermaid";
import { cn } from "@/lib/utils";

interface ArchitectureDiagramProps {
  mermaidSource?: string | null;
  className?: string;
}

const RENDER_ID = "workspace-architecture-diagram";
let initialized = false;

export default function ArchitectureDiagram({
  mermaidSource,
  className,
}: ArchitectureDiagramProps) {
  const [svg, setSvg] = useState<string | null>(null);
  const [parseError, setParseError] = useState<string | null>(null);
  const [scale, setScale] = useState(1);

  useEffect(() => {
    if (!initialized) {
      mermaid.initialize({
        startOnLoad: false,
        theme: "base",
        securityLevel: "loose",
        fontFamily: "Inter, sans-serif",
        themeVariables: {
          primaryColor: "#FB923C",
          primaryTextColor: "#120C08",
          primaryBorderColor: "#F97316",
          lineColor: "#120C08",
          secondaryColor: "#FDBA74",
          tertiaryColor: "#FFFFFF",
        },
      });
      initialized = true;
    }
  }, []);

  const renderDiagram = useCallback(
    async (source: string) => {
      setParseError(null);
      try {
        let cleaned = source.trim();
        // Strip markdown code fences
        cleaned = cleaned.replace(/^```mermaid\s*\n?/i, "").replace(/^```\s*\n?/i, "").replace(/\s*```\s*$/i, "");
        const result = await mermaid.render(RENDER_ID, cleaned);
        setSvg(result.svg);
      } catch (e) {
        setSvg(null);
        setParseError(
          e instanceof Error ? e.message : "Failed to parse Mermaid diagram",
        );
      }
    },
    [],
  );

  useEffect(() => {
    if (mermaidSource && mermaidSource.trim()) {
      renderDiagram(mermaidSource);
    } else {
      setSvg(null);
      setParseError(null);
    }
  }, [mermaidSource, renderDiagram]);

  const zoomIn = () => setScale((s) => Math.min(s + 0.25, 2));
  const zoomOut = () => setScale((s) => Math.max(s - 0.25, 0.5));
  const reset = () => setScale(1);

  const copySource = async () => {
    if (!mermaidSource) return;
    try {
      await navigator.clipboard.writeText(mermaidSource);
    } catch {
      /* clipboard blocked */
    }
  };

  return (
    <div className={cn("h-full max-h-full min-h-0 flex-1 flex flex-col overflow-hidden vision-window rounded-[28px] relative", className)}>
      <div className="flex-1 min-h-0 overflow-auto relative bg-white/[0.02]">
        {/* Subtle dotted architectural canvas */}
        <div
          className="absolute inset-0 opacity-10 pointer-events-none"
          style={{
            backgroundImage:
              "radial-gradient(circle, rgba(249, 115, 22, 0.04) 1px, transparent 1px)",
            backgroundSize: "24px 24px",
          }}
          aria-hidden="true"
        />
        {svg ? (
          <div
            className="h-full min-h-[420px] w-full flex items-center justify-center"
            style={{ transform: `scale(${scale})`, transformOrigin: "top left" }}
            dangerouslySetInnerHTML={{ __html: svg }}
          />
        ) : parseError ? (
          <div className="h-full flex flex-col items-center justify-center p-6 text-center">
            <div className="w-8 h-8 rounded-full bg-rose/20 flex items-center justify-center mb-3 text-rose-500 vision-pill-green">
              <RotateCw className="w-4 h-4" />
            </div>
            <p className="text-xs text-white mb-3 max-w-xs">
              Couldn’t render the architecture diagram. Showing Mermaid source instead:
            </p>
            <pre className="w-full text-xs font-mono text-orange-200/80 bg-orange-400/10 border border-orange-300/20 rounded-[16px] p-3 break-all overflow-auto vision-window">
              {mermaidSource ?? ""}
            </pre>
            <button
              onClick={copySource}
              className="mt-3 px-3 py-1.5 rounded-[16px] text-xs border border-white/20 text-white hover:bg-white/10 transition-all duration-200 vision-pill-green"
            >
              <Copy className="w-3.5 h-3.5 mr-1.5" />
              Copy source
            </button>
          </div>
        ) : (
          <div className="h-full flex flex-col items-center justify-center text-white/60">
            <p className="text-sm text-white">No architecture diagram available for this repository.</p>
          </div>
        )}
      </div>

      {/* Floating white-glass zoom capsule at bottom-right */}
      <div className="absolute bottom-4 right-4 vision-capsule rounded-full p-1.5 flex items-center gap-1 shadow-xl backdrop-blur-xl">
        <button
          onClick={zoomOut}
          className="glass-btn p-1.5 text-white rounded-full"
          aria-label="Zoom out"
        >
          <Minus className="w-3.5 h-3.5" />
        </button>
        <button
          onClick={reset}
          className="glass-btn p-1.5 text-white rounded-full"
          aria-label="Reset zoom"
        >
          100%
        </button>
        <button
          onClick={zoomIn}
          className="glass-btn p-1.5 text-white rounded-full"
          aria-label="Zoom in"
        >
          <Plus className="w-3.5 h-3.5" />
        </button>
        <button
          onClick={copySource}
          className="glass-btn p-1.5 text-white rounded-full"
          aria-label="Copy Mermaid source"
        >
          <Copy className="w-3.5 h-3.5" />
        </button>
      </div>

      <div className="flex-shrink-0 flex items-center justify-between gap-2 border-t border-orange-300/12 bg-white/60 px-3 py-2 rounded-b-[28px] backdrop-blur-sm">
        <span className="text-[10px] font-semibold text-white/75 tracking-wider uppercase">
          Architecture Map
        </span>
      </div>
    </div>
  );
}
