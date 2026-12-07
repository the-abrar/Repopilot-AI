"use client";

import { useCallback } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { visit } from "unist-util-visit";
import type { Node, Parent } from "unist";
import type { Text } from "mdast";
import type { SourceCitation } from "@/lib/types";
import { cn } from "@/lib/utils";

const CITE_PROTOCOL = "rcv-cite://";
const REF_PROTOCOL = "rcv-ref://";
const FILE_CITE_RE = /^([^\]:]+):(\d+)(?:-(\d+))?$/;

const DARK_TEXT = "text-white";

function darkText(Component: React.ElementType): (props: any) => React.ReactElement {
  return (props) => (
    <Component
      {...props}
      className={cn(DARK_TEXT, props.className as string | undefined)}
    >
      {props.children}
    </Component>
  );
}

function buildParts(value: string): Node[] {
  const parts: Node[] = [];
  let last = 0;
  const inlineRe = /\[([^\]]+)\]/g;
  let match: RegExpExecArray | null;
  while ((match = inlineRe.exec(value))) {
    if (match.index > last) {
      parts.push({ type: "text", value: value.slice(last, match.index) } as Node);
    }
    const inner = match[1];
    const fileMatch = FILE_CITE_RE.exec(inner);
    if (fileMatch) {
      const filePath = fileMatch[1];
      const startLine = Number(fileMatch[2]);
      const endLine = fileMatch[3] ? Number(fileMatch[3]) : startLine;
      parts.push({
        type: "link",
        url: `${CITE_PROTOCOL}${encodeURIComponent(filePath)}:${startLine}-${endLine}`,
        title: null,
        children: [{ type: "text", value: `${filePath}:${startLine}-${endLine}` } as Node],
      } as unknown as Node);
    } else if (/^\d+$/.test(inner)) {
      const refIndex = Number(inner);
      parts.push({
        type: "link",
        url: `${REF_PROTOCOL}${refIndex}`,
        title: null,
        children: [{ type: "text", value: `[${refIndex}]` } as Node],
      } as unknown as Node);
    } else {
      parts.push({ type: "text", value: match[0] } as Node);
    }
    last = match.index + match[0].length;
  }
  if (last < value.length) {
    parts.push({ type: "text", value: value.slice(last) } as Node);
  }
  return parts;
}

export function remarkCitations() {
  return (tree: Node) => {
    visit(tree, "text", (node: Text, index: number, parent: Parent) => {
      if (!parent) return;
      if (parent.type !== "paragraph" && parent.type !== "heading") return;
      const parts = buildParts(node.value);
      if (parts.some((p) => p.type !== "text")) {
        parent.children.splice(index, 1, ...parts);
      }
    });
  };
}

interface MarkdownRendererProps {
  source: string;
  onSelectCitation?: (
    filePath: string,
    startLine: number,
    endLine: number,
  ) => void;
  sources?: SourceCitation[];
}

export function MarkdownRenderer({
  source,
  onSelectCitation,
  sources,
}: MarkdownRendererProps) {
  const handleCitation = useCallback(
    (filePath: string, startLine: number, endLine: number) => {
      onSelectCitation?.(filePath, startLine, endLine);
    },
    [onSelectCitation],
  );

  const renderLink = useCallback(
    (href: string, children: React.ReactNode) => {
      if (href.startsWith(CITE_PROTOCOL)) {
        const rest = href.slice(CITE_PROTOCOL.length);
        const colon = rest.lastIndexOf(":");
        const filePath = decodeURIComponent(rest.slice(0, colon));
        const range = rest.slice(colon + 1);
        const dash = range.indexOf("-");
        const startLine = Number(dash === -1 ? range : range.slice(0, dash));
        const endLine =
          dash === -1 ? startLine : Number(range.slice(dash + 1));
        return (
          <button
            onClick={() => handleCitation(filePath, startLine, endLine)}
            className="glass-btn inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[10px] border bg-orange-500/20 text-orange-100 border-orange-300/40 hover:bg-orange-500/35"
            title={`${filePath}:${startLine}-${endLine}`}
          >
            {children}
          </button>
        );
      }
      if (href.startsWith(REF_PROTOCOL)) {
        const refIndex = Number(href.slice(REF_PROTOCOL.length));
        const src = sources?.[refIndex - 1];
        if (src) {
          return (
            <button
              onClick={() =>
                handleCitation(src.file_path, src.start_line, src.end_line)
              }
              className="glass-btn inline-flex items-center gap-1.5 px-2.5 py-1 rounded-[10px] border bg-orange-500/20 text-orange-100 border-orange-300/40 hover:bg-orange-500/35"
              title={`${src.file_path}:${src.start_line}-${src.end_line}`}
            >
              {children}
            </button>
          );
        }
        return <span className="text-orange-400 text-xs">{children}</span>;
      }
      return (
        <a
          href={href}
          target="_blank"
          rel="nofollow noreferrer"
          className="text-orange-400 hover:text-orange-300 underline underline-offset-2"
        >
          {children}
        </a>
      );
    },
    [handleCitation, sources],
  );

  return (
    <ReactMarkdown
      remarkPlugins={[remarkGfm, remarkCitations]}
      components={{
        a: ({ children, href, ...props }: { children?: React.ReactNode; href?: string }) =>
          renderLink(href ?? "", children ?? ""),
        p: darkText("p"),
        li: darkText("li"),
        h1: (props) => <h1 {...props} className="text-base font-semibold text-white" />,
        h2: (props) => <h2 {...props} className="text-[15px] font-semibold text-white" />,
        h3: (props) => <h3 {...props} className="text-sm font-semibold text-white" />,
        h4: darkText("h4"),
        strong: darkText("strong"),
        em: darkText("em"),
        code: ({ children, className, ...props }: { children?: React.ReactNode; className?: string }) => {
          const isInline = !className;
          if (isInline) {
            return (
              <code
                {...props}
                className="bg-orange-400/15 text-orange-200 border border-orange-300/30 px-1.5 py-0.5 rounded-md font-mono text-[11.5px] sm:text-xs"
              >
                {children}
              </code>
            );
          }
          return (
            <pre
              {...props}
              className="bg-[#060913] text-white rounded-xl p-3.5 overflow-x-auto my-3 [&_code]:text-orange-200 [&_code]:bg-transparent [&_code]:border-0"
            >
              {children}
            </pre>
          );
        },
      }}
    >
      {source}
    </ReactMarkdown>
  );
}
