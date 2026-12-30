import { parseRAGResults } from "@/components/chat/tool-results/rag";
import { parseWebSearch } from "@/components/chat/tool-results/web-search";
import type { ChatMessage, CitationRef, ToolCall } from "@/types";

export interface SourceItem {
  index: number;
  type: "rag" | "web";
  title: string;
  subtitle?: string;
  url?: string;
  content?: string;
  score?: number;
}

function getToolCalls(message: ChatMessage): ToolCall[] {
  const fromParts = (message.parts ?? [])
    .filter((p) => p.type === "tool" && !!p.toolCall)
    .map((p) => p.toolCall!);
  if (fromParts.length > 0) return fromParts;
  return message.toolCalls ?? [];
}

function sourcesFromCitations(citations: CitationRef[]): SourceItem[] {
  return citations.map((c) => ({
    index: c.index,
    type: "rag" as const,
    title: c.filename,
    subtitle: "引用片段",
    content: c.content,
  }));
}

export function extractSources(message: ChatMessage): SourceItem[] {
  // 后端守卫的编号映射是权威来源：代检索兜底的片段不在任何工具消息里，
  // 老的反推逻辑看不到它；同时保证 [n] 与答案里的编号严格对应。
  if (message.citations?.length) {
    return sourcesFromCitations(message.citations);
  }

  const sources: SourceItem[] = [];

  for (const tc of getToolCalls(message)) {
    const result = typeof tc.result === "string" ? tc.result : "";
    if (!result) continue;

    if (tc.name === "search_knowledge_base" || tc.name === "search_documents") {
      for (const item of parseRAGResults(result)) {
        sources.push({
          index: item.index,
          type: "rag",
          title: item.source,
          subtitle:
            [item.page && `p.${item.page}`, item.chunk && `chunk ${item.chunk}`]
              .filter(Boolean)
              .join(" · ") || undefined,
          content: item.content,
          score: item.score ? parseFloat(item.score) : undefined,
        });
      }
    } else if (tc.name === "web_search" || tc.name === "search_web") {
      const payload = parseWebSearch(result);
      if (payload?.results) {
        payload.results.forEach((hit, i) => {
          sources.push({
            index: i + 1,
            type: "web",
            title: hit.title || domainOf(hit.url),
            subtitle: domainOf(hit.url),
            url: hit.url,
            content: hit.content,
          });
        });
      }
    }
  }

  return sources;
}

function domainOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return url;
  }
}
