"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { Database, Loader2 } from "lucide-react";

import { listKnowledgeBases, type KnowledgeBase } from "@/lib/knowledge-base-api";
import { useKBSelectionStore } from "@/stores/kb-selection-store";
import { cn } from "@/lib/utils";

interface KBScopePanelProps {
  /** Called with the new selection so the caller can persist it per conversation. */
  onChange?: (ids: string[]) => void;
}

/**
 * Search-scope picker for the chat page.
 *
 * It owns no state of its own beyond the fetched list: the selection lives in
 * ``useKBSelectionStore`` so it survives the popover closing and a page reload,
 * and the caller persists it onto the conversation row when one exists.
 */
export function KBScopePanel({ onChange }: KBScopePanelProps) {
  const activeKBIds = useKBSelectionStore((s) => s.activeKBIds);
  const toggle = useKBSelectionStore((s) => s.toggle);
  const clear = useKBSelectionStore((s) => s.clear);

  const [bases, setBases] = useState<KnowledgeBase[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    listKnowledgeBases()
      .then((rows) => {
        if (!cancelled) setBases(rows);
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "Failed to load");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const selected = useMemo(() => new Set(activeKBIds), [activeKBIds]);

  const handleToggle = (id: string) => {
    toggle(id);
    // Read back from the store instead of computing it here: `toggle` dedupes and
    // the persisted draft is the single source, so the value sent to the server
    // can never disagree with what the checkbox shows.
    onChange?.(useKBSelectionStore.getState().activeKBIds);
  };

  const handleClear = () => {
    clear();
    onChange?.([]);
  };

  if (loading) {
    return (
      <div className="text-foreground/50 flex items-center gap-2 py-6 font-mono text-[11px]">
        <Loader2 className="h-3 w-3 animate-spin" />
        Loading knowledge bases…
      </div>
    );
  }

  if (error) {
    return <p className="text-destructive py-4 text-xs">{error}</p>;
  }

  if (bases.length === 0) {
    return (
      <div className="text-foreground/60 space-y-2 py-4 text-xs">
        <p>No knowledge bases yet.</p>
        <Link href="/rag" className="text-foreground underline underline-offset-2">
          Create one in Files
        </Link>
      </div>
    );
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-foreground/50 font-mono text-[10px] tracking-wider uppercase">
          Search scope
        </span>
        <button
          type="button"
          onClick={handleClear}
          disabled={activeKBIds.length === 0}
          className={cn(
            "font-mono text-[10px] tracking-wider uppercase transition-colors",
            activeKBIds.length === 0
              ? "text-foreground/25 cursor-default"
              : "text-foreground/60 hover:text-foreground",
          )}
        >
          All files
        </button>
      </div>

      <ul className="space-y-1">
        {bases.map((kb) => {
          const checked = selected.has(kb.id);
          return (
            <li key={kb.id}>
              <button
                type="button"
                onClick={() => handleToggle(kb.id)}
                aria-pressed={checked}
                className={cn(
                  "flex w-full items-start gap-2.5 rounded-lg px-2 py-2 text-left transition-colors",
                  checked ? "bg-foreground/[0.06]" : "hover:bg-foreground/[0.04]",
                )}
              >
                <span
                  aria-hidden
                  className={cn(
                    "mt-0.5 flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-[4px] border",
                    checked
                      ? "border-foreground bg-foreground text-background"
                      : "border-foreground/25",
                  )}
                >
                  {checked && <Database className="h-2.5 w-2.5" />}
                </span>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-[13px] leading-tight">{kb.name}</span>
                  <span className="text-foreground/45 block font-mono text-[10px] tracking-wider uppercase">
                    {kb.file_count} files · {kb.chunk_count} chunks
                  </span>
                </span>
                {kb.is_default && (
                  <span className="text-foreground/35 mt-0.5 shrink-0 font-mono text-[9px] tracking-wider uppercase">
                    default
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>

      <p className="text-foreground/45 text-[11px] leading-snug">
        {activeKBIds.length === 0
          ? "Nothing selected — answers search every file you uploaded."
          : `Answers search only the ${activeKBIds.length} selected collection${
              activeKBIds.length === 1 ? "" : "s"
            }.`}
      </p>
    </div>
  );
}
