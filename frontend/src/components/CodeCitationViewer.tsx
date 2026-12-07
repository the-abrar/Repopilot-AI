"use client";

import { useCallback, useEffect, useState } from "react";
import { Check, Copy, FileCode } from "lucide-react";
import { Prism as SyntaxHighlighter } from "react-syntax-highlighter";
import oneDark from "react-syntax-highlighter/dist/esm/styles/prism/one-dark";
import refractor from "refractor";
import bash from "refractor/lang/bash.js";
import c from "refractor/lang/c.js";
import cpp from "refractor/lang/cpp.js";
import csharp from "refractor/lang/csharp.js";
import css from "refractor/lang/css.js";
import docker from "refractor/lang/docker.js";
import go from "refractor/lang/go.js";
import html from "refractor/lang/markup.js";
import java from "refractor/lang/java.js";
import javascript from "refractor/lang/javascript.js";
import json from "refractor/lang/json.js";
import kotlin from "refractor/lang/kotlin.js";
import markdown from "refractor/lang/markdown.js";
import markup from "refractor/lang/markup.js";
import python from "refractor/lang/python.js";
import ruby from "refractor/lang/ruby.js";
import rust from "refractor/lang/rust.js";
import scala from "refractor/lang/scala.js";
import shellSession from "refractor/lang/shell-session.js";
import sql from "refractor/lang/sql.js";
import swift from "refractor/lang/swift.js";
import toml from "refractor/lang/toml.js";
import tsx from "refractor/lang/tsx.js";
import typescript from "refractor/lang/typescript.js";
import yaml from "refractor/lang/yaml.js";
import { cn } from "@/lib/utils";

refractor.register(bash);
refractor.register(c);
refractor.register(cpp);
refractor.register(csharp);
refractor.register(css);
refractor.register(docker);
refractor.register(go);
refractor.register(html);
refractor.register(java);
refractor.register(javascript);
refractor.register(json);
refractor.register(kotlin);
refractor.register(markdown);
refractor.register(markup);
refractor.register(python);
refractor.register(ruby);
refractor.register(rust);
refractor.register(scala);
refractor.register(shellSession);
refractor.register(sql);
refractor.register(swift);
refractor.register(toml);
refractor.register(tsx);
refractor.register(typescript);
refractor.register(yaml);

const REGISTERED = new Set([
  "bash",
  "c",
  "cpp",
  "c#",
  "csharp",
  "css",
  "docker",
  "dockerfile",
  "go",
  "java",
  "javascript",
  "json",
  "kotlin",
  "markdown",
  "markup",
  "python",
  "ruby",
  "rust",
  "scala",
  "shell",
  "shell-session",
  "sql",
  "swift",
  "toml",
  "tsx",
  "typescript",
  "yaml",
]);

interface CodeCitationViewerProps {
  filePath?: string | null;
  language?: string | null;
  content?: string | null;
  highlightStart?: number | null;
  highlightEnd?: number | null;
  totalLines?: number | null;
  onCopy?: () => void;
}

function normalizeLanguage(lang?: string | null): string {
  if (!lang) return "text";
  const key = lang.toLowerCase().trim();
  if (REGISTERED.has(key)) return key;
  const aliases: Record<string, string> = {
    js: "javascript",
    jsx: "jsx",
    ts: "typescript",
    tsx: "tsx",
    py: "python",
    sh: "bash",
    zsh: "bash",
    md: "markdown",
    html: "markup",
    htm: "markup",
    css: "css",
    sql: "sql",
    go: "go",
    rs: "rust",
    java: "java",
    kt: "kotlin",
    swift: "swift",
    yaml: "yaml",
    yml: "yaml",
    toml: "toml",
    xml: "xml",
    c: "c",
    h: "c",
    cpp: "cpp",
    hpp: "cpp",
    cs: "csharp",
    vb: "csharp",
    r: "r",
    php: "php",
    dart: "dart",
    lua: "lua",
  };
  return aliases[key] ?? "text";
}

export default function CodeCitationViewer({
  filePath,
  language,
  content,
  highlightStart,
  highlightEnd,
  totalLines,
  onCopy,
}: CodeCitationViewerProps) {
  const start = highlightStart ?? null;
  const end = highlightEnd ?? null;
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (start === null) return;
    const el = document.getElementById(`rcv-line-${start}`);
    el?.scrollIntoView({ behavior: "smooth", block: "center" });
  }, [filePath, start]);

  const lineProps = useCallback(
    (lineNumber: number) => {
      const active =
        start !== null && end !== null && lineNumber >= start && lineNumber <= end;
      return {
        id: `rcv-line-${lineNumber}`,
        style: active
          ? {
              backgroundColor: "rgba(249, 115, 22, 0.20)",
              borderLeft: "3px solid #FB923C",
              paddingLeft: "10px",
              marginLeft: "-3px",
              display: "block",
            }
          : {},
      };
    },
    [start, end],
  );

  const handleCopy = async () => {
    if (!content) return;
    try {
      await navigator.clipboard.writeText(content);
      setCopied(true);
      onCopy?.();
      setTimeout(() => setCopied(false), 1800);
    } catch {
      /* clipboard blocked */
    }
  };

  const hasContent = !!content && !!filePath;

  return (
    <div className="h-full max-h-full min-h-0 flex-1 flex flex-col overflow-hidden vision-window rounded-[28px]">
      <div className="flex-shrink-0 border-b border-white/15 bg-white/[0.06] px-3 py-2.5">
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <div
              className="truncate text-[10.5px] mono-badge text-white/75"
              title={filePath ?? ""}
            >
              <FileCode className="w-3 h-3 mr-1.5 text-white/40 shrink-0" />
              {filePath ?? "No file selected"}
            </div>
            <button
              onClick={handleCopy}
              disabled={!hasContent}
              className={cn(
                "glass-btn flex items-center gap-1.5 px-3 py-1 rounded-[16px] text-xs font-medium border disabled:opacity-40 disabled:pointer-events-none",
                hasContent
                  ? "border-white/20 text-white hover:text-white"
                  : "border-transparent text-white/40",
              )}
            >
              {copied ? (
                <Check className="w-3.5 h-3.5 text-orange-400" />
              ) : (
                <Copy className="w-3.5 h-3.5" />
              )}
              <span className="motion-safe:reduce-motion">{copied ? "Copied" : "Copy Code"}</span>
            </button>
          </div>
          <div className="flex items-center gap-3">
            <span
              className="px-2 py-0.5 rounded-full text-[10px] font-semibold vision-pill-green border text-white border-white/20 bg-white/10"
            >
              {normalizeLanguage(language)}
            </span>
            {typeof highlightStart === "number" &&
              Number.isFinite(highlightStart) &&
              highlightStart > 0 && (
              <span className="px-2 py-0.5 rounded-full text-[10px] mono-badge vision-pill-green border text-white border-orange-300/35 bg-orange-400/15 shadow-[0_0_12px_rgba(249,115,22,0.2)]">
                Lines {highlightStart}–{highlightEnd}
              </span>
            )}
            {totalLines && (
              <span className="px-2 py-0.5 rounded-full text-[10px] mono-badge vision-pill-green border text-white border-white/20 bg-white/10">
                {totalLines} lines
              </span>
            )}
          </div>
        </div>
      </div>
      <div className="flex-1 min-h-0 overflow-auto relative bg-[#060913]/85">
        {!hasContent ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center text-white/75">
            <FileCode className="w-10 h-10 mb-3 opacity-50" />
            <p className="text-sm text-white/75">
              Select a file from the explorer or click any citation pill in chat to inspect code
            </p>
          </div>
        ) : (
          <SyntaxHighlighter
            language={normalizeLanguage(language)}
            style={oneDark}
            customStyle={{ backgroundColor: "transparent", borderRadius: "0px" }}
            showLineNumbers={true}
            lineNumberStyle={{
              color: "rgba(255, 255, 255, 0.28)",
              paddingRight: "12px",
              userSelect: "none",
            }}
            wrapLines={true}
            lineProps={lineProps}
            codeTagProps={{ style: { whiteSpace: "pre-wrap" } }}
          >
            {content}
          </SyntaxHighlighter>
        )}
      </div>
    </div>
  );
}
