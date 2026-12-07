"use client";

import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Folder, FolderOpen, FileCode, Search } from "lucide-react";
import { cn } from "@/lib/utils";
import { api } from "@/lib/api";
import type { TreeFileItem } from "@/lib/types";

interface FileTreeSidebarProps {
  repoId: string;
  onSelectFile: (filePath: string) => void;
  activeFilePath?: string | null;
  className?: string;
}

interface TreeNode {
  type: "folder" | "file";
  name: string;
  path: string;
  children?: TreeNode[];
  chunkCount?: number;
  language?: string;
}

function buildTree(files: TreeFileItem[]): TreeNode[] {
  const roots: TreeNode[] = [];
  const folderMap = new Map<string, TreeNode>();

  for (const file of files) {
    const parts = file.file_path.split("/");
    let parent: TreeNode | null = null;
    let parentPath = "";
    for (let i = 0; i < parts.length - 1; i++) {
      const name = parts[i];
      const path = parentPath ? `${parentPath}/${name}` : name;
      let node = folderMap.get(path);
      if (!node) {
        node = { type: "folder", name, path, children: [] };
        folderMap.set(path, node);
        if (parent) parent.children!.push(node);
        else roots.push(node);
      }
      parent = node;
      parentPath = path;
    }
    const fileNode: TreeNode = {
      type: "file",
      name: parts[parts.length - 1],
      path: file.file_path,
      chunkCount: file.chunk_count,
      language: file.language,
    };
    if (parent) parent.children!.push(fileNode);
    else roots.push(fileNode);
  }
  return roots;
}

function sortNodes(nodes: TreeNode[]): TreeNode[] {
  return [...nodes].sort((a, b) => {
    if (a.type !== b.type) return a.type === "folder" ? -1 : 1;
    return a.name.localeCompare(b.name);
  });
}

export default function FileTreeSidebar({
  repoId,
  onSelectFile,
  activeFilePath,
  className,
}: FileTreeSidebarProps) {
  const [files, setFiles] = useState<TreeFileItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());
  const [scrollRef] = useState(() => {
    const id = `file-tree-scroll-${Math.random().toString(36).slice(2)}`;
    return id;
  });

  const roots = useMemo(() => buildTree(files), [files]);

  const filteredFiles = useMemo(() => {
    if (!query.trim()) return files;
    const q = query.toLowerCase();
    return files.filter((f) => f.file_path.toLowerCase().includes(q));
  }, [files, query]);

  const visibleFolderPaths = useMemo(() => {
    const set = new Set<string>();
    const addAncestors = (path: string) => {
      const parts = path.split("/");
      let acc = "";
      for (let i = 0; i < parts.length - 1; i++) {
        acc = acc ? `${acc}/${parts[i]}` : parts[i];
        set.add(acc);
      }
    };
    if (query.trim()) {
      filteredFiles.forEach((f) => addAncestors(f.file_path));
    }
    return set;
  }, [query, filteredFiles]);

  useEffect(() => {
    setLoading(true);
    api.getRepoTree(repoId)
      .then((res) => {
        setFiles(res.flat ?? []);
        setLoading(false);
      })
      .catch(() => {
        setFiles([]);
        setLoading(false);
      });
  }, [repoId]);

  const toggleFolder = useCallback((path: string) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }, []);

  const selectFile = useCallback((filePath: string) => {
    onSelectFile(filePath);
  }, [onSelectFile]);

  const shouldShowFolder = useCallback((node: TreeNode): boolean => {
    if (!query.trim()) return true;
    return visibleFolderPaths.has(node.path);
  }, [query, visibleFolderPaths]);

  let renderFolder: ((node: TreeNode) => ReactNode) | undefined;
  renderFolder = useCallback(
    (node: TreeNode): React.ReactNode => {
      const isOpen = expanded.has(node.path);
      const visibleChildren = sortNodes(node.children ?? []).filter(
        (child) =>
          child.type === "file" || shouldShowFolder(child),
      );
      const hasVisible = visibleChildren.length > 0;
      if (!hasVisible) return null;

      return (
        <div key={node.path} className="my-0.5">
          <button
            onClick={() => toggleFolder(node.path)}
            className="glass-btn flex items-center gap-2 w-full px-2 py-1.5 text-sm rounded-[12px] hover:text-white focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-orange-400/40"
            aria-expanded={isOpen}
          >
            {isOpen ? (
              <FolderOpen className="w-4 h-4 text-white/40 shrink-0" />
            ) : (
              <Folder className="w-4 h-4 text-white/40 shrink-0" />
            )}
            <span className="flex-1 truncate text-white">{node.name}</span>
            <span className="text-[10px] text-white/60">
              {visibleChildren.filter((c) => c.type === "file").length}
            </span>
          </button>
          {isOpen && (
            <div className="ml-3 border-l border-orange-300/10 pl-3 space-y-0.5">
                  {visibleChildren.map((child) =>
                    child.type === "folder" ? (
                      renderFolder!(child)
                    ) : (
                      <FileRow key={child.path} node={child} />
                    ),
                  )}
            </div>
          )}
        </div>
      );
    },
    [expanded, shouldShowFolder],
  );

  const FileRow = useCallback(
    ({ node }: { node: TreeNode }) => {
      const active = activeFilePath === node.path;
      return (
        <div key={node.path}>
          <button
            onClick={() => selectFile(node.path)}
              className={cn(
                "glass-btn flex items-center gap-2 w-full px-2 py-1.5 text-sm rounded-[12px] border",
                active
                ? "bg-orange-500/25 border-orange-300/45 text-white shadow-[inset_0_1px_0_rgba(255,255,255,0.35)]"
                : "text-white/60 border-transparent",
              )}
            title={node.path}
          >
            <FileCode className="w-3.5 h-3.5 shrink-0 text-white/40" />
            <span className="flex-1 truncate mono-badge text-white">{node.name}</span>
            {node.chunkCount && node.chunkCount > 0 && (
              <span className="text-[10px] mono-badge text-white/60 bg-orange-400/15 border border-orange-300/25 rounded-[8px] px-1.5 py-0.5 shrink-0">
                {node.chunkCount}
              </span>
            )}
          </button>
        </div>
      );
    },
    [activeFilePath, selectFile],
  );

  return (
    <aside
      className={cn(
        "h-full max-h-full min-h-0 flex-1 flex flex-col overflow-hidden bg-transparent",
        className,
      )}
    >
    <div className="flex-shrink-0 px-4 py-3 border-b border-white/20 bg-[#080C16]/88 backdrop-blur-2xl">
      <div className="relative">
        <Search
          className="absolute left-3 top-1/2 -translate-y-1/2 w-4 h-4 text-white/40 shrink-0"
        />
        <input
          id={scrollRef}
          type="text"
          placeholder="Filter files…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          className="w-full pl-9 pr-3 py-1.5 text-xs bg-[#080C16]/95 text-white placeholder-orange-300/50 focus:outline-none focus-within:border-orange-400/40 transition-all duration-200 border border-white/20 rounded-[12px]"
        />
      </div>
    </div>
    <div className="flex-1 min-h-0 overflow-auto p-1">
      {loading ? (
        <div className="px-4 py-8 text-xs text-white/60">
          Loading repository tree…
        </div>
      ) : roots.length === 0 ? (
        <div className="px-4 py-8 text-xs text-white/60">
          No files found.
        </div>
        ) : (
          <div className="space-y-0.5">
            {sortNodes(roots).map((node) =>
              node.type === "folder"
                ? shouldShowFolder(node)
                  ? renderFolder(node)
                  : null
                : <FileRow key={node.path} node={node} />,
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
