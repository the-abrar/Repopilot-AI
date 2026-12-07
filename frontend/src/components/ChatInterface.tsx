"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { ArrowRight, StopCircle, Send } from "lucide-react";
import { cn } from "@/lib/utils";
import { streamChat } from "@/lib/api";
import type { ChatMessage, SourceCitation } from "@/lib/types";
import { MarkdownRenderer } from "@/components/MarkdownRenderer";
import { AIAvatar } from "@/components/AIAvatar";

const STARTER_QUESTIONS = [
  "Explain the high-level architecture of this repo",
  "Where are the main entry points and core logic?",
  "How are errors and edge cases handled?",
];

interface ChatInterfaceProps {
  repoId: string;
  onSelectCitation: (
    filePath: string,
    startLine: number,
    endLine: number,
  ) => void;
  className?: string;
}

export default function ChatInterface({
  repoId,
  onSelectCitation,
  className,
}: ChatInterfaceProps) {
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [sourcesById, setSourcesById] = useState<Record<string, SourceCitation[]>>(
    {},
  );
  const abortRef = useRef<AbortController | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, streaming]);

  useEffect(() => {
    const ta = textareaRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 160)}px`;
  }, [input]);

  const abortStream = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    setStreaming(false);
  }, []);

  const executeSend = useCallback(
    (value: string) => {
      const userId = crypto.randomUUID();
      const assistantId = crypto.randomUUID();
      const userMessage: ChatMessage = {
        id: userId,
        role: "user",
        content: value,
      };
      const assistantMessage: ChatMessage = {
        id: assistantId,
        role: "assistant",
        content: "",
      };

      setMessages((prev) => [...prev, userMessage, assistantMessage]);
      setSourcesById((prev) => ({ ...prev, [assistantId]: [] }));
      setInput("");
      setStreaming(true);
      textareaRef.current?.focus();

      const history = [...messages, userMessage];
      const controller = new AbortController();
      abortRef.current = controller;

      streamChat(repoId, value, history, {
        onToken: (text) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId ? { ...m, content: m.content + text } : m,
            ),
          );
        },
        onSources: (sources) => {
          setSourcesById((prev) => ({ ...prev, [assistantId]: sources }));
        },
        onError: (err) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantId
                ? { ...m, content: m.content || `Error: ${err}` }
                : m,
            ),
          );
        },
        onDone: () => {
          setStreaming(false);
          abortRef.current = null;
        },
      },
      controller.signal);
    },
    [messages, repoId],
  );

  const handleSend = (e: React.FormEvent) => {
    e.preventDefault();
    const value = input.trim();
    if (!value || streaming) return;
    executeSend(value);
  };

  const handleStarter = (question: string) => {
    executeSend(question);
  };

  const empty = messages.length === 0 && !streaming;

  return (
    <div className={cn("flex flex-col h-full max-h-full min-h-0 overflow-hidden min-w-[340px]", className)}>
      <div className="h-12 shrink-0 flex items-center gap-3 px-4 border-b border-white/10">
        {messages.length > 0 || streaming ? (
          <>
            <AIAvatar state={streaming ? "speaking" : "idle"} size="md" />
            <span className="text-sm font-semibold text-white">
              {streaming
                ? messages.some((m) => m.role === "assistant" && m.content)
                  ? "Streaming Answer..."
                  : "Analyzing Codebase..."
                : "Ready"}
            </span>
          </>
        ) : null}
      </div>
      <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden overscroll-contain px-4 py-3 space-y-3 relative">
        {empty && (
          <div className="flex flex-col items-center justify-center h-full text-center pt-20">
            <AIAvatar state="idle" size="md" className="mb-4" />
            <h3 className="text-sm font-semibold text-white mb-3">
              Ask anything about the codebase
            </h3>
            <div className="flex flex-col gap-2 w-full max-w-xs">
              {STARTER_QUESTIONS.map((question) => (
                <button
                  key={question}
                  onClick={() => handleStarter(question)}
                  className={cn(
                    "glass-btn w-full text-left px-4 py-3.5 rounded-[20px] text-xs sm:text-sm border bg-white/[0.08] hover:bg-white/[0.14] text-white",
                  )}
                >
                  {question}
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((message, i) => {
          const isLast = i === messages.length - 1;
          const isLastAssistant =
            message.role === "assistant" && isLast;
          const assistantId = isLastAssistant ? message.id : undefined;
          const sources = (assistantId && sourcesById[assistantId]) || [];
          const isAssistantStreaming = streaming && isLastAssistant;

          return (
            <div
              key={message.id ?? i}
              className={cn(
                "flex gap-3 max-w-[90%] animate-in fade-in slide-in-from-up-2 duration-300",
                message.role === "user" ? "flex-row-reverse ml-auto" : "mr-auto",
              )}
            >
              <div className="shrink-0 rounded-full p-1">
                {message.role === "user" ? (
                  <div className="w-6 h-6 rounded-[16px] bg-gradient-to-br from-orange-500 via-amber-600 to-orange-700 flex items-center justify-center shadow-md shadow-orange-500/25">
                    <ArrowRight className="w-3 h-3 text-white" />
                  </div>
                ) : (
                  <div className="w-6 h-6 shrink-0 flex items-center justify-center vision-pill-green">
                    <AIAvatar
                      state={
                        streaming && isLastAssistant
                          ? message.content
                            ? "speaking"
                            : "thinking"
                          : "idle"
                      }
                      size="sm"
                    />
                  </div>
                )}
              </div>
              <div
                className={cn(
                  "rounded-3xl px-4 py-3 text-[13.5px] sm:text-[14.5px] leading-[1.6] break-words relative min-w-[60px] shadow-sm",
                  message.role === "user"
                    ? "bg-gradient-to-br from-orange-500/35 via-amber-600/30 to-orange-700/30 border border-orange-300/45 text-white rounded-br-md shadow-[inset_0_1px_0_rgba(255,255,255,0.3)]"
                    : "bg-white/[0.08] border border-white/20 text-white rounded-bl-md backdrop-blur-md",
                )}
              >
                {message.role === "user" ? (
                  <div className="text-white text-[13.5px] sm:text-[14.5px] leading-[1.6]">{message.content}</div>
                ) : message.content ? (
                  <MarkdownRenderer
                    source={message.content}
                    sources={sources}
                    onSelectCitation={onSelectCitation}
                  />
                ) : isAssistantStreaming ? (
                  <div className="text-white/75 text-[13.5px] sm:text-[14.5px] leading-[1.6] whitespace-pre-wrap animate-pulse">
                    Thinking...
                  </div>
                ) : (
                  <div className="text-white/75 text-[13.5px] sm:text-[14.5px] leading-[1.6] whitespace-pre-wrap">
                    No response received.
                  </div>
                )}
                {message.role === "assistant" && sources?.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5 mt-2.5 pt-2 border-t border-white/10">
                    <span className="text-[10px] text-white/75 uppercase tracking-wider font-semibold">
                      Cited sources
                    </span>
                    {sources.map((src) => (
                      <button
                        key={`${src.file_path}:${src.start_line}:${src.end_line}`}
                        onClick={() =>
                          onSelectCitation(
                            src.file_path,
                            src.start_line,
                            src.end_line,
                          )
                        }
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded-lg bg-orange-500/20 hover:bg-orange-500/35 border border-orange-300/35 text-orange-100 font-mono text-[11px] max-w-[210px] truncate"
                      >
                        <span className="w-3 h-3 shrink-0">
                          <svg className="w-full h-full fill-current text-white/60" viewBox="0 0 24 24"><path d="M3 9l9-7 9 7v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM5 5h14l-3 6-3-6z"/></svg>
                        </span>
                        <span className="truncate text-orange-100">
                          {src.file_path}:{src.start_line}-{src.end_line}
                        </span>
                        {src.symbol_name && (
                          <span className="px-1.5 py-0.5 rounded-[6px] text-[10px] bg-orange-400/20 text-orange-100 border border-orange-300/40">
                            {src.symbol_name}
                          </span>
                        )}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>
          )})}
        <div ref={endRef} />
      </div>

      {/* Floating visionOS Bottom Media-Style Composer Capsule */}
      <form
        onSubmit={handleSend}
        className="vision-capsule rounded-full mx-3 mb-3 px-4 py-2 flex-shrink-0 z-50 shadow-xl"
      >
        <div className="flex items-end gap-2">
          <textarea
            ref={textareaRef}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !streaming) {
                e.preventDefault();
                handleSend(e);
              }
            }}
            placeholder="Ask a question about the codebase…"
            rows={1}
            maxLength={2000}
            disabled={streaming}
            className="flex-1 min-h-[48px] max-h-[160px] bg-white/10 border border-white/20 rounded-[16px] px-4 py-2.5 text-white placeholder-white/50 text-sm focus:outline-none focus-within:border-orange-400/60 focus-within:ring-1 focus-within:ring-orange-400/40 resize-none overflow-y-auto scrollbar-none transition-all duration-200 disabled:opacity-60"
          />
          {streaming ? (
            <button
              type="button"
              onClick={abortStream}
              className="glass-btn p-2 text-rose-500 rounded-full"
              aria-label="Stop streaming"
            >
              <StopCircle className="w-5 h-5" />
            </button>
          ) : (
            <button
              type="submit"
              disabled={!input.trim()}
              className={cn(
                "glass-btn vision-btn-white p-2.5 rounded-full flex items-center justify-center disabled:opacity-50 disabled:pointer-events-none",
                !input.trim() && "opacity-40",
              )}
              aria-label="Send message"
            >
              <Send className="w-4 h-4 text-white" />
            </button>
          )}
        </div>
        <p className="mt-1.5 text-[10px] text-white/70">
          {streaming
            ? "Streaming… Press Shift+Enter for a newline."
            : "Enter sends • Shift+Enter for newline"}
        </p>
      </form>
    </div>
  );
}
